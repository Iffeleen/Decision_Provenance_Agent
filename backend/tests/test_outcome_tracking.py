"""
Tests for Pritam's Module 4: Outcome Tracking.
Uses an in-memory fake MongoDB (mongomock), so no database or internet is needed.

Run from backend/:
    python -m unittest tests/test_outcome_tracking.py
"""
import os
import sys
import unittest
from datetime import date, timedelta
from unittest import mock

import mongomock
from bson import ObjectId
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

MODULES = ('app.auth', 'app.routes.auth_routes', 'app.routes.graph_routes', 'app.routes.decision_routes',
           'app.routes.approval_routes', 'app.routes.provenance_routes', 'app.routes.outcome_routes',
           'app.routes.search_routes')
DECISION = {'title': 'Open a Dhaka office', 'description': 'Rent a small office in Gulshan',
            'purpose': 'Be closer to our biggest clients', 'proposed_by': 'Pia',
            'decision_date': '2026-12-20', 'importance': 'high'}
GOOD = {'expected': 'Win two new clients within six months', 'actual': 'Signed one new client so far',
        'result': 'partly_met', 'measured_on': date.today().isoformat(), 'notes': 'Second client expected in Q1'}


class OutcomeTrackingTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        for target in MODULES:
            p = mock.patch(f'{target}.get_db', return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.ids = {}
        for name, role in [('Pia', 'proposer'), ('Paul', 'proposer'), ('Ali', 'approver'),
                           ('Auda', 'auditor'), ('Adam', 'admin')]:
            self.ids[name] = str(self.db.users.insert_one({
                'name': name, 'email': f'{name.lower()}@co.com', 'role': role,
                'password_hash': generate_password_hash('password123')}).inserted_id)

    # ---- helpers ----
    def login(self, name):
        res = self.client.post('/api/auth/login', json={'email': f'{name.lower()}@co.com', 'password': 'password123'})
        self.assertEqual(res.status_code, 200, res.get_json())

    def new_decision(self):
        self.login('Pia')
        res = self.client.post('/api/decisions', json=DECISION)
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()['_id']

    def implemented_decision(self):
        """Approve (directly in the database) and then mark implemented through the real route."""
        did = self.new_decision()
        self.db.decisions.update_one({'_id': ObjectId(did)}, {'$set': {'status': 'approved'}})
        self.login('Pia')
        res = self.client.post(f'/api/decisions/{did}/implement', json={'note': 'Office opened'})
        self.assertEqual(res.status_code, 200, res.get_json())
        return did

    def record(self, did, body=GOOD, method='post'):
        return getattr(self.client, method)(f'/api/decisions/{did}/outcome', json=body)

    def logs(self, did, type_):
        return list(self.db.activity_logs.find({'decision_id': ObjectId(did), 'type': type_}))

    # ---- access and state ----
    def test_outcome_requires_login(self):
        did = self.new_decision()
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get(f'/api/decisions/{did}/outcome').status_code, 401)
        self.assertEqual(self.record(did).status_code, 401)

    def test_not_implemented_yet_cannot_be_recorded(self):
        did = self.new_decision()
        self.login('Pia')
        res = self.client.get(f'/api/decisions/{did}/outcome')
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertIsNone(body['outcome'])
        self.assertIsNone(body['implemented'])
        self.assertFalse(body['can_record'])
        res = self.record(did)
        self.assertEqual(res.status_code, 409)
        self.assertIn('implemented', res.get_json()['error'])

    def test_implemented_decision_shows_original_purpose_and_owner_can_record(self):
        did = self.implemented_decision()
        body = self.client.get(f'/api/decisions/{did}/outcome').get_json()
        self.assertTrue(body['can_record'])
        self.assertEqual(body['original_purpose'], DECISION['purpose'])
        self.assertEqual(body['implemented']['by'], 'Pia')
        self.assertIsNone(body['outcome'])

    def test_other_proposer_approver_and_auditor_cannot_record(self):
        did = self.implemented_decision()
        for name in ('Paul', 'Ali', 'Auda'):
            self.login(name)
            body = self.client.get(f'/api/decisions/{did}/outcome').get_json()
            self.assertFalse(body['can_record'], name)
        self.login('Paul')
        self.assertEqual(self.record(did).status_code, 403)
        self.login('Ali')
        self.assertEqual(self.record(did).status_code, 403)
        self.login('Auda')  # auditors are read-only everywhere
        self.assertEqual(self.record(did).status_code, 403)
        self.assertEqual(self.db.outcomes.count_documents({}), 0)

    def test_admin_can_record(self):
        did = self.implemented_decision()
        self.login('Adam')
        self.assertEqual(self.record(did).status_code, 201)

    def test_bad_and_missing_decision_ids(self):
        self.login('Pia')
        self.assertEqual(self.client.get('/api/decisions/not-an-id/outcome').status_code, 400)
        self.assertEqual(self.client.get(f'/api/decisions/{ObjectId()}/outcome').status_code, 404)
        self.assertEqual(self.client.post(f'/api/decisions/{ObjectId()}/outcome', json=GOOD).status_code, 404)

    # ---- recording ----
    def test_record_outcome_saves_and_compares(self):
        did = self.implemented_decision()
        res = self.record(did)
        self.assertEqual(res.status_code, 201, res.get_json())
        body = self.client.get(f'/api/decisions/{did}/outcome').get_json()
        outcome = body['outcome']
        self.assertEqual(outcome['expected'], GOOD['expected'])
        self.assertEqual(outcome['actual'], GOOD['actual'])
        self.assertEqual(outcome['result'], 'partly_met')
        self.assertEqual(outcome['result_label'], 'Partly met')
        self.assertEqual(outcome['notes'], GOOD['notes'])
        self.assertEqual(outcome['recorded_by'], 'Pia')
        self.assertTrue(outcome['measured_on'].startswith(date.today().isoformat()))
        self.assertTrue(body['can_record'])  # owner may still correct it

    def test_measured_on_defaults_to_today_and_notes_are_optional(self):
        did = self.implemented_decision()
        body = {'expected': 'Lower rent than the city average', 'actual': 'Rent came in 10% above average',
                'result': 'not_met'}
        self.assertEqual(self.record(did, body).status_code, 201)
        outcome = self.client.get(f'/api/decisions/{did}/outcome').get_json()['outcome']
        self.assertTrue(outcome['measured_on'].startswith(date.today().isoformat()))
        self.assertEqual(outcome['notes'], '')

    def test_only_one_outcome_per_decision(self):
        did = self.implemented_decision()
        self.assertEqual(self.record(did).status_code, 201)
        res = self.record(did)
        self.assertEqual(res.status_code, 409)
        self.assertIn('Edit', res.get_json()['error'])
        self.assertEqual(self.db.outcomes.count_documents({}), 1)

    def test_recording_is_written_to_the_activity_log(self):
        did = self.implemented_decision()
        self.record(did)
        logs = self.logs(did, 'outcome_recorded')
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]['metadata']['result'], 'partly_met')
        self.assertIn('Partly met', logs[0]['description'])

    def test_validation_errors(self):
        did = self.implemented_decision()
        cases = [
            ({**GOOD, 'expected': 'short'}, 'expected'),
            ({**GOOD, 'actual': ''}, 'actual'),
            ({**GOOD, 'actual': 'x' * 1001}, 'actual'),
            ({**GOOD, 'result': 'great'}, 'result'),
            ({**GOOD, 'result': ''}, 'result'),
            ({**GOOD, 'notes': 'n' * 1001}, 'notes'),
            ({**GOOD, 'measured_on': (date.today() + timedelta(days=1)).isoformat()}, 'measured_on'),
            ({**GOOD, 'measured_on': '27/12/2026'}, 'measured_on'),
        ]
        for body, field in cases:
            res = self.record(did, body)
            self.assertEqual(res.status_code, 400, body)
            self.assertIn(field, res.get_json()['errors'], body)
        self.assertEqual(self.db.outcomes.count_documents({}), 0)

    # ---- correcting ----
    def test_put_without_outcome_is_404(self):
        did = self.implemented_decision()
        self.assertEqual(self.record(did, method='put').status_code, 404)

    def test_correction_is_kept_in_the_activity_log(self):
        did = self.implemented_decision()
        self.record(did)
        res = self.record(did, {**GOOD, 'result': 'met', 'actual': 'Signed two new clients'}, method='put')
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json()['result'], 'met')
        outcome = self.client.get(f'/api/decisions/{did}/outcome').get_json()['outcome']
        self.assertEqual(outcome['result'], 'met')
        self.assertEqual(outcome['updated_by'], 'Pia')
        logs = self.logs(did, 'outcome_updated')
        self.assertEqual(len(logs), 1)
        changes = logs[0]['metadata']['changes']
        self.assertEqual(changes['result'], {'from': 'partly_met', 'to': 'met'})
        self.assertEqual(changes['actual']['to'], 'Signed two new clients')
        self.assertNotIn('expected', changes)

    def test_unchanged_correction_is_not_logged(self):
        did = self.implemented_decision()
        self.record(did)
        self.assertEqual(self.record(did, GOOD, method='put').status_code, 200)
        self.assertEqual(self.logs(did, 'outcome_updated'), [])

    def test_only_owner_or_admin_can_correct(self):
        did = self.implemented_decision()
        self.record(did)
        self.login('Paul')
        self.assertEqual(self.record(did, {**GOOD, 'result': 'met'}, method='put').status_code, 403)
        self.login('Adam')
        self.assertEqual(self.record(did, {**GOOD, 'result': 'met'}, method='put').status_code, 200)

    def test_invalid_correction_is_rejected(self):
        did = self.implemented_decision()
        self.record(did)
        self.assertEqual(self.record(did, {**GOOD, 'result': 'bad'}, method='put').status_code, 400)
        outcome = self.client.get(f'/api/decisions/{did}/outcome').get_json()['outcome']
        self.assertEqual(outcome['result'], 'partly_met')

    # ---- integration with the other features ----
    def test_outcome_appears_in_decision_timeline(self):
        did = self.implemented_decision()
        self.record(did)
        self.record(did, {**GOOD, 'result': 'met'}, method='put')
        events = self.client.get(f'/api/decisions/{did}/timeline').get_json()['events']
        types = [e['type'] for e in events]
        self.assertIn('outcome_recorded', types)
        self.assertIn('outcome_updated', types)
        self.assertLess(types.index('outcome_recorded'), types.index('outcome_updated'))

    def test_outcome_page_is_served(self):
        self.login('Pia')
        res = self.client.get('/outcome')
        self.assertEqual(res.status_code, 200)
        res.close()

    def test_home_page_links_to_outcome_tracking(self):
        self.login('Pia')
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'href="/outcome"', res.data)
        res.close()


if __name__ == '__main__':
    unittest.main()
