"""
Tests for Ifreet's routes: decision intake, evidence, auto risk.
Uses an in-memory fake MongoDB, so no database or internet is needed.

Run from backend/:
    pip install mongomock
    python -m unittest tests/test_ifreet_routes.py
"""
import io
import os
import sys
import unittest
from unittest import mock

import mongomock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

VALID_DECISION = {
    'title': 'Switch cloud vendor',
    'description': 'Move hosting to a cheaper cloud vendor',
    'purpose': 'Reduce monthly infrastructure cost while keeping uptime high',
    'proposed_by': 'Ifreet',
    'decision_date': '2026-12-01',
    'importance': 'high',
}


class IfreetRoutesTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        patches = [mock.patch(f'app.routes.{m}.get_db', return_value=self.db)
                   for m in ('graph_routes', 'decision_routes', 'evidence_routes', 'risk_routes')]
        patches.append(mock.patch('app.auth.get_db', return_value=self.db))  # Eshika: login check
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        # Eshika RBAC: every API call needs a logged-in user, so log in as a proposer
        user_id = self.db.users.insert_one({'name': 'Tester', 'email': 't@co.com', 'role': 'proposer'}).inserted_id
        with self.client.session_transaction() as sess:
            sess['user_id'] = str(user_id)

    def create_decision(self):
        res = self.client.post('/api/decisions', json=VALID_DECISION)
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()['_id']

    def test_create_decision_and_validation(self):
        decision_id = self.create_decision()
        saved = self.client.get(f'/api/decisions/{decision_id}').get_json()
        self.assertEqual(saved['status'], 'draft')
        self.assertEqual(saved['importance'], 'high')

        res = self.client.post('/api/decisions', json={'title': 'ab', 'importance': 'huge'})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(set(res.get_json()['errors']),
                         {'title', 'description', 'purpose', 'proposed_by', 'decision_date', 'importance'})

    def test_picker_lists_yours_and_samples_and_skips_untitled(self):
        decision_id = self.create_decision()
        self.db.decisions.insert_one({'title': 'Seeded example', '_seeded': True})
        self.db.decisions.insert_one({'project_name': 'Old lab record without a title'})
        items = self.client.get('/api/intake/decisions').get_json()['decisions']
        self.assertEqual({(d['title'], d['sample']) for d in items},
                         {('Switch cloud vendor', False), ('Seeded example', True)})
        self.assertIn(decision_id, [d['_id'] for d in items])

    def test_evidence_upload_list_graph_delete(self):
        decision_id = self.create_decision()
        text = b'The cloud vendor quote shows lower monthly infrastructure cost and uptime.'
        res = self.client.post(f'/api/decisions/{decision_id}/evidence',
                               data={'file': (io.BytesIO(text), 'quote.txt')},
                               content_type='multipart/form-data')
        self.assertEqual(res.status_code, 201, res.get_json())
        evidence = res.get_json()
        self.assertEqual(evidence['title'], 'quote.txt')
        self.assertEqual(evidence['relevance']['status'], 'relevant')

        bad = self.client.post(f'/api/decisions/{decision_id}/evidence',
                               data={'file': (io.BytesIO(b'x'), 'virus.exe')},
                               content_type='multipart/form-data')
        self.assertEqual(bad.status_code, 400)

        listed = self.client.get(f'/api/decisions/{decision_id}/evidence').get_json()
        self.assertEqual(listed['count'], 1)

        graph = self.client.get(f'/api/decisions/{decision_id}/graph').get_json()
        self.assertEqual([n['type'] for n in graph['nodes']], ['decision', 'evidence'])

        download = self.client.get(f"/api/evidence/{evidence['_id']}/file")
        self.assertEqual(download.status_code, 200)
        download.close()
        self.assertEqual(self.client.delete(f"/api/evidence/{evidence['_id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/evidence/{evidence['_id']}").status_code, 404)

    def test_risk_assessment(self):
        decision_id = self.create_decision()
        fake = mock.Mock()
        fake.json.return_value = {'rates': {'2026-11-01': {'EUR': 0.90},
                                            '2026-11-02': {'EUR': 0.91},
                                            '2026-11-03': {'EUR': 0.90}}}
        with mock.patch('app.routes.risk_routes.requests.get', return_value=fake):
            res = self.client.post(f'/api/decisions/{decision_id}/risk',
                                   json={'base': 'USD', 'quote': 'EUR', 'days': 30})
        self.assertEqual(res.status_code, 201, res.get_json())
        self.assertIn(res.get_json()['risk_level'], {'low', 'medium', 'high'})

        bad = self.client.post(f'/api/decisions/{decision_id}/risk',
                               json={'base': 'USD', 'quote': 'USD', 'days': 500})
        self.assertEqual(set(bad.get_json()['errors']), {'quote', 'days'})

        history = self.client.get(f'/api/decisions/{decision_id}/risk').get_json()
        self.assertEqual(len(history['assessments']), 1)


if __name__ == '__main__':
    unittest.main()
