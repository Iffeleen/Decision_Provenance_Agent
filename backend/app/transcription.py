"""
Ifreet — Feature 3: meeting transcripts.

Audio: sent to the OpenAI Whisper API (model whisper-1) from the backend only.
Recordings over the API's 25 MB limit are cut into 10-minute pieces with ffmpeg
(if it is installed), transcribed in order, and joined with the right timestamps.

Written transcripts (TXT, PDF, DOCX, SRT, VTT): text is read locally, with no AI call.
A PDF with no text layer (a scan) uses the existing AI reading (evidence_ai), if on.

Nothing here touches the database; meeting_routes.py decides what to save.
"""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter

import requests
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from . import evidence_ai

WHISPER_URL = 'https://api.openai.com/v1/audio/transcriptions'
WHISPER_MAX_BYTES = 24 * 1024 * 1024   # the API limit is 25 MB; keep some headroom
CHUNK_SECONDS = 600                    # 10 minutes of 48 kbps mono MP3 is about 3.6 MB
REQUEST_TIMEOUT = (10, 300)            # (connect, read) seconds for one piece
FFMPEG_TIMEOUT = 600
MAX_ATTEMPTS = 2                       # one retry, only for rate limits and server errors

AUDIO_TYPES = {'mp3': 'audio/mpeg', 'wav': 'audio/wav', 'm4a': 'audio/mp4', 'webm': 'audio/webm', 'mp4': 'video/mp4'}
WRITTEN_TYPES = ('txt', 'pdf', 'docx', 'srt', 'vtt')
LANGUAGES = {'': 'Detect automatically', 'en': 'English', 'bn': 'Bengali'}
MAX_DOCX_XML = 20 * 1024 * 1024
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

MESSAGES = {
    'not_configured': 'Audio transcription is not set up on this server (OPENAI_API_KEY is missing).',
    'invalid_key': 'OpenAI rejected the API key. Check OPENAI_API_KEY in backend/.env.',
    'quota': 'The OpenAI account has run out of credit or quota.',
    'rate_limited': 'OpenAI is limiting requests right now. Wait a minute, then try again.',
    'network': 'Could not reach OpenAI. Check the internet connection, then try again.',
    'timeout': 'OpenAI took too long to answer. Try again later.',
    'server': 'OpenAI had a temporary problem. Try again later.',
    'bad_audio': 'OpenAI could not read this recording. It may be damaged or empty.',
    'too_large': 'This recording is over 24 MB, so it must be cut into pieces first. '
                 'Install ffmpeg on the server (brew install ffmpeg), then try again.',
    'unknown': 'Transcription failed for an unexpected reason. Try again.',
}


class TranscriptionError(Exception):
    """A failure with a short code the page can explain. Never contains recording content."""

    def __init__(self, code):
        super().__init__(MESSAGES[code])
        self.code = code


class ExtractionError(ValueError):
    """A written transcript could not be read. The message is safe to show."""


def configured():
    return bool(os.environ.get('OPENAI_API_KEY'))


def ffmpeg_available():
    return shutil.which('ffmpeg') is not None


def clean_text(text):
    """Drop control characters (keep new lines and tabs) and unify line endings."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text).strip()


# ---------- checking uploaded files ----------

def signature_ok(path, ext):
    """The file's first bytes must match its extension."""
    with open(path, 'rb') as f:
        head = f.read(8192)
    if ext == 'mp3':
        return head.startswith(b'ID3') or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)
    if ext == 'wav':
        return head[:4] == b'RIFF' and head[8:12] == b'WAVE'
    if ext in ('m4a', 'mp4'):
        return head[4:8] == b'ftyp'
    if ext == 'webm':
        return head.startswith(b'\x1a\x45\xdf\xa3')
    if ext == 'pdf':
        return b'%PDF-' in head[:1024]
    if ext == 'docx':
        return head.startswith(b'PK\x03\x04')
    if ext in ('txt', 'srt', 'vtt'):
        return head.startswith((b'\xff\xfe', b'\xfe\xff')) or b'\x00' not in head
    return False


# ---------- written transcripts ----------

def read_plain(path):
    with open(path, 'rb') as f:
        raw = f.read()
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16', errors='replace')
    return raw.decode('utf-8-sig', errors='replace')


def read_docx(path):
    """Paragraph text from word/document.xml, using only the standard library."""
    try:
        with zipfile.ZipFile(path) as z:
            info = z.getinfo('word/document.xml')
            if info.file_size > MAX_DOCX_XML:
                raise ExtractionError('This DOCX file is too large to read.')
            xml = z.read(info)
    except (zipfile.BadZipFile, KeyError) as exc:
        raise ExtractionError('This is not a valid DOCX file.') from exc
    if b'<!DOCTYPE' in xml or b'<!ENTITY' in xml:  # blocks XML entity tricks
        raise ExtractionError('This DOCX file contains content that is not allowed.')
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ExtractionError('This DOCX file is damaged.') from exc
    paragraphs = []
    for p in root.iter(f'{W}p'):
        parts = []
        for node in p.iter():
            if node.tag == f'{W}t':
                parts.append(node.text or '')
            elif node.tag == f'{W}tab':
                parts.append('\t')
            elif node.tag in (f'{W}br', f'{W}cr'):
                parts.append('\n')
        paragraphs.append(''.join(parts))
    return '\n'.join(paragraphs)


