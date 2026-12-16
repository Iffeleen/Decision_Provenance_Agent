"""
Ifreet — Feature 3: Meeting transcript upload (audio with Whisper, or written).

Builds on what the team already has instead of adding parallel systems:
  - each transcript is a document in Pritam's `meetings` collection, so the Why page,
    search and the timeline show it with no changes on their side; `transcript` always
    holds the best current text (the reviewed text once someone has corrected it)
  - the original recording or document is an evidence record, linked to the decision
    through Feature 12's `evidence_links`, and served by the existing protected
    /api/evidence/<id>/file route
  - corrections go to `meeting_transcript_revisions`; `original_transcript` is never changed

Transcription runs in a background thread. Its state is saved on the meeting, so the
page can poll it: uploaded -> pending -> processing -> completed | failed.
"""
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, g, jsonify, request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from werkzeug.utils import secure_filename

from .. import activity, evidence_ai, transcription
from ..auth import login_required
from ..db import get_db
from . import evidence_routes
from .evidence_link_routes import create_link
from .graph_routes import parse_object_id
from .provenance_routes import MAX_TRANSCRIPT, iso

meeting_bp = Blueprint('meetings', __name__, url_prefix='/api')

MAX_AUDIO_BYTES = 100 * 1024 * 1024
MAX_WRITTEN_BYTES = 10 * 1024 * 1024
MAX_AUDIO_PER_HOUR = 10          # per user, so a mistake cannot run up a large bill
STALE_AFTER = timedelta(minutes=30)  # a job this old was lost (for example, the server restarted)
EDITABLE_STATES = ('uploaded', 'completed', 'failed')

TRANSCRIPTION_COMPLETED = 'transcription_completed'  # activity types (the timeline shows them with its default icon)
TRANSCRIPTION_FAILED = 'transcription_failed'
TRANSCRIPT_EDITED = 'transcript_edited'

_indexed_dbs = set()


def ensure_indexes(db):
    if id(db) in _indexed_dbs:
        return
    db.meeting_transcript_revisions.create_index([('meeting_id', 1), ('revision', 1)], unique=True)
    db.meetings.create_index([('evidence_id', 1)])
    db.meetings.create_index([('created_by', 1), ('source_type', 1), ('created_at', -1)])
    _indexed_dbs.add(id(db))


def now():
    return datetime.now(timezone.utc)


def error(message, status):
    return jsonify({'error': message}), status


def run_in_background(target, *args):
    threading.Thread(target=target, args=args, daemon=True).start()


# ---------- saving uploads ----------

def save_upload(upload, allowed, max_bytes):
    """Validate and store an uploaded file under a random name.
    Returns ((stored_name, path, ext, size, original_name), None) or (None, error_response)."""
    if upload is None or not upload.filename:
        return None, error('Choose a file to upload', 400)
    original_name = secure_filename(upload.filename) or 'upload'
    ext = original_name.rsplit('.', 1)[-1].lower() if '.' in original_name else ''
    if ext not in allowed:
        return None, error(f"Unsupported file type. Allowed: {', '.join(t.upper() for t in allowed)}", 400)
    os.makedirs(evidence_routes.UPLOAD_FOLDER, exist_ok=True)
    stored_name = f'{uuid.uuid4().hex}.{ext}'
    path = os.path.join(evidence_routes.UPLOAD_FOLDER, stored_name)
    upload.save(path)
    size = os.path.getsize(path)
    problem = None
    if size == 0:
        problem = error('File is empty', 400)
    elif size > max_bytes:
        problem = error(f'File is larger than {max_bytes // (1024 * 1024)} MB', 413)
    elif not transcription.signature_ok(path, ext):
        problem = error(f'File content does not match its .{ext} extension', 400)
    if problem:
        os.remove(path)
        return None, problem
    return (stored_name, path, ext, size, original_name), None


