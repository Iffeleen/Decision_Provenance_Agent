"""
Tests for Ifreet's Feature 3: meeting transcript upload.

All Whisper replies here are MOCKED (no OpenAI key, no network, no charges).
They check how the app sends, splits, stores and shows transcripts, not how
accurate Whisper is on real English or Bengali speech.

Run from backend/:
    python -m unittest tests/test_meetings.py
"""
import io
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from unittest import mock

import mongomock
import requests
from bson import ObjectId

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import create_app, transcription  # noqa: E402
from app.routes import evidence_link_routes, meeting_routes  # noqa: E402
from test_evidence_ai import TYPED, make_pdf  # noqa: E402

MP3 = b'ID3\x04\x00' + b'\x00' * 200
WAV = b'RIFF\x24\x00\x00\x00WAVEfmt ' + b'\x00' * 200
M4A = b'\x00\x00\x00\x20ftypM4A ' + b'\x00' * 200
WEBM = b'\x1a\x45\xdf\xa3' + b'\x00' * 200
ROUTE_MODULES = ('graph_routes', 'decision_routes', 'evidence_routes', 'evidence_link_routes',
                 'meeting_routes', 'provenance_routes')


def whisper_reply(segments, language='english', duration=None):
    reply = {'text': ' '.join(s[2] for s in segments), 'language': language,
             'duration': duration if duration is not None else (segments[-1][1] if segments else 0),
             'segments': [{'id': i, 'start': a, 'end': b, 'text': t, 'avg_logprob': lp, 'compression_ratio': 1.2,
                           'no_speech_prob': 0.01} for i, (a, b, t, lp) in enumerate(
                               (s if len(s) == 4 else (*s, -0.2)) for s in segments)]}
    return mock.Mock(status_code=200, json=mock.Mock(return_value=reply))


def failed(status, code=None):
    return mock.Mock(status_code=status, json=mock.Mock(return_value={'error': {'code': code, 'message': 'x'}}))


def docx_bytes(paragraphs, extra=b''):
    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    body = ''.join(f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs)
    xml = extra + f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'.encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('word/document.xml', xml)
    return buf.getvalue()


class MeetingTranscriptTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        evidence_link_routes._indexed_dbs.clear()
        meeting_routes._indexed_dbs.clear()
        self.upload_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.upload_dir)
        patches = [mock.patch(f'app.routes.{m}.get_db', return_value=self.db) for m in ROUTE_MODULES]
        patches += [
            mock.patch('app.auth.get_db', return_value=self.db),
            mock.patch('app.routes.evidence_routes.UPLOAD_FOLDER', self.upload_dir),
            mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'sk-test-secret', 'EVIDENCE_AI_READING': 'off'}),
            # run the background job straight away, so tests can check its result
            mock.patch('app.routes.meeting_routes.run_in_background', side_effect=lambda f, *a: f(*a)),
            mock.patch('app.transcription.time.sleep'),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.post = mock.patch('app.transcription.requests.post').start()
        self.addCleanup(mock.patch.stopall)
        self.post.return_value = whisper_reply([(0.0, 4.5, 'Hello everyone, today we decide on the new dashboard.'),
                                                (4.5, 9.0, 'Approvals should take one click.')])
        self.client = create_app().test_client()
        self.users = {n: self.db.users.insert_one({'name': n.title(), 'email': f'{n}@co.com', 'role': r}).inserted_id
                      for n, r in [('ifreet', 'proposer'), ('other', 'proposer'), ('approver', 'approver'),
                                   ('auditor', 'auditor'), ('admin', 'admin')]}
        self.login('ifreet')
        self.d1 = self.decision('New user friendly UI')
        self.d2 = self.decision('Hire two designers')

    def login(self, name):
        with self.client.session_transaction() as sess:
            sess['user_id'] = str(self.users[name])

    def decision(self, title):
        res = self.client.post('/api/decisions', json={
            'title': title, 'description': 'Redesign the dashboard so new staff find approvals faster',
            'purpose': 'Reduce onboarding time', 'proposed_by': 'Eshika', 'decision_date': '2026-12-10',
            'importance': 'high'})
        return res.get_json()['_id']

    def audio(self, data=MP3, name='meeting.mp3', decision=None, **form):
        fields = {'title': 'UI review meeting', 'meeting_date': '2026-12-12', 'consent': 'yes', **form,
                  'file': (io.BytesIO(data), name)}
        return self.client.post(f'/api/decisions/{decision or self.d1}/meetings/audio', data=fields,
                                content_type='multipart/form-data')

    def written(self, data=None, name='notes.txt', text=None, decision=None):
        fields = {'title': 'Kickoff meeting', 'meeting_date': '2026-12-11'}
        if data is not None:
            fields['file'] = (io.BytesIO(data), name)
        if text is not None:
            fields['text'] = text
        return self.client.post(f'/api/decisions/{decision or self.d1}/meetings/written', data=fields,
                                content_type='multipart/form-data')

    def meeting(self, meeting_id):
        return self.client.get(f'/api/meetings/{meeting_id}').get_json()

    # ---------- audio ----------

    def test_english_audio_is_transcribed_stored_and_linked(self):
        res = self.audio()
        self.assertEqual(res.status_code, 202, res.get_json())
        m = self.meeting(res.get_json()['_id'])
        self.assertEqual(m['transcription_status'], 'completed')
        self.assertEqual(m['original_transcript'], '[00:00:00] Hello everyone, today we decide on the new dashboard.\n'
                                                   '[00:00:04] Approvals should take one click.')
        self.assertEqual(m['transcript'], m['original_transcript'])
        self.assertEqual((m['duration'], m['detected_language'], m['review_status']), (9.0, 'english', 'unreviewed'))
        self.assertEqual(m['decision']['title'], 'New user friendly UI')

        kwargs = self.post.call_args.kwargs
        self.assertEqual(kwargs['data']['model'], 'whisper-1')
        self.assertEqual(kwargs['data']['response_format'], 'verbose_json')
        self.assertEqual(kwargs['data']['timestamp_granularities[]'], 'segment')
        self.assertNotIn('language', kwargs['data'])  # auto-detect, so mixed meetings are not forced
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer sk-test-secret')
        self.assertEqual(kwargs['files']['file'][2], 'audio/mpeg')

        links = self.client.get(f'/api/decisions/{self.d1}/evidence-links').get_json()['links']
        self.assertEqual(links[0]['evidence']['meeting_id'], m['_id'])
        self.assertIsNotNone(links[0]['evidence']['relevance']['score'])  # checked against the transcript
        download = self.client.get(m['file_url'])
        self.assertEqual(download.data, MP3)  # original recording kept unchanged
        download.close()
        self.assertEqual(self.db.activity_logs.count_documents({'type': 'transcription_completed'}), 1)

    def test_bengali_and_other_formats(self):
        self.post.return_value = whisper_reply([(0, 3, 'নতুন ড্যাশবোর্ড সহজ হবে')], language='bengali')
        for data, name, mime in [(WAV, 'a.wav', 'audio/wav'), (M4A, 'b.m4a', 'audio/mp4'),
                                 (WEBM, 'c.webm', 'audio/webm'), (M4A, 'd.mp4', 'video/mp4')]:
            with self.subTest(name=name):
                m = self.meeting(self.audio(data, name, language='bn').get_json()['_id'])
                self.assertIn('নতুন ড্যাশবোর্ড', m['original_transcript'])
                self.assertEqual(self.post.call_args.kwargs['data']['language'], 'bn')
                self.assertEqual(self.post.call_args.kwargs['files']['file'][2], mime)

    def test_uncertain_segments_are_flagged_not_removed(self):
        self.post.return_value = whisper_reply([(0, 2, 'Clear words', -0.1), (2, 4, 'mumbled words', -1.6)])
        m = self.meeting(self.audio().get_json()['_id'])
        self.assertEqual([s['uncertain'] for s in m['segments']], [False, True])
        self.assertIn('mumbled words', m['original_transcript'])

    def test_long_recording_is_split_and_joined_in_order(self):
        parts = []
        for i in range(2):
            path = os.path.join(self.upload_dir, f'piece{i}.mp3')
            with open(path, 'wb') as f:
                f.write(MP3)
            parts.append(path)
        self.post.side_effect = [whisper_reply([(0, 590, 'First ten minutes.')], duration=600),
                                 whisper_reply([(0, 30, 'Second part.')], duration=45)]
        with mock.patch.object(transcription, 'WHISPER_MAX_BYTES', 10), \
                mock.patch.object(transcription, 'ffmpeg_available', return_value=True), \
                mock.patch.object(transcription, 'split_audio', return_value=parts):
            m = self.meeting(self.audio().get_json()['_id'])
        self.assertEqual(m['original_transcript'], '[00:00:00] First ten minutes.\n[00:10:00] Second part.')
        self.assertEqual(m['duration'], 645.0)

    def test_long_recording_without_ffmpeg_fails_clearly(self):
        with mock.patch.object(transcription, 'WHISPER_MAX_BYTES', 10), \
                mock.patch.object(transcription, 'ffmpeg_available', return_value=False):
            m = self.meeting(self.audio().get_json()['_id'])
        self.assertEqual((m['transcription_status'], m['transcription_error']['code']), ('failed', 'too_large'))
        self.post.assert_not_called()

    def test_api_failures_keep_recording_and_retry_works(self):
        cases = [(failed(401), 'invalid_key', 1), (failed(429, 'insufficient_quota'), 'quota', 1),
                 (failed(429, 'rate_limit_exceeded'), 'rate_limited', 2), (failed(503), 'server', 2),
                 (requests.ConnectionError('down'), 'network', 2), (requests.Timeout('slow'), 'timeout', 1)]
        for outcome, code, calls in cases:
            with self.subTest(code=code):
                self.post.reset_mock()
                self.post.side_effect = outcome if isinstance(outcome, Exception) else None
                self.post.return_value = outcome
                with self.assertLogs('app', level='WARNING') as logs:
                    meeting_id = self.audio().get_json()['_id']
                m = self.meeting(meeting_id)
                self.assertEqual((m['transcription_status'], m['transcription_error']['code']), ('failed', code))
                self.assertEqual(self.post.call_count, calls)
                self.assertNotIn('sk-test-secret', ' '.join(logs.output))
        self.post.side_effect = None
        self.post.return_value = whisper_reply([(0, 2, 'Worked this time.')])
        retry = self.client.post(f'/api/meetings/{meeting_id}/transcribe')
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(self.meeting(meeting_id)['transcription_status'], 'completed')

    def test_missing_key_fails_without_calling_openai(self):
        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': ''}):
            config = self.client.get('/api/meetings/config').get_json()
            m = self.meeting(self.audio().get_json()['_id'])
        self.assertFalse(config['whisper_configured'])
        self.assertNotIn('sk-', str(config))
        self.assertEqual(m['transcription_error']['code'], 'not_configured')
        self.post.assert_not_called()

    def test_duplicate_transcription_requests_are_refused(self):
        meeting_id = self.audio().get_json()['_id']
        self.assertEqual(self.client.post(f'/api/meetings/{meeting_id}/transcribe').status_code, 409)  # done
        self.assertEqual(self.post.call_count, 1)
        with mock.patch('app.routes.meeting_routes.run_in_background'):  # job never finishes
            stuck = self.audio().get_json()['_id']
            self.assertEqual(self.meeting(stuck)['transcription_status'], 'pending')
            self.assertEqual(self.client.post(f'/api/meetings/{stuck}/transcribe').status_code, 409)
            self.db.meetings.update_one({'_id': ObjectId(stuck)}, {'$set': {
                'processing_started_at': datetime.now(timezone.utc) - timedelta(hours=1)}})
            self.assertEqual(self.client.post(f'/api/meetings/{stuck}/transcribe').status_code, 202)  # lost job

    def test_bad_audio_uploads_are_rejected(self):
        cases = [(b'<html>not audio</html>', 'fake.mp3', 400), (b'OggS' + b'\x00' * 20, 'talk.ogg', 400),
                 (b'', 'empty.mp3', 400), (MP3, 'meeting.exe', 400)]
        for data, name, status in cases:
            with self.subTest(name=name):
                self.assertEqual(self.audio(data, name).status_code, status)
        self.assertEqual(self.audio(consent='').status_code, 400)
        self.assertEqual(self.audio(title='x').status_code, 400)
        self.assertEqual(self.audio(language='fr').status_code, 400)
        with mock.patch.object(meeting_routes, 'MAX_AUDIO_BYTES', 100):
            self.assertEqual(self.audio().status_code, 413)
        self.assertEqual(os.listdir(self.upload_dir), [])
        self.assertEqual(self.db.meetings.count_documents({}), 0)
        self.post.assert_not_called()

    def test_hourly_upload_limit(self):
        with mock.patch.object(meeting_routes, 'MAX_AUDIO_PER_HOUR', 1):
            self.assertEqual(self.audio().status_code, 202)
            self.assertEqual(self.audio().status_code, 429)

    # ---------- written ----------

    def test_written_formats_keep_labels_and_timestamps_without_ai(self):
        srt = b'1\n00:00:01,000 --> 00:00:04,000\nEshika: We need a simpler dashboard.\n\n2\n00:00:05,000 --> 00:00:07,000\nIfreet: Agreed.\n'
        vtt = b'WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v Eshika>Approvals in one click.\n'
        cases = [(b'Eshika: Approvals take too long.\nIfreet: Let us fix it.', 'notes.txt', 'Ifreet: Let us fix it.'),
                 (make_pdf([(TYPED, False)]), 'minutes.pdf', 'dashboard redesign'),
                 (docx_bytes(['Eshika: First point.', 'Ifreet: Second point.']), 'minutes.docx', 'Eshika: First point.\nIfreet: Second point.'),
                 (srt, 'call.srt', '00:00:01,000 --> 00:00:04,000\nEshika: We need a simpler dashboard.'),
                 (vtt, 'call.vtt', '<v Eshika>Approvals in one click.')]
        for data, name, expected in cases:
            with self.subTest(name=name):
                res = self.written(data, name)
                self.assertEqual(res.status_code, 201, res.get_json())
                m = self.meeting(res.get_json()['_id'])
                self.assertIn(expected, m['original_transcript'])
                self.assertEqual((m['transcription_status'], m['source_type']), ('completed', 'written'))
        self.post.assert_not_called()  # written transcripts never go to Whisper
        listed = self.client.get(f'/api/decisions/{self.d1}/transcripts').get_json()
        self.assertEqual(listed['count'], 5)

    def test_preview_saves_nothing_and_paste_works(self):
        res = self.client.post('/api/meetings/preview', data={'file': (io.BytesIO(docx_bytes(['Hello there'])), 'a.docx')},
                               content_type='multipart/form-data')
        self.assertEqual((res.status_code, res.get_json()['text']), (200, 'Hello there'))
        self.assertEqual(os.listdir(self.upload_dir), [])
        self.assertEqual(self.db.meetings.count_documents({}) + self.db.evidence.count_documents({}), 0)
        pasted = self.written(text='Eshika: This was pasted from my notes app.')
        self.assertEqual(pasted.status_code, 201)
        m = self.meeting(pasted.get_json()['_id'])
        self.assertEqual((m['source_type'], m['file_url']), ('pasted', None))
        self.assertEqual(self.written(text='too short').status_code, 400)

    def test_bad_written_files_are_rejected(self):
        cases = [(b'not a zip', 'x.docx'), (docx_bytes(['a'], b'<!DOCTYPE x [<!ENTITY a "b">]>'), 'evil.docx'),
                 (b'00:00:01.000 --> 00:00:02.000\nno header', 'x.vtt'), (b'no timestamps at all', 'x.srt'),
                 (b'%PDF-1.4 broken', 'x.pdf'), (make_pdf([('', False)]), 'scan.pdf'), (b'\x00\x01binary', 'x.txt'),
                 (b'text', 'x.rtf')]
        for data, name in cases:
            with self.subTest(name=name):
                self.assertEqual(self.written(data, name).status_code, 400)
        self.assertEqual(os.listdir(self.upload_dir), [])

    # ---------- review, history, links ----------

    def test_corrections_keep_original_and_history(self):
        meeting_id = self.audio().get_json()['_id']
        original = self.meeting(meeting_id)['original_transcript']
        fixed = original.replace('one click', 'a single click')
        res = self.client.put(f'/api/meetings/{meeting_id}/transcript', json={'text': fixed, 'base_revision': 0})
        self.assertEqual(res.status_code, 200, res.get_json())
        m = res.get_json()
        self.assertEqual((m['original_transcript'], m['reviewed_transcript'], m['transcript']), (original, fixed, fixed))
        self.assertEqual((m['review_status'], m['reviewed_by_name'], m['revision_count']), ('reviewed', 'Ifreet', 1))
        stale = self.client.put(f'/api/meetings/{meeting_id}/transcript', json={'text': fixed + '!', 'base_revision': 0})
        self.assertEqual(stale.status_code, 409)
        same = self.client.put(f'/api/meetings/{meeting_id}/transcript', json={'text': fixed, 'base_revision': 1})
        self.assertEqual(same.status_code, 400)
        history = self.client.get(f'/api/meetings/{meeting_id}/revisions').get_json()['revisions']
        self.assertEqual([(r['revision'], r['kind']) for r in history], [(1, 'human_review'), (0, 'original')])
        self.assertEqual(history[1]['created_by_name'], 'Whisper (AI)')
        why = self.client.get(f'/api/decisions/{self.d1}/why').get_json()  # Pritam's page shows the reviewed text
        self.assertIn('a single click', why['meetings'][0]['transcript'])
        self.assertEqual(self.db.activity_logs.count_documents({'type': 'transcript_edited'}), 1)

    def test_many_transcripts_linking_and_delete_protection(self):
        a = self.written(b'Eshika: first meeting notes here.', 'one.txt').get_json()
        self.written(b'Ifreet: second meeting notes here.', 'two.txt')
        self.assertEqual(self.client.get(f'/api/decisions/{self.d1}/transcripts').get_json()['count'], 2)
        link = self.client.post(f'/api/decisions/{self.d2}/evidence-links', json={'evidence_id': a['evidence_id']})
        self.assertEqual(link.status_code, 201)
        self.assertEqual(self.client.post(f'/api/decisions/{self.d2}/evidence-links',
                                          json={'evidence_id': a['evidence_id']}).status_code, 409)
        other = self.client.get(f'/api/decisions/{self.d2}/transcripts').get_json()
        self.assertEqual([t['_id'] for t in other['transcripts']], [a['_id']])
        self.assertEqual(self.client.delete(f"/api/evidence/{a['evidence_id']}").status_code, 409)
        self.assertEqual(self.db.evidence.count_documents({}), 2)  # linking never copied a file

    def test_permissions(self):
        meeting_id = self.audio().get_json()['_id']
        self.login('other')
        self.assertFalse(self.meeting(meeting_id)['can_edit'])
        self.assertEqual(self.client.put(f'/api/meetings/{meeting_id}/transcript',
                                         json={'text': 'changed', 'base_revision': 0}).status_code, 403)
        self.assertEqual(self.client.post(f'/api/meetings/{meeting_id}/transcribe').status_code, 403)
        self.login('auditor')
        self.assertEqual(self.audio().status_code, 403)
        self.assertEqual(self.meeting(meeting_id)['transcription_status'], 'completed')  # can still read
        self.login('admin')
        self.assertTrue(self.meeting(meeting_id)['can_edit'])
        with self.client.session_transaction() as sess:
            sess.clear()
        for res in (self.client.get(f'/api/meetings/{meeting_id}'), self.audio(),
                    self.client.get(f'/api/decisions/{self.d1}/transcripts'), self.client.get('/api/meetings/config')):
            self.assertEqual(res.status_code, 401)

    def test_invalid_ids_and_persistence(self):
        missing = str(ObjectId())
        self.assertEqual(self.client.get('/api/meetings/bad').status_code, 400)
        self.assertEqual(self.client.get(f'/api/meetings/{missing}').status_code, 404)
        self.assertEqual(self.audio(decision=missing).status_code, 404)
        self.assertEqual(self.client.get('/api/decisions/bad/transcripts').status_code, 400)
        meeting_id = self.audio().get_json()['_id']
        self.assertEqual(self.client.put(f'/api/meetings/{meeting_id}/transcript', json={'text': 'x'}).status_code, 400)
        self.client = create_app().test_client()  # a restart
        self.login('ifreet')
        self.assertEqual(self.meeting(meeting_id)['transcription_status'], 'completed')


if __name__ == '__main__':
    unittest.main()
