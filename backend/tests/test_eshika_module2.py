"""
Tests for Eshika's Module 2: Role-Based Access + Approval Chain.
Uses an in-memory fake MongoDB, so no database or internet is needed.

Run from backend/:
    pip install mongomock
    python -m unittest tests/test_eshika_module2.py
"""
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

import mongomock
from bson import ObjectId
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

DECISION = {'title': 'Open a Dhaka office', 'description': 'Rent a small office in Gulshan',
            'purpose': 'Be closer to our biggest clients', 'proposed_by': 'Eshika',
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


class EshikaModule2Test(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        for target in ('app.auth', 'app.routes.graph_routes', 'app.routes.decision_routes',
                       'app.routes.auth_routes', 'app.routes.approval_routes'):
            p = mock.patch(f'{target}.get_db', return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.ids = {}
        for name, role in [('Pia', 'proposer'), ('Ali', 'approver'), ('Bina', 'approver'),
                           ('Auda', 'auditor'), ('Adam', 'admin')]:
            self.ids[name] = str(self.db.users.insert_one({
                'name': name, 'email': f'{name.lower()}@co.com', 'role': role,
                'password_hash': generate_password_hash('password123')}).inserted_id)

    def login(self, name):
        res = self.client.post('/api/auth/login', json={'email': f'{name.lower()}@co.com', 'password': 'password123'})
        self.assertEqual(res.status_code, 200, res.get_json())

    def new_decision(self, approvers=('Ali', 'Bina')):
        self.login('Pia')
        decision_id = self.client.post('/api/decisions', json=DECISION).get_json()['_id']
        res = self.client.put(f'/api/decisions/{decision_id}/approvers',
                              json={'approver_ids': [self.ids[a] for a in approvers]})
        self.assertEqual(res.status_code, 200, res.get_json())
        make_ready(self.db, decision_id)
        return decision_id

    def review(self, name, decision_id, action, comment=''):
        self.login(name)
        return self.client.post(f'/api/decisions/{decision_id}/review', json={'action': action, 'comment': comment})

    # ---- Role-based access ----

    def test_register_always_proposer_and_no_password_leak(self):
        res = self.client.post('/api/auth/register', json={
            'name': 'Nina', 'email': 'NINA@co.com', 'password': 'longpassword', 'role': 'admin'})
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.get_json()['role'], 'proposer')      # role from the form is ignored
        self.assertNotIn('password_hash', res.get_json())
        self.assertEqual(self.client.post('/api/auth/register', json={
            'name': 'Nina', 'email': 'nina@co.com', 'password': 'longpassword'}).status_code, 409)
        self.assertEqual(self.client.post('/api/auth/register', json={
            'name': 'N', 'email': 'bad', 'password': 'x'}).status_code, 400)

    def test_login_logout_and_wrong_password(self):
        self.assertEqual(self.client.post('/api/auth/login', json={
            'email': 'pia@co.com', 'password': 'wrong'}).status_code, 401)
        self.login('Pia')
        self.assertEqual(self.client.get('/api/auth/me').get_json()['role'], 'proposer')
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get('/api/auth/me').status_code, 401)

    def test_logged_out_is_blocked_everywhere(self):
        self.assertEqual(self.client.get('/api/decisions').status_code, 401)
        self.assertEqual(self.client.post('/api/decisions', json=DECISION).status_code, 401)
        res = self.client.get('/approvals')
        self.assertEqual(res.status_code, 302)                    # typing the page URL sends you to login
        self.assertIn('/login', res.headers['Location'])

    def test_only_proposer_or_admin_creates_decisions(self):
        for name, code in [('Ali', 403), ('Auda', 403), ('Pia', 201), ('Adam', 201)]:
            self.login(name)
            self.assertEqual(self.client.post('/api/decisions', json=DECISION).status_code, code, name)

    def test_auditor_reads_but_cannot_change(self):
        decision_id = self.new_decision()
        self.login('Auda')
        self.assertEqual(self.client.get('/api/approvals/all').status_code, 200)
        self.assertEqual(self.client.get(f'/api/decisions/{decision_id}/approval-chain').status_code, 200)
        self.assertEqual(self.client.put(f'/api/decisions/{decision_id}', json={'title': 'Hacked'}).status_code, 403)
        self.assertEqual(self.client.post('/api/assumptions', json={}).status_code, 403)

    def test_admin_changes_roles_others_cannot(self):
        self.login('Pia')
        self.assertEqual(self.client.patch(f"/api/users/{self.ids['Pia']}/role", json={'role': 'admin'}).status_code, 403)
        self.assertEqual(self.client.get('/api/users').status_code, 403)
        self.assertEqual(self.client.get('/admin').status_code, 302)
        self.login('Adam')
        self.assertEqual(self.client.patch(f"/api/users/{self.ids['Pia']}/role", json={'role': 'approver'}).get_json()['role'], 'approver')
        self.assertEqual(self.client.patch(f"/api/users/{self.ids['Pia']}/role", json={'role': 'boss'}).status_code, 400)
        self.assertEqual(self.client.patch(f"/api/users/{self.ids['Adam']}/role", json={'role': 'proposer'}).status_code, 400)
        self.assertNotIn('password_hash', self.client.get('/api/users').get_json()['users'][0])

    # ---- Approval chain ----

    def test_full_chain_in_order(self):
        decision_id = self.new_decision()
        self.assertEqual(self.client.post(f'/api/decisions/{decision_id}/submit').get_json()['status'], 'pending')

        self.login('Bina')  # second approver can't jump the queue
        self.assertEqual(self.client.get('/api/approvals/inbox').get_json()['decisions'], [])
        self.assertEqual(self.review('Bina', decision_id, 'approve').status_code, 403)

        self.login('Ali')
        self.assertEqual(len(self.client.get('/api/approvals/inbox').get_json()['decisions']), 1)
        res = self.review('Ali', decision_id, 'approve')
        self.assertEqual(res.get_json()['status'], 'pending')    # not approved until everyone approves
        self.assertEqual(res.get_json()['waiting_for'], 'Bina')
        self.assertEqual(self.review('Ali', decision_id, 'approve').status_code, 403)  # no double vote

        res = self.review('Bina', decision_id, 'approve')
        self.assertEqual(res.get_json()['status'], 'approved')
        self.assertEqual(self.review('Bina', decision_id, 'approve').status_code, 409)

    def test_reject_needs_comment_and_is_final(self):
        decision_id = self.new_decision()
        self.client.post(f'/api/decisions/{decision_id}/submit')
        self.assertEqual(self.review('Ali', decision_id, 'reject').status_code, 400)
        res = self.review('Ali', decision_id, 'reject', 'Too expensive')
        self.assertEqual(res.get_json()['status'], 'rejected')
        self.assertEqual(res.get_json()['approval_steps'][0]['comment'], 'Too expensive')
        self.login('Pia')
        self.assertEqual(self.client.post(f'/api/decisions/{decision_id}/submit').status_code, 409)

    def test_request_changes_then_edit_and_resubmit(self):
        decision_id = self.new_decision()
        self.client.post(f'/api/decisions/{decision_id}/submit')
        self.login('Pia')  # can't edit while pending
        self.assertEqual(self.client.put(f'/api/decisions/{decision_id}', json={'title': 'New title'}).status_code, 409)
        res = self.review('Ali', decision_id, 'request_changes', 'Add the rent cost')
        self.assertEqual(res.get_json()['status'], 'changes_requested')

        self.login('Pia')
        res = self.client.put(f'/api/decisions/{decision_id}', json={'description': 'Rent costs 2 lakh a month'})
        self.assertEqual(res.status_code, 200)
        res = self.client.post(f'/api/decisions/{decision_id}/submit')
        self.assertEqual(res.get_json()['status'], 'pending')
        self.assertEqual(res.get_json()['waiting_for'], 'Ali')   # chain starts again from step 1
        self.assertIsNone(res.get_json()['approval_steps'][0]['comment'])

    def test_owner_and_approver_rules(self):
        decision_id = self.new_decision()
        self.login('Adam')  # admin, but not the owner
        self.assertEqual(self.client.post(f'/api/decisions/{decision_id}/submit').status_code, 403)
        self.login('Pia')
        self.assertEqual(self.client.post(f'/api/decisions/{decision_id}/review', json={'action': 'approve'}).status_code, 403)
        bad = self.client.put(f'/api/decisions/{decision_id}/approvers', json={'approver_ids': [self.ids['Auda']]})
        self.assertEqual(bad.status_code, 400)                   # auditors can't be approvers
        dup = self.client.put(f'/api/decisions/{decision_id}/approvers', json={'approver_ids': [self.ids['Ali']] * 2})
        self.assertEqual(dup.status_code, 400)
        self.assertEqual(self.client.put(f'/api/decisions/{decision_id}/approvers', json={'approver_ids': []}).status_code, 400)

    def test_submit_needs_approvers(self):
        self.login('Pia')
        decision_id = self.client.post('/api/decisions', json=DECISION).get_json()['_id']
        self.assertEqual(self.client.post(f'/api/decisions/{decision_id}/submit').status_code, 400)
        self.assertEqual(len(self.client.get('/api/approvals/mine').get_json()['decisions']), 1)


if __name__ == '__main__':
    unittest.main()