def meeting_fields(form):
    """Title, date and language from the form. Returns (fields, None) or (None, error_response)."""
    title = (form.get('title') or '').strip()
    if not 3 <= len(title) <= 200:
        return None, error('Meeting title must be 3 to 200 characters', 400)
    meeting_date = None
    if (form.get('meeting_date') or '').strip():
        try:
            meeting_date = datetime.strptime(form['meeting_date'].strip(), '%Y-%m-%d').replace(tzinfo=timezone.utc)
        except ValueError:
            return None, error('meeting_date must be in YYYY-MM-DD format', 400)
    language = (form.get('language') or '').strip()
    if language not in transcription.LANGUAGES:
        return None, error('language must be empty (detect), en or bn', 400)
    return {'title': title, 'meeting_date': meeting_date, 'language': language or None}, None


def create_meeting(db, decision, fields, source_type, file_info, text, extraction):
    """One evidence record for the original file, one meeting, and the evidence link."""
    ensure_indexes(db)
    actor_id, actor_name = activity.actor_fields()
    created = now()
    stored_name, _, ext, size, original_name = file_info or (None, None, 'txt', None, None)
    label = {'audio': 'Meeting recording', 'written': 'Meeting transcript', 'pasted': 'Meeting transcript (pasted)'}
    evidence = {
        'decision_id': decision['_id'], 'title': fields['title'],
        'description': f"{label[source_type]} for: {fields['title']}", 'type': ext, 'source': label[source_type],
        'original_filename': original_name, 'stored_filename': stored_name, 'file_size': size,
        'relevance': evidence_routes.check_relevance(text, decision),
        'uploaded_by': actor_id, 'uploaded_by_name': actor_name, 'created_at': created,
    }
    db.evidence.insert_one(evidence)
    source = {'audio': f'Audio recording: {original_name} (transcribed by Whisper)',
              'written': f'Uploaded file: {original_name}', 'pasted': 'Pasted text'}[source_type]
    meeting = {
        # Pritam's fields, so the Why page, search and timeline keep working
        'decision_id': decision['_id'], 'title': fields['title'], 'meeting_date': fields['meeting_date'],
        'attendees': [], 'transcript': text or '', 'source': source,
        'created_by': actor_id, 'created_by_name': actor_name, 'created_at': created,
        # Feature 3
        'evidence_id': evidence['_id'], 'source_type': source_type, 'original_filename': original_name,
        'file_format': ext, 'extraction': extraction, 'language': fields['language'], 'detected_language': None,
        'original_transcript': text or '', 'reviewed_transcript': None, 'review_status': 'unreviewed',
        'transcription_status': 'uploaded' if source_type == 'audio' else 'completed',
        'transcription_error': None, 'transcription_attempts': 0, 'segments': [], 'duration': None,
        'revision_count': 0, 'updated_at': created,
    }
    if source_type == 'audio':
        meeting['consent_at'] = created  # the uploader confirmed the audio may be sent to OpenAI
    db.meetings.insert_one(meeting)
    db.evidence.update_one({'_id': evidence['_id']}, {'$set': {'meeting_id': meeting['_id']}})
    create_link(db, decision['_id'], evidence['_id'], 'upload', (actor_id, actor_name))
    activity.log_activity(db, decision['_id'], activity.TRANSCRIPT_ADDED, f"Meeting transcript added: {fields['title']}",
                          {'ref_id': str(meeting['_id']), 'title': fields['title'], 'source': source})
    return meeting


# ---------- background transcription ----------

def claim_for_transcription(db, meeting_id):
    """Move a meeting to 'pending' if nothing is working on it. Only one request can win,
    so double clicks and repeated requests never pay for the same recording twice."""
    stale = now() - STALE_AFTER
    return db.meetings.find_one_and_update(
        {'_id': meeting_id, 'source_type': 'audio', '$or': [
            {'transcription_status': {'$in': ['uploaded', 'failed']}},
            {'transcription_status': {'$in': ['pending', 'processing']}, 'processing_started_at': {'$lt': stale}},
        ]},
        {'$set': {'transcription_status': 'pending', 'transcription_error': None,
                  'processing_started_at': now(), 'updated_at': now()},
         '$inc': {'transcription_attempts': 1}},
        return_document=ReturnDocument.AFTER)


