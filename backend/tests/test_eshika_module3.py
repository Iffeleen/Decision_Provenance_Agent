"""
Tests for Eshika's Module 3: Approval Sign-off Log.
Sign-offs are written by the Module 2 review route into Pritam's activity log
and read back through GET /api/decisions/<id>/signoffs.
Uses an in-memory fake MongoDB, so no database or internet is needed.

Run from backend/:
    python -m unittest tests/test_eshika_module3.py
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import mongomock
from bson import ObjectId
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

DECISION = {'title': 'Open a Dhaka office', 'description': 'Rent a small office in Gulshan',
            'purpose': 'Be closer to our biggest clients', 'proposed_by': 'Pia',
            'decision_date': '2026-12-20', 'importance': 'high'}


def make_ready(db, decision_id):
    """Eshika Module 2 extra: the readiness gate needs one relevant evidence file and saved risk notes."""
    oid = ObjectId(decision_id)
    if db.evidence.find_one({'decision_id': oid}):  # the test uploaded its own file: count it as relevant
        db.evidence.update_many({'decision_id': oid}, {'$set': {'relevance': {'status': 'relevant'}}})
    else:
        db.evidence.insert_one({'decision_id': oid, 'title': 'Office quote', 'relevance': {'status': 'relevant'},
                                'created_at': datetime.now(timezone.utc)})
    db.decisions.update_one({'_id': oid}, {'$set': {
        'risk_notes': [{'text': 'Rent may go up next year', 'severity': 'low', 'source': 'manual'}]}})


class EshikaModule3Test(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        for target in ('app.auth', 'app.routes.graph_routes', 'app.routes.decision_routes',
                       'app.routes.auth_routes', 'app.routes.approval_routes'):
            p = mock.patch(f'{target}.get_db', return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.ids = {}
        for name, role in [('Pia', 'proposer'), ('Ali', 'approver'), ('Bina', 'approver'), ('Auda', 'auditor')]:
            self.ids[name] = str(self.db.users.insert_one({
                'name': name, 'email': f'{name.lower()}@co.com', 'role': role,
                'password_hash': generate_password_hash('password123')}).inserted_id)
        self.login('Pia')
        self.decision_id = self.client.post('/api/decisions', json=DECISION).get_json()['_id']
        self.client.put(f'/api/decisions/{self.decision_id}/approvers',
                        json={'approver_ids': [self.ids['Ali'], self.ids['Bina']]})
        make_ready(self.db, self.decision_id)
        self.client.post(f'/api/decisions/{self.decision_id}/submit')

    def login(self, name):
        res = self.client.post('/api/auth/login', json={'email': f'{name.lower()}@co.com', 'password': 'password123'})
        self.assertEqual(res.status_code, 200, res.get_json())

    def review(self, name, action, comment='', **extra):
        self.login(name)
        return self.client.post(f'/api/decisions/{self.decision_id}/review',
                                json={'action': action, 'comment': comment, **extra})

    def signoffs(self):
        res = self.client.get(f'/api/decisions/{self.decision_id}/signoffs')
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['signoffs']

    def test_signoff_records_logged_in_user_and_server_time(self):
        before = datetime.now(timezone.utc)
        # A forged approver id and timestamp in the body must be ignored.
        res = self.review('Ali', 'approve', '', approver_id=self.ids['Bina'], signed_at='2000-01-01T00:00:00')
        self.assertEqual(res.status_code, 200, res.get_json())
        [s] = self.signoffs()
        self.assertEqual(s['approver_id'], self.ids['Ali'])
        self.assertEqual(s['approver_name'], 'Ali')
        self.assertEqual(s['action'], 'approved')
        self.assertIsNone(s['comment'])                       # empty comment is allowed for approve
        signed_at = datetime.fromisoformat(s['signed_at']).replace(tzinfo=timezone.utc)
        self.assertLess(abs(signed_at - before), timedelta(minutes=1))

    def test_comment_is_kept(self):
        self.review('Ali', 'request_changes', 'Add the monthly rent')
        [s] = self.signoffs()
        self.assertEqual((s['action'], s['comment'], s['step']), ('changes_requested', 'Add the monthly rent', 1))

    def test_history_survives_resubmission(self):
        self.review('Ali', 'request_changes', 'Add the monthly rent')
        self.login('Pia')
        self.client.put(f'/api/decisions/{self.decision_id}', json={'description': 'Rent costs 2 lakh a month'})
        self.client.post(f'/api/decisions/{self.decision_id}/submit')
        self.review('Ali', 'approve', 'Looks good now')
        self.review('Bina', 'approve')
        log = self.signoffs()
        self.assertEqual([(s['approver_name'], s['action'], s['round']) for s in log],
                         [('Ali', 'changes_requested', 1), ('Ali', 'approved', 2), ('Bina', 'approved', 2)])
        self.assertEqual(log[0]['comment'], 'Add the monthly rent')   # first-round comment not overwritten

    def test_only_the_approver_whose_turn_it_is_can_sign(self):
        self.assertEqual(self.review('Bina', 'approve').status_code, 403)   # not her turn yet
        self.assertEqual(self.review('Pia', 'approve').status_code, 403)    # proposer
        self.assertEqual(self.review('Auda', 'approve').status_code, 403)   # auditor
        self.assertEqual(self.signoffs(), [])

    def test_invalid_input_is_rejected(self):
        self.assertEqual(self.review('Ali', 'sign').status_code, 400)
        self.assertEqual(self.client.get('/api/decisions/not-an-id/signoffs').status_code, 400)
        self.assertEqual(self.client.get('/api/decisions/000000000000000000000000/signoffs').status_code, 404)
        self.assertEqual(self.signoffs(), [])

    def test_log_is_read_only_and_needs_login(self):
        url = f'/api/decisions/{self.decision_id}/signoffs'
        self.login('Ali')
        for method in (self.client.post, self.client.put, self.client.delete):
            self.assertEqual(method(url, json={}).status_code, 405)
        self.login('Auda')                                   # auditors can read the log
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get(url).status_code, 401)


if __name__ == '__main__':
    unittest.main()