def read_pdf(path):
    """Returns (text, how): typed text if the PDF has it, otherwise AI reading of the scan."""
    try:
        text = '\n\n'.join((page.extract_text() or '').strip() for page in PdfReader(path).pages)
    except (PdfReadError, ValueError, KeyError) as exc:
        raise ExtractionError('This PDF file is damaged.') from exc
    if len(text.strip()) >= 20:
        return text, 'pdf_text'
    if not evidence_ai.enabled():
        raise ExtractionError('This PDF has no selectable text (it looks scanned). Turn on AI reading '
                              '(EVIDENCE_AI_READING=on) or paste the text instead.')
    mime_type, reason = evidence_ai.plan_reading(path, 'pdf')
    if mime_type is None:
        raise ExtractionError(reason or 'This PDF could not be read.')
    try:
        reading = evidence_ai.read_file(path, mime_type)
    except evidence_ai.ReadingError as exc:
        raise ExtractionError('AI reading of this scanned PDF failed. Try again, or paste the text.') from exc
    return reading['text'], 'ai_reading'


def extract_written(path, ext):
    """Returns (text, how). Raises ExtractionError with a message for the user."""
    if ext == 'pdf':
        text, how = read_pdf(path)
    elif ext == 'docx':
        text, how = read_docx(path), 'docx_text'
    else:
        text, how = read_plain(path), f'{ext}_text'
        if ext == 'vtt' and not text.lstrip().startswith('WEBVTT'):
            raise ExtractionError('This is not a valid VTT file (it must start with WEBVTT).')
        if ext == 'srt' and '-->' not in text:
            raise ExtractionError('This is not a valid SRT file (no timestamps found).')
    text = clean_text(text)
    if not text:
        raise ExtractionError('No text was found in this file.')
    return text, how


# ---------- audio with Whisper ----------

def split_audio(path, workdir):
    """Re-encode into small mono MP3 pieces of CHUNK_SECONDS each. Returns them in order."""
    pattern = os.path.join(workdir, 'part_%03d.mp3')
    cmd = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-i', path, '-vn', '-ac', '1',
           '-ar', '16000', '-c:a', 'libmp3lame', '-b:a', '48k', '-f', 'segment',
           '-segment_time', str(CHUNK_SECONDS), '-reset_timestamps', '1', pattern]
    try:
        subprocess.run(cmd, check=True, timeout=FFMPEG_TIMEOUT, capture_output=True)
    except subprocess.TimeoutExpired as exc:
        raise TranscriptionError('timeout') from exc
    except (subprocess.CalledProcessError, OSError) as exc:
        raise TranscriptionError('bad_audio') from exc
    parts = sorted(glob.glob(os.path.join(workdir, 'part_*.mp3')))
    if not parts:
        raise TranscriptionError('bad_audio')
    return parts


def error_code(response):
    try:
        code = (response.json().get('error') or {}).get('code')
    except ValueError:
        code = None
    if response.status_code == 401:
        return 'invalid_key'
    if response.status_code == 429:
        return 'quota' if code == 'insufficient_quota' else 'rate_limited'
    if response.status_code in (400, 413, 415):
        return 'bad_audio'
    if response.status_code >= 500:
        return 'server'
    return 'unknown'


def call_whisper(path, mime_type, language):
    """One piece of audio -> Whisper's verbose_json reply."""
    data = {'model': 'whisper-1', 'response_format': 'verbose_json',
            'timestamp_granularities[]': 'segment', 'temperature': '0'}
    if language:
        data['language'] = language
    headers = {'Authorization': f"Bearer {os.environ.get('OPENAI_API_KEY', '')}"}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with open(path, 'rb') as f:
                response = requests.post(WHISPER_URL, headers=headers, data=data, timeout=REQUEST_TIMEOUT,
                                         files={'file': (os.path.basename(path), f, mime_type)})
        except requests.Timeout as exc:
            raise TranscriptionError('timeout') from exc  # no retry: OpenAI may already have charged for it
        except requests.RequestException as exc:
            error = TranscriptionError('network')
            cause = exc
        else:
            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError as exc:
                    raise TranscriptionError('unknown') from exc
            error, cause = TranscriptionError(error_code(response)), None
        if error.code not in ('rate_limited', 'server', 'network') or attempt == MAX_ATTEMPTS:
            raise error from cause
        time.sleep(2 * attempt)


def uncertain(segment):
    # Whisper's own warning signs, as described in the API reference.
    return segment.get('avg_logprob', 0) < -1 or segment.get('compression_ratio', 0) > 2.4


def timestamp(seconds):
    seconds = int(seconds)
    return f'{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}'


def format_segments(segments):
    return '\n'.join(f"[{timestamp(s['start'])}] {s['text']}" for s in segments if s['text'])


def transcribe(path, ext, language):
    """Whole recording -> {text, segments, duration, detected_language}. Raises TranscriptionError."""
    if not configured():
        raise TranscriptionError('not_configured')
    with tempfile.TemporaryDirectory() as workdir:  # pieces are deleted when done
        if os.path.getsize(path) <= WHISPER_MAX_BYTES:
            parts = [(path, AUDIO_TYPES[ext])]
        elif ffmpeg_available():
            parts = [(p, 'audio/mpeg') for p in split_audio(path, workdir)]
        else:
            raise TranscriptionError('too_large')

        segments, offset, languages = [], 0.0, Counter()
        for part, mime_type in parts:
            reply = call_whisper(part, mime_type, language)
            duration = float(reply.get('duration') or 0)
            pieces = reply.get('segments') or [{'start': 0, 'end': duration, 'text': reply.get('text', '')}]
            for s in pieces:
                segments.append({'start': round(offset + float(s.get('start', 0)), 2),
                                 'end': round(offset + float(s.get('end', 0)), 2),
                                 'text': clean_text(str(s.get('text', ''))),
                                 'uncertain': uncertain(s)})
            offset += duration
            if reply.get('language'):
                languages[reply['language']] += 1
    return {'text': format_segments(segments), 'segments': segments, 'duration': round(offset, 1),
            'detected_language': languages.most_common(1)[0][0] if languages else None}