def transcribe_meeting(app, meeting_id):
    """Background job. Saves the result or the failure on the meeting; never raises."""
    with app.app_context():
        db = get_db()
        meeting = db.meetings.find_one({'_id': meeting_id})
        evidence = db.evidence.find_one({'_id': meeting['evidence_id']}) if meeting else None
        if not evidence:
            return
        db.meetings.update_one({'_id': meeting_id}, {'$set': {'transcription_status': 'processing', 'updated_at': now()}})
        path = os.path.join(evidence_routes.UPLOAD_FOLDER, evidence['stored_filename'])
        try:
            result = transcription.transcribe(path, evidence['type'], meeting.get('language'))
        except Exception as exc:  # any failure must leave the recording and a retry option
            code = exc.code if isinstance(exc, transcription.TranscriptionError) else 'unknown'
            # Meeting id and error code only: no recording content or keys in the log.
            app.logger.warning('Transcription failed for meeting %s: %s', meeting_id, code)
            db.meetings.update_one({'_id': meeting_id}, {'$set': {
                'transcription_status': 'failed', 'updated_at': now(),
                'transcription_error': {'code': code, 'message': transcription.MESSAGES[code]}}})
            activity.log_activity(db, meeting['decision_id'], TRANSCRIPTION_FAILED,
                                  f"Transcription failed: {meeting['title']}", {'ref_id': str(meeting_id), 'code': code},
                                  actor=(None, 'Transcription service'))
            return

        text = result['text'][:MAX_TRANSCRIPT]
        changes = {'transcription_status': 'completed', 'original_transcript': text, 'segments': result['segments'],
                   'duration': result['duration'], 'detected_language': result['detected_language'],
                   'completed_at': now(), 'updated_at': now()}
        if meeting.get('reviewed_transcript') is None:
            changes['transcript'] = text  # a human correction made meanwhile stays the current text
        db.meetings.update_one({'_id': meeting_id}, {'$set': changes})
        decision = db.decisions.find_one({'_id': meeting['decision_id']}) or {}
        db.evidence.update_one({'_id': evidence['_id']},
                               {'$set': {'relevance': evidence_routes.check_relevance(text, decision)}})
        activity.log_activity(db, meeting['decision_id'], TRANSCRIPTION_COMPLETED,
                              f"Transcription completed: {meeting['title']}", {'ref_id': str(meeting_id)},
                              actor=(None, 'Transcription service'))


def start_transcription(db, meeting_id):
    """Returns the claimed meeting, or None if it is already done or being worked on."""
    claimed = claim_for_transcription(db, meeting_id)
    if claimed:
        run_in_background(transcribe_meeting, current_app._get_current_object(), meeting_id)
    return claimed


# ---------- reading meetings ----------

def can_edit(meeting, decision, user):
    return (user['role'] == 'admin' or meeting.get('created_by') == user['_id']
            or (decision or {}).get('created_by') == user['_id'])


