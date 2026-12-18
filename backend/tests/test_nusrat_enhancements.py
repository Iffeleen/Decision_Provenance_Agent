"""
Tests for Nusrat Jamal Eshika's extra enhancements.
Module 2: risk-aware routing, readiness gate, backend permission checks.
Module 3: approve with eyes open, approval snapshot, change flag.
Uses an in-memory fake MongoDB and a temporary upload folder.

Run from backend/:
    python -m unittest tests/test_nusrat_enhancements.py
"""
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import mongomock
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

DECISION = {'title': 'Open a Dhaka office', 'description': 'Rent a small office in Gulshan for the sales team',
            'purpose': 'Be closer to our biggest clients in Gulshan', 'proposed_by': 'Pia',
            'decision_date': '2026-12-20', 'importance': 'high'}
LOW = {'text': 'Rent may go up next year', 'severity': 'low', 'source': 'manual'}
HIGH = {'text': 'Lease locks us in for 5 years', 'severity': 'high', 'source': 'manual'}
QUOTE = b'Office rent quote in Gulshan for the sales team, close to our biggest clients.'


class NusratEnhancementsTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        self.upload_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.upload_dir, True)
        patches = [mock.patch(f'{t}.get_db', return_value=self.db) for t in (
            'app.auth', 'app.routes.graph_routes', 'app.routes.decision_routes', 'app.routes.auth_routes',
            'app.routes.approval_routes', 'app.routes.evidence_routes', 'app.routes.risk_notes_routes')]
        patches += [mock.patch('app.routes.evidence_routes.UPLOAD_FOLDER', self.upload_dir),
                    mock.patch('app.routes.approval_routes.UPLOAD_FOLDER', self.upload_dir)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.ids = {}
        for name, role in [('Pia', 'proposer'), ('Paul', 'proposer'), ('Ali', 'approver'),
                           ('Bina', 'approver'), ('Adam', 'admin')]:
            self.ids[name] = str(self.db.users.insert_one({
                'name': name, 'email': f'{name.lower()}@co.com', 'role': role,
                'password_hash': generate_password_hash('password123')}).inserted_id)

    # ---- helpers ----
    def login(self, name):
        res = self.client.post('/api/auth/login', json={'email': f'{name.lower()}@co.com', 'password': 'password123'})
        self.assertEqual(res.status_code, 200, res.get_json())

    def new_decision(self, importance='high'):
        self.login('Pia')
        return self.client.post('/api/decisions', json=dict(DECISION, importance=importance)).get_json()['_id']

    def upload(self, did, content=QUOTE):
        return self.client.post(f'/api/decisions/{did}/evidence', content_type='multipart/form-data',
                                data={'title': 'Rent quote', 'file': (io.BytesIO(content), 'quote.txt')})

    def risks(self, did, *notes):
        return self.client.put(f'/api/decisions/{did}/risk-notes', json={'risk_notes': list(notes)})

    def approvers(self, did, *names):
        return self.client.put(f'/api/decisions/{did}/approvers', json={'approver_ids': [self.ids[n] for n in names]})

    def ready_decision(self, *notes, approvers=('Ali', 'Bina')):
        did = self.new_decision()
        self.assertEqual(self.upload(did).status_code, 201)
        self.assertEqual(self.risks(did, *notes).status_code, 200)
        self.approvers(did, *approvers)
        res = self.client.post(f'/api/decisions/{did}/submit')
        self.assertEqual(res.status_code, 200, res.get_json())
        return did

    def review(self, name, did, action, comment='', **extra):
        self.login(name)
        return self.client.post(f'/api/decisions/{did}/review', json={'action': action, 'comment': comment, **extra})

    # ---- Module 2: readiness gate ----
    def test_readiness_gate_lists_what_is_missing(self):
        did = self.new_decision()
        self.approvers(did, 'Ali')
        res = self.client.post(f'/api/decisions/{did}/submit')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(len(res.get_json()['missing']), 2)      # no evidence, no risk notes

        self.upload(did, b'Totally unrelated text about football and weather.')  # possibly_unrelated
        self.risks(did, LOW)
        gate = self.client.get(f'/api/decisions/{did}/readiness').get_json()
        self.assertFalse(gate['ready'])
        self.assertEqual(gate['missing'], ['Attach at least one relevant evidence file'])

        self.upload(did)
        gate = self.client.get(f'/api/decisions/{did}/readiness').get_json()
        self.assertTrue(gate['ready'], gate)
        self.assertEqual(self.client.post(f'/api/decisions/{did}/submit').status_code, 200)

    # ---- Module 2: risk-aware routing ----
    def test_high_risk_or_critical_needs_second_approver(self):
        did = self.new_decision()
        self.upload(did)
        self.risks(did, LOW, HIGH)
        self.approvers(did, 'Ali')
        res = self.client.post(f'/api/decisions/{did}/submit')
        self.assertEqual(res.status_code, 400)
        self.assertIn('Assign at least 2 approvers, because it has a High-severity risk', res.get_json()['missing'])
        self.approvers(did, 'Ali', 'Bina')
        self.assertEqual(self.client.post(f'/api/decisions/{did}/submit').status_code, 200)

        critical = self.new_decision(importance='critical')
        self.upload(critical)
        self.risks(critical, LOW)
        self.approvers(critical, 'Ali')
        res = self.client.post(f'/api/decisions/{critical}/submit')
        self.assertIn('Assign at least 2 approvers, because it is critical', res.get_json()['missing'])

    def test_low_risk_decision_needs_only_one_approver(self):
        did = self.ready_decision(LOW, approvers=('Ali',))
        self.assertEqual(self.review('Ali', did, 'approve').get_json()['status'], 'approved')

    # ---- Module 2: backend permission checks ----
    def test_backend_blocks_wrong_users_even_without_the_ui(self):
        did = self.new_decision()
        self.login('Ali')   # approver
        self.assertEqual(self.risks(did, LOW).status_code, 403)
        self.assertEqual(self.upload(did).status_code, 403)
        self.login('Paul')  # another proposer
        self.assertEqual(self.risks(did, LOW).status_code, 403)
        self.assertEqual(self.upload(did).status_code, 403)
        self.login('Pia')
        eid = self.upload(did).get_json()['_id']
        self.login('Paul')
        self.assertEqual(self.client.delete(f'/api/evidence/{eid}').status_code, 403)
        self.login('Adam')  # admin may
        self.assertEqual(self.risks(did, LOW).status_code, 200)

    def test_risk_notes_locked_while_under_review(self):
        did = self.ready_decision(LOW)
        self.login('Pia')
        self.assertEqual(self.risks(did, HIGH).status_code, 409)

    # ---- Module 3: approve with eyes open ----
    def test_approver_must_acknowledge_each_high_risk(self):
        did = self.ready_decision(LOW, HIGH)
        self.assertEqual(self.review('Ali', did, 'approve').status_code, 400)
        res = self.review('Ali', did, 'approve', acknowledged_risks=['something else'])
        self.assertEqual(res.get_json()['unacknowledged'], [HIGH['text']])
        res = self.review('Ali', did, 'approve', acknowledged_risks=[HIGH['text']])
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json()['approval_steps'][0]['acknowledged_risks'], [HIGH['text']])
        # rejecting or asking for changes doesn't need the ticks
        self.assertEqual(self.review('Bina', did, 'request_changes', 'Shorter lease please').status_code, 200)

        log = self.client.get(f'/api/decisions/{did}/signoffs').get_json()['signoffs']
        self.assertEqual(log[0]['acknowledged_risks'], [HIGH['text']])
        self.assertEqual(log[1]['acknowledged_risks'], [])

    # ---- Module 3: snapshot + change flag ----
    def test_snapshot_flags_evidence_changed_after_approval(self):
        did = self.ready_decision(LOW, approvers=('Ali',))
        self.review('Ali', did, 'approve')
        body = self.client.get(f'/api/decisions/{did}/signoffs').get_json()
        snap = body['signoffs'][0]['snapshot']
        self.assertEqual(len(snap['evidence']), 1)
        self.assertEqual(len(snap['evidence'][0]['sha256']), 64)
        self.assertEqual(snap['risk_notes'], [{'text': LOW['text'], 'severity': 'low'}])
        self.assertEqual(body['signoffs'][0]['evidence_changes'], [])
        self.assertFalse(body['evidence_changed_after_approval'])

        stored = self.db.evidence.find_one()['stored_filename']   # someone edits the file on disk
        with open(os.path.join(self.upload_dir, stored), 'ab') as f:
            f.write(b' Rent doubled.')
        self.login('Pia')
        self.upload(did)                                           # and a new file is added later
        body = self.client.get(f'/api/decisions/{did}/signoffs').get_json()
        changes = sorted(c['change'] for c in body['signoffs'][0]['evidence_changes'])
        self.assertEqual(changes, ['added', 'file_changed'])
        self.assertTrue(body['evidence_changed_after_approval'])
        self.assertEqual(body['signoffs'][0]['snapshot'], snap)    # the old record is never overwritten

    def test_old_signoffs_without_snapshot_still_load(self):
        did = self.ready_decision(LOW, approvers=('Ali',))
        self.review('Ali', did, 'approve')
        self.db.activity_logs.update_many({}, {'$unset': {'metadata.snapshot': ''}})
        body = self.client.get(f'/api/decisions/{did}/signoffs').get_json()
        self.assertIsNone(body['signoffs'][0]['evidence_changes'])


if __name__ == '__main__':
    unittest.main()
