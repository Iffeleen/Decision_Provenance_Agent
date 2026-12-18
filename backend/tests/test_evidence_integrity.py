"""
Tests for Ifreet's Feature 2 extras: SHA-256 fingerprints, integrity badges and PDF Key Facts.
Uses a fake MongoDB, a temporary upload folder and controlled test files only.

Run from backend/:
    python -m unittest tests/test_evidence_integrity.py
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import mongomock
from bson import ObjectId

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import create_app, key_facts  # noqa: E402
from test_evidence_ai import make_pdf  # noqa: E402

EXAMPLE = 'The project budget is BDT 500,000 and must be completed within 6 months starting 1 January 2027.'
ROUTE_MODULES = ('graph_routes', 'decision_routes', 'evidence_routes')


class IntegrityAndKeyFactsTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        self.upload_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.upload_dir)
        patches = [mock.patch(f'app.routes.{m}.get_db', return_value=self.db) for m in ROUTE_MODULES]
        patches += [mock.patch('app.auth.get_db', return_value=self.db),
                    mock.patch('app.routes.evidence_routes.UPLOAD_FOLDER', self.upload_dir),
                    mock.patch.dict(os.environ, {'EVIDENCE_AI_READING': 'off', 'GEMINI_API_KEY': 'test-key'})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.users = {n: self.db.users.insert_one({'name': n.title(), 'email': f'{n}@co.com', 'role': r}).inserted_id
                      for n, r in [('ifreet', 'proposer'), ('auditor', 'auditor')]}
        self.login('ifreet')
        self.decision_id = self.client.post('/api/decisions', json={
            'title': 'Approve project budget', 'description': 'Budget and timeline for the dashboard project',
            'purpose': 'Fund the project', 'proposed_by': 'Ifreet', 'decision_date': '2026-12-18',
            'importance': 'high'}).get_json()['_id']

    def login(self, name):
        with self.client.session_transaction() as sess:
            sess['user_id'] = str(self.users[name])

    def upload(self, data, name):
        res = self.client.post(f'/api/decisions/{self.decision_id}/evidence',
                               data={'file': (io.BytesIO(data), name)}, content_type='multipart/form-data')
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()

    def stored_path(self, evidence_id):
        doc = self.db.evidence.find_one({'_id': ObjectId(evidence_id)})
        return os.path.join(self.upload_dir, doc['stored_filename'])

    def check(self, evidence_id):
        return self.client.get(f'/api/evidence/{evidence_id}/integrity').get_json()

    # ---------- fingerprints and badges ----------

    def test_fingerprint_is_sha256_of_the_original_bytes(self):
        data = b'item,cost\ndesign,500\n'
        ev = self.upload(data, 'budget.csv')
        self.assertEqual(ev['original_sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(ev['integrity_status'], 'verified')
        listed = self.client.get(f'/api/decisions/{self.decision_id}/evidence').get_json()['evidence'][0]
        self.assertEqual((listed['original_sha256'], listed['integrity_status']), (ev['original_sha256'], 'verified'))

    def test_unchanged_file_is_verified_and_one_changed_byte_is_detected(self):
        ev = self.upload(make_pdf([(EXAMPLE, False)]), 'budget.pdf')
        result = self.check(ev['_id'])
        self.assertEqual((result['integrity_status'], result['current_sha256']), ('verified', ev['original_sha256']))
        self.assertIsNotNone(result['last_verified_at'])

        path = self.stored_path(ev['_id'])
        with open(path, 'r+b') as f:  # flip one byte of the stored copy
            f.seek(20)
            byte = f.read(1)
            f.seek(20)
            f.write(bytes([byte[0] ^ 1]))
        result = self.check(ev['_id'])
        self.assertEqual(result['integrity_status'], 'changed')
        self.assertNotEqual(result['current_sha256'], result['original_sha256'])
        doc = self.db.evidence.find_one({'_id': ObjectId(ev['_id'])})
        self.assertEqual(doc['original_sha256'], ev['original_sha256'])  # the original is never rewritten
        self.assertEqual(doc['extraction_status'], 'outdated')           # facts from the old file are flagged

        download = self.client.get(f"/api/evidence/{ev['_id']}/file")
        self.assertEqual(download.headers['X-Evidence-Integrity'], 'changed')
        download.close()
        refused = self.client.post(f"/api/evidence/{ev['_id']}/key-facts")  # no new facts from a changed file
        self.assertEqual(refused.status_code, 409)
        statuses = [l['metadata']['how'] + ':' + l['metadata']['status']
                    for l in self.db.activity_logs.find({'type': 'evidence_integrity_checked'})]
        self.assertEqual(statuses, ['manual:verified', 'manual:changed', 'download:changed', 'key facts:changed'])

    def test_old_evidence_without_fingerprint_is_not_verified(self):
        name = 'old.csv'
        with open(os.path.join(self.upload_dir, name), 'wb') as f:
            f.write(b'a,b\n')
        old_id = self.db.evidence.insert_one({'decision_id': ObjectId(self.decision_id), 'title': 'Old file',
                                              'type': 'csv', 'stored_filename': name, 'original_filename': name,
                                              'created_at': datetime(2026, 11, 1, tzinfo=timezone.utc)}).inserted_id
        self.assertEqual(self.check(str(old_id))['integrity_status'], 'unverified')
        self.assertNotIn('original_sha256', self.db.evidence.find_one({'_id': old_id}))  # no fingerprint invented
        listed = self.client.get(f'/api/decisions/{self.decision_id}/evidence').get_json()['evidence'][0]
        self.assertEqual(listed['integrity_status'], 'unverified')  # result of the check above is saved

    def test_missing_or_unreadable_file_is_verification_failed(self):
        ev = self.upload(b'a,b\n1,2\n', 'data.csv')
        with mock.patch('app.routes.evidence_routes.file_sha256', side_effect=PermissionError):
            self.assertEqual(self.check(ev['_id'])['integrity_status'], 'failed')
        os.remove(self.stored_path(ev['_id']))
        self.assertEqual(self.check(ev['_id'])['integrity_status'], 'failed')

    def test_integrity_check_permissions_and_bad_ids(self):
        ev = self.upload(b'a,b\n', 'x.csv')
        self.login('auditor')
        self.assertEqual(self.check(ev['_id'])['integrity_status'], 'verified')  # auditors can verify
        self.assertEqual(self.client.get('/api/evidence/bad/integrity').status_code, 400)
        self.assertEqual(self.client.get(f'/api/evidence/{ObjectId()}/integrity').status_code, 404)
        with self.client.session_transaction() as sess:
            sess.clear()
        self.assertEqual(self.client.get(f"/api/evidence/{ev['_id']}/integrity").status_code, 401)

    # ---------- Key Facts ----------

    def test_pdf_key_facts_with_pages_and_sources(self):
        ev = self.upload(make_pdf([('Introduction page.', False), (EXAMPLE, False)]), 'plan.pdf')
        self.assertEqual(ev['extraction_status'], 'done')
        self.assertEqual(ev['extracted_from_sha256'], ev['original_sha256'])
        facts = {f['label']: f for f in ev['key_facts']}
        self.assertEqual(facts['Budget']['value'], 'BDT 500,000')
        self.assertEqual(facts['Duration']['value'], '6 months')
        self.assertEqual(facts['Start date']['value'], '1 January 2027')
        for f in facts.values():
            self.assertEqual(f['page'], 2)
            self.assertIn(f['value'], f['text'])  # the supporting sentence holds the exact value
            self.assertEqual(f['source'], 'pdf_text')

    def test_same_file_is_not_extracted_twice(self):
        pdf = make_pdf([(EXAMPLE, False)])
        with mock.patch('app.routes.evidence_routes.key_facts.extract', wraps=key_facts.extract) as spy:
            first = self.upload(pdf, 'a.pdf')
            second = self.upload(pdf, 'copy.pdf')
            again = self.client.post(f"/api/evidence/{first['_id']}/key-facts").get_json()
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(second['key_facts'], first['key_facts'])
        self.assertEqual(again['key_facts'], first['key_facts'])

    def test_scanned_pdf_reuses_the_saved_ai_reading(self):
        reply = {'content_kind': 'handwritten', 'languages': ['en'], 'diagrams': [],
                 'text': '--- Page 1 ---\nNotes\n--- Page 2 ---\nBudget: Tk. 2,00,000 for 3 months.'}
        gemini = mock.Mock()
        gemini.models.generate_content.return_value = mock.Mock(text=json.dumps(reply))
        with mock.patch.dict(os.environ, {'EVIDENCE_AI_READING': 'on'}), \
                mock.patch('app.evidence_ai.genai.Client', return_value=gemini):
            ev = self.upload(make_pdf([('', False), ('', False)]), 'scan.pdf')
        self.assertEqual(gemini.models.generate_content.call_count, 1)  # only the AI reading, no extra call
        self.assertEqual(ev['ai_reading']['status'], 'done')            # handwriting reading still works
        facts = {f['label']: f for f in ev['key_facts']}
        self.assertEqual((facts['Budget']['value'], facts['Budget']['page'], facts['Budget']['source']),
                         ('Tk. 2,00,000', 2, 'ai_reading'))
        self.assertEqual(facts['Duration']['value'], '3 months')

    def test_failures_and_non_pdfs_never_break_uploads(self):
        with mock.patch('app.routes.evidence_routes.key_facts.extract', side_effect=ValueError('bad')):
            ev = self.upload(make_pdf([(EXAMPLE, False)]), 'odd.pdf')
        self.assertEqual((ev['extraction_status'], ev['key_facts']), ('failed', []))
        retry = self.client.post(f"/api/evidence/{ev['_id']}/key-facts").get_json()  # works once fixed
        self.assertEqual(retry['extraction_status'], 'done')
        csv = self.upload(b'a,b\n', 'x.csv')
        self.assertNotIn('extraction_status', csv)
        self.assertEqual(self.client.post(f"/api/evidence/{csv['_id']}/key-facts").status_code, 400)
        blank = self.upload(make_pdf([('', False)]), 'blank.pdf')  # scan with AI reading off
        self.assertEqual(blank['extraction_status'], 'no_text')


class ExtractorTest(unittest.TestCase):
    def facts(self, *pages, ai_text=None):
        return [(f['label'], f['value'], f['needs_review']) for f in key_facts.extract(list(pages), ai_text)]

    def test_example_from_the_brief(self):
        self.assertEqual(self.facts(EXAMPLE), [('Budget', 'BDT 500,000', False), ('Duration', '6 months', False),
                                               ('Start date', '1 January 2027', False)])

    def test_payment_terms_percentages_and_exact_values(self):
        got = self.facts('Payment terms: 30% advance, balance payable within 30 days. VAT 15% applies. '
                         'Total cost Tk. 2,50,000. Fee USD 1,250.50. Paid in 3 equal monthly installments.')
        self.assertIn(('Payment terms', '30% advance', False), got)
        self.assertIn(('Payment terms', 'payable within 30 days', False), got)
        self.assertIn(('Tax / VAT', '15%', False), got)
        self.assertIn(('Cost', 'Tk. 2,50,000', False), got)
        self.assertIn(('Fee', 'USD 1,250.50', False), got)
        self.assertIn(('Payment terms', 'in 3 equal monthly installments', False), got)

    def test_bengali(self):
        got = self.facts('প্রকল্পের বাজেট ৫,০০,০০০ টাকা এবং ৬ মাসের মধ্যে শেষ করতে হবে। শুরু ১ জানুয়ারি ২০২৭।')
        self.assertEqual(got, [('Budget', '৫,০০,০০০ টাকা', False), ('Duration', '৬ মাস', False),
                               ('Start date', '১ জানুয়ারি ২০২৭', False)])

    def test_unclear_values_are_flagged_not_guessed(self):
        got = {v: r for _, v, r in self.facts('Signed 03/04/2027. Deadline 25/12/2027. Price $400. '
                                              'The budget is USD 4,500. Later the budget is USD 5,000.')}
        self.assertTrue(got['03/04/2027'])   # dd/mm or mm/dd?
        self.assertFalse(got['25/12/2027'])  # only one reading possible
        self.assertTrue(got['$400'])         # "$" alone
        self.assertTrue(got['USD 4,500'] and got['USD 5,000'])  # two different budgets

    def test_no_facts_in_ordinary_text_and_repeats_merged(self):
        self.assertEqual(self.facts('Approvals should take one click. The team of 5 met in room 12.'), [])
        merged = key_facts.extract(['Budget BDT 9,000.', 'Again: budget BDT 9,000.'])
        self.assertEqual((len(merged), merged[0]['page'], merged[0]['also_on_pages']), (1, 1, [2]))


if __name__ == '__main__':
    unittest.main()