def meeting_json(m, decision=None, full=False):
    out = {
        '_id': str(m['_id']), 'title': m.get('title'), 'meeting_date': iso(m.get('meeting_date')),
        'decision_id': str(m['decision_id']) if m.get('decision_id') else None,
        'evidence_id': str(m['evidence_id']) if m.get('evidence_id') else None,
        'source_type': m.get('source_type') or 'legacy', 'source': m.get('source'),
        'original_filename': m.get('original_filename'), 'file_format': m.get('file_format'),
        'extraction': m.get('extraction'), 'language': m.get('language'),
        'detected_language': m.get('detected_language'), 'duration': m.get('duration'),
        'transcription_status': m.get('transcription_status') or 'completed',
        'transcription_error': m.get('transcription_error'), 'review_status': m.get('review_status') or 'unreviewed',
        'reviewed_at': iso(m.get('reviewed_at')), 'reviewed_by_name': m.get('reviewed_by_name'),
        'revision_count': m.get('revision_count', 0), 'created_by_name': m.get('created_by_name'),
        'created_at': iso(m.get('created_at')), 'updated_at': iso(m.get('updated_at')),
        'file_url': f"/api/evidence/{m['evidence_id']}/file" if m.get('evidence_id') and m.get('source_type') != 'pasted' else None,
    }
    if full:
        out.update({'original_transcript': m.get('original_transcript', m.get('transcript', '')),
                    'reviewed_transcript': m.get('reviewed_transcript'), 'transcript': m.get('transcript', ''),
                    'segments': m.get('segments') or [],
                    'decision': {'_id': str(decision['_id']), 'title': decision.get('title'),
                                 'status': decision.get('status')} if decision else None,
                    'can_edit': bool(m.get('source_type')) and can_edit(m, decision, g.user)})
    return out


def load_meeting(meeting_id):
    """Returns (meeting, decision, None) or (None, None, error_response)."""
    oid, err = parse_object_id(meeting_id)
    if err:
        return None, None, err
    db = get_db()
    meeting = db.meetings.find_one({'_id': oid})
    if meeting is None:
        return None, None, error('Meeting transcript not found', 404)
    return meeting, db.decisions.find_one({'_id': meeting.get('decision_id')}), None


