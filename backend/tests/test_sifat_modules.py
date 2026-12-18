"""
Tests for Sifat's Module 2-4 features:
  Decision Review and Assumption Monitoring, Deadline and Stakeholder Alerts,
  Follow-Up Activity Log (with PDF).
Uses an in-memory fake MongoDB; Email is replaced by a fake.

Run from backend/:
    python -m unittest tests/test_sifat_modules.py
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import mongomock
from bson import ObjectId

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import alerts, create_app  # noqa: E402

TODAY = date.today()


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


def utc(offset):
    d = TODAY + timedelta(days=offset)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    MODULES = ('graph_routes', 'task_routes', 'assumption_routes', 'review_routes', 'alert_routes',
               'followup_routes')

    def setUp(self):
        self.db = mongomock.MongoClient().db
        for target in [f'app.routes.{m}.get_db' for m in self.MODULES] + ['app.auth.get_db']:
            p = mock.patch(target, return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.user_id = self.db.users.insert_one(
            {'name': 'Sifat', 'email': 'sifat@co.com', 'role': 'proposer'}).inserted_id
        self.login(self.user_id)
        self.decision_id = self.db.decisions.insert_one(
            {'title': 'Switch cloud vendor', 'description': 'Move servers to a cheaper vendor',
             'purpose': 'Cut hosting cost', 'status': 'draft', 'created_by': self.user_id}).inserted_id
        self.did = str(self.decision_id)

    def login(self, user_id):
        with self.client.session_transaction() as sess:
            sess['user_id'] = str(user_id)

    def add_assumption(self, title='Vendor keeps prices for 2 years', review=10):
        res = self.client.post('/api/assumptions', json={'decision_id': self.did, 'title': title,
                                                         'review_date': day(review)})
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()['_id']

    def add_risk(self, **over):
        body = {'decision_id': self.did, 'title': 'Data migration delay', 'likelihood': 'high',
                'impact': 'medium', 'review_date': day(5), 'owner': 'Sifat'}
        body.update(over)
        return self.client.post('/api/risks', json=body)


class ReviewMonitoringTest(Base):
    def test_risk_crud_and_validation(self):
        res = self.add_risk()
        self.assertEqual(res.status_code, 201, res.get_json())
        risk = res.get_json()
        self.assertEqual((risk['status'], risk['score'], risk['review_state']), ('open', 6, 'due_soon'))

        self.assertEqual(self.add_risk(title=' ').status_code, 400)
        self.assertEqual(self.add_risk(likelihood='huge').status_code, 400)
        self.assertEqual(self.add_risk(review_date=day(-1)).status_code, 400)
        self.assertEqual(self.add_risk(decision_id=str(ObjectId())).status_code, 404)

        res = self.client.put(f"/api/risks/{risk['_id']}", json={'impact': 'high'})
        self.assertEqual(res.get_json()['score'], 9)
        self.assertEqual(self.client.put(f"/api/risks/{risk['_id']}", json={}).status_code, 400)
        self.assertEqual(self.client.get(f'/api/decisions/{self.did}/risks').get_json()['count'], 1)
        self.assertEqual(self.client.delete(f"/api/risks/{risk['_id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/risks/{risk['_id']}").status_code, 404)

    def test_review_changes_assumption_status_and_keeps_history(self):
        aid = self.add_assumption()
        res = self.client.post('/api/reviews', json={'item_type': 'assumption', 'item_id': aid,
                                                     'verdict': 'weakens', 'note': 'Vendor announced a 5% rise',
                                                     'next_review_date': day(3)})
        self.assertEqual(res.status_code, 201, res.get_json())
        item = res.get_json()['item']
        self.assertEqual((item['status'], item['last_verdict'], item['review_count']), ('active', 'weakens', 1))
        self.assertTrue(item['review_date'].startswith(day(3)))

        res = self.client.post('/api/reviews', json={'item_type': 'assumption', 'item_id': aid,
                                                     'verdict': 'contradicts', 'note': 'Price rise confirmed: 20%',
                                                     'evidence': 'Vendor email, 12 Dec'})
        item = res.get_json()['item']
        self.assertEqual((item['status'], item['review_state'], len(item['reviews'])), ('invalid', 'closed', 2))
        self.assertEqual([r['to_status'] for r in item['reviews']], ['active', 'invalid'])
        self.assertEqual(item['reviews'][1]['reviewer_name'], 'Sifat')

    def test_review_validation(self):
        aid = self.add_assumption()
        rid = self.add_risk().get_json()['_id']
        post = lambda **b: self.client.post('/api/reviews', json=b).status_code
        self.assertEqual(post(item_type='task', item_id=aid, verdict='supports', note='fine here'), 400)
        self.assertEqual(post(item_type='assumption', item_id=aid, verdict='mitigated', note='wrong verdict'), 400)
        self.assertEqual(post(item_type='risk', item_id=rid, verdict='mitigated', note='no'), 400)
        self.assertEqual(post(item_type='risk', item_id=rid, verdict='mitigated', note='Backup plan ready',
                              next_review_date=day(0)), 400)
        self.assertEqual(post(item_type='risk', item_id=str(ObjectId()), verdict='mitigated', note='Backup ready'), 404)
        self.assertEqual(post(item_type='risk', item_id=rid, verdict='mitigated', note='Backup plan ready'), 201)

    def test_monitoring_board(self):
        self.add_assumption('Due later', review=30)
        aid = self.add_assumption('Due soon', review=2)
        self.add_risk(title='Overdue risk')
        self.db.risks.update_one({'title': 'Overdue risk'}, {'$set': {'review_date': utc(-2)}})
        self.client.post('/api/reviews', json={'item_type': 'assumption', 'item_id': aid,
                                               'verdict': 'supports', 'note': 'Confirmed by finance'})
        body = self.client.get(f'/api/decisions/{self.did}/monitoring').get_json()
        self.assertEqual([i['title'] for i in body['items']], ['Overdue risk', 'Due soon', 'Due later'])
        self.assertEqual([i['review_state'] for i in body['items']], ['overdue', 'due_soon', 'scheduled'])
        s = body['summary']
        self.assertEqual((s['overdue'], s['due_soon'], s['monitored'], s['closed']), (1, 1, 3, 0))
        self.assertEqual(s['assumptions']['validated'], 1)


class AlertsTest(Base):
    def setUp(self):
        super().setUp()
        self.pritam = self.db.users.insert_one({'name': 'Pritam', 'email': 'pritam@co.com', 'role': 'proposer'}).inserted_id
        self.client.post('/api/tasks', json={'decision_id': self.did, 'title': 'Compare quotes',
                                             'assigned_to': 'pritam', 'deadline': day(1)})
        self.client.post('/api/tasks', json={'decision_id': self.did, 'title': 'Far task',
                                             'assigned_to': 'Pritam', 'deadline': day(20)})
        self.client.post('/api/tasks', json={'decision_id': self.did, 'title': 'Old task',
                                             'assigned_to': 'Nobody Known', 'deadline': day(1)})
        self.db.tasks.update_one({'title': 'Old task'}, {'$set': {'deadline': utc(-4)}})
        self.add_assumption('Review today', review=0)

    def test_scan_creates_alerts_once_for_the_right_people(self):
        report = alerts.scan(self.db, send_email=False)
        notes = list(self.db.notifications.find())
        who = sorted((n['item_title'], n['recipient_name'], n['level']) for n in notes)
        self.assertEqual(who, [('Compare quotes', 'Pritam', 'due_soon'), ('Compare quotes', 'Sifat', 'due_soon'),
                               ('Old task', 'Sifat', 'overdue'), ('Review today', 'Sifat', 'due_today')])
        self.assertEqual(report['created'], 4)
        self.assertIn('overdue by 4 days', next(n['message'] for n in notes if n['item_title'] == 'Old task'))
        self.assertEqual(alerts.scan(self.db, send_email=False)['created'], 0)  # no duplicates

    def test_reviewing_an_item_clears_its_review_alert(self):
        alerts.scan(self.db, send_email=False)
        aid = self.db.assumptions.find_one()['_id']
        self.client.post('/api/reviews', json={'item_type': 'assumption', 'item_id': str(aid),
                                               'verdict': 'supports', 'note': 'Checked with finance'})
        note = self.db.notifications.find_one({'item_id': aid})
        self.assertTrue(note['read'])
        self.assertTrue(note['message'].startswith('Review of assumption "Review today" is due today'))
        self.assertFalse(self.db.notifications.find_one({'kind': 'task_deadline'})['read'])

    def test_completed_tasks_and_closed_items_do_not_alert(self):
        self.db.tasks.update_many({}, {'$set': {'status': 'completed'}})
        self.db.assumptions.update_many({}, {'$set': {'status': 'invalid'}})
        self.assertEqual(alerts.scan(self.db, send_email=False)['created'], 0)

    def test_email_digest_one_per_person(self):
        with mock.patch.object(alerts, 'send_email') as fake_send:
            report = alerts.scan(self.db, send_email=True)
        self.assertEqual((report['emailed'], report['email_failed']), (2, 0))
        self.assertEqual(sorted(c.args[0] for c in fake_send.call_args_list), ['pritam@co.com', 'sifat@co.com'])
        self.assertTrue(all(n['email']['status'] == 'sent' for n in self.db.notifications.find()))

    def test_email_failure_is_recorded(self):
        with mock.patch.object(alerts, 'send_email', side_effect=OSError('SMTP down')):
            report = alerts.scan(self.db, send_email=True)
        self.assertEqual(report['email_failed'], 2)
        self.assertEqual(self.db.notifications.find_one()['email']['status'], 'failed')

    def test_notification_api(self):
        body = self.client.get('/api/notifications').get_json()  # first visit runs the check
        self.assertEqual((body['unread'], len(body['notifications'])), (3, 3))
        nid = body['notifications'][0]['_id']
        self.assertEqual(self.client.patch(f'/api/notifications/{nid}/read').status_code, 200)
        self.assertEqual(self.client.get('/api/notifications?unread=1').get_json()['unread'], 2)

        self.login(self.pritam)  # someone else's notification cannot be touched
        self.assertEqual(self.client.patch(f'/api/notifications/{nid}/read').status_code, 404)
        self.assertEqual(self.client.post('/api/notifications/read-all').get_json()['updated'], 1)
        self.assertEqual(self.client.post('/api/alerts/run').status_code, 200)
        self.assertIn('days_ahead', self.client.get('/api/alerts/status').get_json())

    def test_needs_login(self):
        with self.client.session_transaction() as sess:
            sess.clear()
        self.assertEqual(self.client.get('/api/notifications').status_code, 401)


class FollowupLogTest(Base):
    def test_log_records_task_and_review_changes(self):
        task = self.client.post('/api/tasks', json={'decision_id': self.did, 'title': 'Compare quotes',
                                                    'assigned_to': 'Sifat', 'deadline': day(5)}).get_json()
        self.client.patch(f"/api/tasks/{task['_id']}/status", json={'status': 'in_progress'})
        self.client.put(f"/api/tasks/{task['_id']}", json={'assigned_to': 'Pritam'})
        aid = self.add_assumption()
        self.client.post('/api/reviews', json={'item_type': 'assumption', 'item_id': aid,
                                               'verdict': 'supports', 'note': 'Price list checked'})
        self.client.delete(f"/api/tasks/{task['_id']}")

        body = self.client.get(f'/api/decisions/{self.did}/followup-log').get_json()
        actions = [e['action'] for e in body['entries']]
        self.assertEqual(len(actions), 6)
        for expected in ('Task created', 'Status changed', 'Task edited', 'Task deleted',
                         'Assumption added', 'Review recorded (supports)'):
            self.assertIn(expected, actions)
        edited = next(e for e in body['entries'] if e['action'] == 'Task edited')
        self.assertEqual(edited['changes'], [{'field': 'assigned to', 'from': 'Sifat', 'to': 'Pritam'}])
        self.assertEqual(edited['by'], 'Sifat')

        tasks_only = self.client.get(f'/api/decisions/{self.did}/followup-log?scope=tasks').get_json()
        self.assertEqual(tasks_only['count'], 4)
        self.assertEqual(self.client.get(f'/api/decisions/{self.did}/followup-log?scope=x').status_code, 400)

    def test_old_task_history_is_included_once(self):
        self.db.tasks.insert_one({'decision_id': self.decision_id, 'title': 'Legacy task', 'status': 'completed',
                                  'status_history': [{'from': None, 'to': 'pending', 'changed_at': utc(-9)},
                                                     {'from': 'pending', 'to': 'completed', 'changed_at': utc(-8)}]})
        body = self.client.get(f'/api/decisions/{self.did}/followup-log').get_json()
        self.assertEqual([e['action'] for e in body['entries']], ['Status changed', 'Task created'])
        self.assertEqual(body['entries'][0]['source'], 'task_record')

    def test_pdf_download(self):
        self.client.post('/api/tasks', json={'decision_id': self.did, 'title': 'Compare quotes',
                                             'assigned_to': 'Sifat', 'deadline': day(5)})
        res = self.client.get(f'/api/decisions/{self.did}/followup-log.pdf')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, 'application/pdf')
        self.assertTrue(res.data.startswith(b'%PDF'))
        self.assertIn('attachment', res.headers['Content-Disposition'])


if __name__ == '__main__':
    unittest.main()
