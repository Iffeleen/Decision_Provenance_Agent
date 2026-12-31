"""
Tests for Pritam's "Why Did We Do This?" AI explanation (Google Gemini).
The Gemini client is faked, so no key or internet is needed.

Run from backend/:
    python -m unittest tests/test_why_ai.py
"""
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

import mongomock
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

MODULES = ('app.auth', 'app.routes.auth_routes', 'app.routes.provenance_routes')
REPLY = {'summary': 'The team wanted to be closer to clients.', 'key_reasons': ['Client proximity'],
         'watch_outs': ['Rent may rise']}


class WhyAiTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        for target in MODULES:
            p = mock.patch(f'{target}.get_db', return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'test-key'})
        env.start()
        self.addCleanup(env.stop)
        gemini = mock.patch('app.why_ai.genai.Client')
        self.gemini = gemini.start()
        self.addCleanup(gemini.stop)
        self.generate = self.gemini.return_value.models.generate_content
        self.generate.return_value.text = json.dumps(REPLY)

        self.client = create_app().test_client()
        for name, role in [('Pia', 'proposer'), ('Auda', 'auditor')]:
            self.db.users.insert_one({'name': name, 'email': f'{name.lower()}@co.com', 'role': role,
                                      'password_hash': generate_password_hash('password123')})
        now = datetime.now(timezone.utc)
        self.did = self.db.decisions.insert_one({
            'title': 'Open a Dhaka office', 'description': 'Rent a small office in Gulshan',
            'purpose': 'Be closer to our biggest clients', 'proposed_by': 'Secretname Proposer',
            'importance': 'high', 'status': 'approved', 'created_at': now,
            'approval_steps': [{'order': 1, 'approver_name': 'Secretname Approver', 'status': 'approved',
                                'comment': 'Budget is fine', 'acted_at': now}]}).inserted_id
        self.db.evidence.insert_one({'decision_id': self.did, 'title': 'Office quote',
                                     'description': 'Quote from the landlord', 'created_at': now})
        self.db.assumptions.insert_one({'decision_id': self.did, 'title': 'Clients stay in Dhaka',
                                        'status': 'active', 'created_at': now})
        self.db.meetings.insert_one({'decision_id': self.did, 'title': 'Planning call',
                                     'attendees': ['Secretname Attendee'], 'meeting_date': now,
                                     'transcript': 'x' * 5000, 'created_at': now})
        self.url = f'/api/decisions/{self.did}/why/explain'

    def login(self, name='Pia'):
        res = self.client.post('/api/auth/login', json={'email': f'{name.lower()}@co.com', 'password': 'password123'})
        self.assertEqual(res.status_code, 200)

    def prompt(self):
        return self.generate.call_args.kwargs['contents']

    def test_requires_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.generate.assert_not_called()

    def test_returns_explanation(self):
        self.login()
        res = self.client.get(self.url)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json(), REPLY)

    def test_auditor_can_read_it(self):
        self.login('Auda')
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_sends_the_record_without_names_and_with_short_transcripts(self):
        self.login()
        self.client.get(self.url)
        prompt = self.prompt()
        for text in ('Be closer to our biggest clients', 'Office quote', 'Clients stay in Dhaka', 'Budget is fine'):
            self.assertIn(text, prompt)
        self.assertNotIn('Secretname', prompt)
        self.assertIn('x' * 2000, prompt)
        self.assertNotIn('x' * 2001, prompt)

    def test_missing_key(self):
        self.login()
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': ''}):
            res = self.client.get(self.url)
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.get_json()['code'], 'not_configured')
        self.gemini.assert_not_called()

    def test_gemini_failure_is_reported_without_details(self):
        self.login()
        self.generate.side_effect = RuntimeError('quota exceeded for key test-key')
        res = self.client.get(self.url)
        self.assertEqual(res.status_code, 502)
        self.assertNotIn('test-key', res.get_data(as_text=True))

    def test_bad_replies(self):
        self.login()
        for text in ('not json', '[]', '{"summary": ""}'):
            self.generate.return_value.text = text
            self.assertEqual(self.client.get(self.url).status_code, 502, text)

    def test_unknown_decision(self):
        self.login()
        self.assertEqual(self.client.get('/api/decisions/nonsense/why/explain').status_code, 400)
        self.assertEqual(self.client.get('/api/decisions/6b3076dab261d31fdded4104/why/explain').status_code, 404)


if __name__ == '__main__':
    unittest.main()