def load_decision(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return None, err
    decision = get_db().decisions.find_one({'_id': oid})
    return (decision, None) if decision else (None, error('Decision not found', 404))


# ---------- routes ----------

@meeting_bp.route('/meetings/config', methods=['GET'])
@login_required
def meeting_config():
    """What the upload page needs to know. Never includes the key itself."""
    return jsonify({'whisper_configured': transcription.configured(),
                    'ffmpeg_available': transcription.ffmpeg_available(),
                    'scanned_pdf_reading': evidence_ai.enabled(),
                    'max_audio_mb': MAX_AUDIO_BYTES // (1024 * 1024),
                    'max_written_mb': MAX_WRITTEN_BYTES // (1024 * 1024),
                    'audio_types': list(transcription.AUDIO_TYPES), 'written_types': list(transcription.WRITTEN_TYPES),
                    'languages': transcription.LANGUAGES}), 200


@meeting_bp.route('/meetings/preview', methods=['POST'])
@login_required
def preview_written():
    """Read a written transcript and return its text without saving anything."""
    upload = request.files.get('file')
    if upload is None or not upload.filename:
        text = transcription.clean_text(request.form.get('text') or '')
        if not text:
            return error('Choose a file or paste the transcript text', 400)
        return jsonify({'text': text[:MAX_TRANSCRIPT], 'extraction': 'pasted', 'truncated': len(text) > MAX_TRANSCRIPT}), 200
    info, err = save_upload(upload, transcription.WRITTEN_TYPES, MAX_WRITTEN_BYTES)
    if err:
        return err
    try:
        text, how = transcription.extract_written(info[1], info[2])
    except transcription.ExtractionError as exc:
        return error(str(exc), 400)
    finally:
        os.remove(info[1])  # preview only: nothing is kept
    return jsonify({'text': text[:MAX_TRANSCRIPT], 'extraction': how, 'truncated': len(text) > MAX_TRANSCRIPT}), 200


@meeting_bp.route('/decisions/<decision_id>/meetings/written', methods=['POST'])
@login_required
def upload_written(decision_id):
    """Save a written transcript (file or pasted text). No AI call unless a PDF is a scan."""
    decision, err = load_decision(decision_id)
    if err:
        return err
    fields, err = meeting_fields(request.form)
    if err:
        return err
    upload = request.files.get('file')
    if upload is None or not upload.filename:
        text = transcription.clean_text(request.form.get('text') or '')
        if not 20 <= len(text) <= MAX_TRANSCRIPT:
            return error(f'Pasted transcript must be 20 to {MAX_TRANSCRIPT:,} characters', 400)
        meeting = create_meeting(get_db(), decision, fields, 'pasted', None, text, 'pasted')
        return jsonify(meeting_json(meeting)), 201

    info, err = save_upload(upload, transcription.WRITTEN_TYPES, MAX_WRITTEN_BYTES)
    if err:
        return err
    try:
        text, how = transcription.extract_written(info[1], info[2])
    except transcription.ExtractionError as exc:
        os.remove(info[1])
        return error(str(exc), 400)
    meeting = create_meeting(get_db(), decision, fields, 'written', info, text[:MAX_TRANSCRIPT], how)
    return jsonify(meeting_json(meeting)), 201


@meeting_bp.route('/decisions/<decision_id>/meetings/audio', methods=['POST'])
@login_required
def upload_audio(decision_id):
    """Save a recording, then transcribe it with Whisper in the background."""
    decision, err = load_decision(decision_id)
    if err:
        return err
    fields, err = meeting_fields(request.form)
    if err:
        return err
    if request.form.get('consent') != 'yes':
        return error('Confirm that the recording may be sent to OpenAI for transcription', 400)
    db = get_db()
    ensure_indexes(db)
    recent = db.meetings.count_documents({'created_by': g.user['_id'], 'source_type': 'audio',
                                          'created_at': {'$gte': now() - timedelta(hours=1)}})
    if recent >= MAX_AUDIO_PER_HOUR:
        return error(f'You can upload up to {MAX_AUDIO_PER_HOUR} recordings an hour. Try again later.', 429)
    info, err = save_upload(request.files.get('file'), tuple(transcription.AUDIO_TYPES), MAX_AUDIO_BYTES)
    if err:
        return err
    meeting = create_meeting(db, decision, fields, 'audio', info, '', None)
    meeting = start_transcription(db, meeting['_id']) or meeting
    return jsonify(meeting_json(meeting)), 202


@meeting_bp.route('/meetings/<meeting_id>/transcribe', methods=['POST'])
@login_required
def retry_transcription(meeting_id):
    """Start transcription again after a failure. Refused while it is running or once it is done."""
    meeting, decision, err = load_meeting(meeting_id)
    if err:
        return err
    if meeting.get('source_type') != 'audio':
        return error('Only audio recordings are transcribed', 400)
    if not can_edit(meeting, decision, g.user):
        return error('Only the uploader, the decision owner or an admin can do this', 403)
    claimed = start_transcription(get_db(), meeting['_id'])
    if claimed is None:
        return jsonify(dict(meeting_json(meeting),
                            error=f"Transcription is already {meeting.get('transcription_status')}")), 409
    return jsonify(meeting_json(claimed)), 202


@meeting_bp.route('/meetings/<meeting_id>', methods=['GET'])
@login_required
def get_meeting(meeting_id):
    """Everything the review page needs, including the processing status."""
    meeting, decision, err = load_meeting(meeting_id)
    if err:
        return err
    return jsonify(meeting_json(meeting, decision, full=True)), 200


@meeting_bp.route('/decisions/<decision_id>/transcripts', methods=['GET'])
@login_required
def decision_transcripts(decision_id):
    """Transcripts of this decision, including ones linked to it from other decisions."""
    decision, err = load_decision(decision_id)
    if err:
        return err
    db = get_db()
    linked = db.evidence_links.distinct('evidence_id', {'decision_id': decision['_id'], 'status': 'active'})
    docs = db.meetings.find({'$or': [{'decision_id': decision['_id']}, {'evidence_id': {'$in': linked}}]},
                            {'transcript': 0, 'original_transcript': 0, 'reviewed_transcript': 0, 'segments': 0})
    items = sorted((meeting_json(m) for m in docs), key=lambda m: m['created_at'] or '', reverse=True)
    return jsonify({'decision_id': str(decision['_id']), 'count': len(items), 'transcripts': items}), 200


@meeting_bp.route('/meetings/<meeting_id>/transcript', methods=['PUT'])
@login_required
def save_correction(meeting_id):
    """Save a human-reviewed version. The original and every earlier version are kept.
    Body: {"text": "...", "base_revision": <revision_count the editor started from>}"""
    meeting, decision, err = load_meeting(meeting_id)
    if err:
        return err
    if not meeting.get('source_type'):
        return error('This older transcript was added before reviewing was available, so it cannot be edited here', 400)
    if not can_edit(meeting, decision, g.user):
        return error('Only the uploader, the decision owner or an admin can edit this transcript', 403)
    if meeting.get('transcription_status') not in EDITABLE_STATES:
        return error('Wait until transcription has finished before editing', 409)
    data = request.get_json(silent=True) or {}
    text = data.get('text')
    base = data.get('base_revision')
    if not isinstance(text, str) or not isinstance(base, int) or isinstance(base, bool):
        return error('text and base_revision are required', 400)
    text = transcription.clean_text(text)
    if not 1 <= len(text) <= MAX_TRANSCRIPT:
        return error(f'Transcript must be 1 to {MAX_TRANSCRIPT:,} characters', 400)
    if base != meeting.get('revision_count', 0):
        return error('Someone saved a newer version. Reload the page to see it before editing.', 409)
    current = meeting.get('reviewed_transcript') if meeting.get('reviewed_transcript') is not None \
        else meeting.get('original_transcript', '')
    if text == current:
        return error('No changes to save', 400)

    db = get_db()
    ensure_indexes(db)
    when = now()
    revision = {'meeting_id': meeting['_id'], 'revision': base + 1, 'text': text,
                'created_by': g.user['_id'], 'created_by_name': g.user.get('name'), 'created_at': when}
    try:
        db.meeting_transcript_revisions.insert_one(revision)  # unique (meeting, revision): one winner per version
    except DuplicateKeyError:
        return error('Someone saved a newer version. Reload the page to see it before editing.', 409)
    db.meetings.update_one({'_id': meeting['_id'], 'revision_count': base}, {
        '$set': {'reviewed_transcript': text, 'transcript': text, 'review_status': 'reviewed',
                 'reviewed_at': when, 'reviewed_by': g.user['_id'], 'reviewed_by_name': g.user.get('name'),
                 'updated_at': when},
        '$inc': {'revision_count': 1}})
    activity.log_activity(db, meeting['decision_id'], TRANSCRIPT_EDITED, f"Transcript corrected: {meeting['title']}",
                          {'ref_id': str(meeting['_id']), 'revision': base + 1})
    updated = db.meetings.find_one({'_id': meeting['_id']})
    return jsonify(meeting_json(updated, decision, full=True)), 200


@meeting_bp.route('/meetings/<meeting_id>/revisions', methods=['GET'])
@login_required
def revision_history(meeting_id):
    """The original text (revision 0) and every saved correction, newest first."""
    meeting, _, err = load_meeting(meeting_id)
    if err:
        return err
    original_by = 'Whisper (AI)' if meeting.get('source_type') == 'audio' else meeting.get('created_by_name')
    items = [{'revision': 0, 'kind': 'original', 'text': meeting.get('original_transcript', meeting.get('transcript', '')),
              'created_by_name': original_by, 'created_at': iso(meeting.get('completed_at') or meeting.get('created_at'))}]
    for r in get_db().meeting_transcript_revisions.find({'meeting_id': meeting['_id']}).sort('revision', 1):
        items.append({'revision': r['revision'], 'kind': 'human_review', 'text': r['text'],
                      'created_by_name': r.get('created_by_name'), 'created_at': iso(r.get('created_at'))})
    return jsonify({'meeting_id': str(meeting['_id']), 'revisions': items[::-1]}), 200
