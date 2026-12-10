"""
Tests for Sifat's Task Management routes.
Uses an in-memory fake MongoDB, so no database or internet is needed.

Run from backend/:
    pip install mongomock
    python -m unittest tests/test_task_routes.py
"""
import os
import sys
import unittest
from datetime import date, timedelta
from unittest import mock

import mongomock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

TOMORROW = (date.today() + timedelta(days=1)).isoformat()
NEXT_WEEK = (date.today() + timedelta(days=7)).isoformat()


class TaskRoutesTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        patches = [mock.patch(f'app.routes.{m}.get_db', return_value=self.db)
                   for m in ('graph_routes', 'task_routes')]
        patches.append(mock.patch('app.auth.get_db', return_value=self.db))  # Eshika: login check
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        # Eshika RBAC: every API call needs a logged-in user, so log in as a proposer
        user_id = self.db.users.insert_one({'name': 'Tester', 'email': 't@co.com', 'role': 'proposer'}).inserted_id
        with self.client.session_transaction() as sess:
            sess['user_id'] = str(user_id)
        self.decision_id = str(self.db.decisions.insert_one({'title': 'Switch cloud vendor'}).inserted_id)

    def create_task(self, **overrides):
        body = {'decision_id': self.decision_id, 'title': 'Compare vendor prices',
                'details': 'Get quotes from three vendors', 'assigned_to': 'Sifat',
                'deadline': NEXT_WEEK}
        body.update(overrides)
        return self.client.post('/api/tasks', json=body)

    def test_create_task(self):
        res = self.create_task()
        self.assertEqual(res.status_code, 201, res.get_json())
        task = res.get_json()
        self.assertEqual(task['status'], 'pending')
        self.assertEqual(task['decision_title'], 'Switch cloud vendor')
        self.assertEqual(len(task['status_history']), 1)
        self.assertFalse(task['overdue'])

    def test_create_validation(self):
        self.assertEqual(self.create_task(title='  ').status_code, 400)
        self.assertEqual(self.create_task(assigned_to='').status_code, 400)
        self.assertEqual(self.create_task(deadline='12/31/2026').status_code, 400)
        self.assertEqual(self.create_task(deadline='2020-01-01').status_code, 400)
        self.assertEqual(self.create_task(decision_id='not-an-id').status_code, 400)
        self.assertEqual(self.create_task(decision_id='000000000000000000000000').status_code, 404)

    def test_list_sorted_with_summary_and_filter(self):
        self.create_task(title='Later', deadline=NEXT_WEEK)
        self.create_task(title='Sooner', deadline=TOMORROW)
        body = self.client.get(f'/api/decisions/{self.decision_id}/tasks').get_json()
        self.assertEqual(body['count'], 2)
        self.assertEqual([t['title'] for t in body['tasks']], ['Sooner', 'Later'])
        self.assertEqual(body['summary'], {'pending': 2, 'in_progress': 0, 'completed': 0})

        res = self.client.get(f'/api/decisions/{self.decision_id}/tasks?status=completed')
        self.assertEqual(res.get_json()['count'], 0)
        res = self.client.get(f'/api/decisions/{self.decision_id}/tasks?status=done')
        self.assertEqual(res.status_code, 400)

    def test_status_change_is_recorded(self):
        task_id = self.create_task().get_json()['_id']
        res = self.client.patch(f'/api/tasks/{task_id}/status', json={'status': 'in_progress'})
        self.assertEqual(res.status_code, 200)
        res = self.client.patch(f'/api/tasks/{task_id}/status', json={'status': 'completed'})
        history = res.get_json()['status_history']
        self.assertEqual([(h['from'], h['to']) for h in history],
                         [(None, 'pending'), ('pending', 'in_progress'), ('in_progress', 'completed')])

        self.assertEqual(self.client.patch(f'/api/tasks/{task_id}/status',
                                           json={'status': 'completed'}).status_code, 409)
        self.assertEqual(self.client.patch(f'/api/tasks/{task_id}/status',
                                           json={'status': 'done'}).status_code, 400)

    def test_overdue_flag(self):
        task_id = self.create_task().get_json()['_id']
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        res = self.client.put(f'/api/tasks/{task_id}', json={'deadline': yesterday})
        self.assertTrue(res.get_json()['overdue'])
        res = self.client.patch(f'/api/tasks/{task_id}/status', json={'status': 'completed'})
        self.assertFalse(res.get_json()['overdue'])  # completed tasks are never overdue

    def test_edit_and_delete(self):
        task_id = self.create_task().get_json()['_id']
        res = self.client.put(f'/api/tasks/{task_id}', json={'assigned_to': 'Pritam'})
        self.assertEqual(res.get_json()['assigned_to'], 'Pritam')
        self.assertEqual(self.client.put(f'/api/tasks/{task_id}', json={}).status_code, 400)
        self.assertEqual(self.client.put(f'/api/tasks/{task_id}', json={'title': ''}).status_code, 400)

        self.assertEqual(self.client.delete(f'/api/tasks/{task_id}').status_code, 200)
        self.assertEqual(self.client.delete(f'/api/tasks/{task_id}').status_code, 404)
        self.assertEqual(self.client.patch(f'/api/tasks/{task_id}/status',
                                           json={'status': 'completed'}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
