"""
Tests for Pritam's Full Text Search routes (in-memory fake MongoDB).

Run from backend/:
    pip install mongomock
    python -m unittest tests/test_search_routes.py
"""
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

import mongomock
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402


class SearchRoutesTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        for target in ('app.auth', 'app.routes.auth_routes', 'app.routes.graph_routes', 'app.routes.search_routes'):
            p = mock.patch(f'{target}.get_db', return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        for role in ('proposer', 'auditor'):
            self.db.users.insert_one({'name': role, 'email': f'{role}@co.com', 'role': role,
                                      'password_hash': generate_password_hash('password123')})
        self.login('proposer')
        when = datetime(2026, 10, 15, tzinfo=timezone.utc)
        self.cloud = self.db.decisions.insert_one({
            'title': 'Adopt Cloud-Based Inventory System',
            'description': 'Replace the on-premise system with a SaaS solution.',
            'purpose': 'Cut the maintenance contract cost.', 'proposed_by': 'Ops',
            'status': 'approved', 'decision_date': when}).inserted_id
        self.db.decisions.insert_one({
            'title': 'Migrate Customer Database', 'description': 'Move to PostgreSQL.',
            'purpose': 'MySQL end of life.', 'proposed_by': 'CTO', 'status': 'draft'})
        self.db.meetings.insert_one({
            'decision_id': self.cloud, 'title': 'Inventory Review', 'meeting_date': when,
            'attendees': ['Ops'], 'transcript': 'We worry about vendor lock-in and bandwidth.'})
        self.db.meetings.insert_one({
            'decision_id': None, 'title': 'All hands', 'transcript': 'Welcome, lock-in is unrelated here.'})

    def login(self, role):
        res = self.client.post('/api/auth/login', json={'email': f'{role}@co.com', 'password': 'password123'})
        self.assertEqual(res.status_code, 200)

    def search(self, q):
        return self.client.get('/api/search', query_string={'q': q})

    def test_full_title(self):
        data = self.search('Adopt Cloud-Based Inventory System').get_json()
        self.assertEqual(data['results'][0]['decision_id'], str(self.cloud))

    def test_partial_and_case_insensitive(self):
        for q in ('inventor', 'INVENTOR', 'InVeNtOr'):
            data = self.search(q).get_json()
            self.assertEqual([r['decision_id'] for r in data['results']], [str(self.cloud)], q)

    def test_phrase_from_description(self):
        data = self.search('on-premise system').get_json()
        self.assertEqual(len(data['results']), 1)
        self.assertIn('Description', [m['field'] for m in data['results'][0]['matches']])

    def test_transcript_match_attaches_to_decision(self):
        data = self.search('vendor lock-in').get_json()
        self.assertEqual(len(data['results']), 1)
        self.assertEqual(data['results'][0]['decision_id'], str(self.cloud))
        self.assertEqual(len(data['results'][0]['meetings']), 1)
        self.assertEqual(len(data['unlinked_meetings']), 0)  # needs the phrase; All hands has 'lock-in' only

    def test_unlinked_meeting_returned_separately(self):
        data = self.search('welcome').get_json()
        self.assertEqual(data['results'], [])
        self.assertEqual(len(data['unlinked_meetings']), 1)

    def test_no_duplicates_across_fields_and_transcript(self):
        data = self.search('system').get_json()
        ids = [r['decision_id'] for r in data['results']]
        self.assertEqual(len(ids), len(set(ids)))

    def test_no_match(self):
        data = self.search('zzzqqq').get_json()
        self.assertEqual(data['count'], 0)

    def test_empty_and_short_queries(self):
        for q in ('', '   ', 'a'):
            self.assertEqual(self.search(q).status_code, 400, q)

    def test_too_long(self):
        self.assertEqual(self.search('x' * 101).status_code, 400)

    def test_regex_characters_are_literal(self):
        res = self.search('.*')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['count'], 0)
        self.assertEqual(self.search('(((').status_code, 200)

    def test_search_failure_is_handled(self):
        with mock.patch('app.routes.search_routes.search_decisions', side_effect=RuntimeError):
            self.assertEqual(self.search('cloud').status_code, 500)

    def test_graph_endpoint_still_works(self):
        res = self.client.get(f'/api/decisions/{self.cloud}/graph')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['nodes'][0]['type'], 'decision')

    def test_login_required(self):
        anon = create_app().test_client()
        self.assertEqual(anon.get('/api/search?q=cloud').status_code, 401)
        self.assertEqual(anon.get('/search').status_code, 302)

    def test_auditor_can_search(self):
        self.client.post('/api/auth/logout')
        self.login('auditor')
        self.assertEqual(self.search('cloud').status_code, 200)

    def test_pages_served(self):
        for path in ('/search', '/graph', '/'):
            self.assertEqual(self.client.get(path).status_code, 200, path)


if __name__ == '__main__':
    unittest.main()
