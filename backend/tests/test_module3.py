"""
Tests for Pritam's Module 3: activity log, "Why Did We Do This?" and the Decision History Timeline.
Uses an in-memory fake MongoDB (mongomock), so no database or internet is needed.

Run from backend/:
    python -m unittest tests/test_module3.py
"""
import io
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import mongomock
from bson import ObjectId
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

MODULES = ('app.auth', 'app.routes.auth_routes', 'app.routes.graph_routes', 'app.routes.decision_routes',
           'app.routes.approval_routes', 'app.routes.evidence_routes', 'app.routes.assumption_routes',
           'app.routes.task_routes', 'app.routes.risk_routes', 'app.routes.provenance_routes',
           'app.routes.search_routes')
DECISION = {'title': 'Open a Dhaka office', 'description': 'Rent a small office in Gulshan',
            'purpose': 'Be closer to our biggest clients', 'proposed_by': 'Pia',
            'decision_date': '2026-12-20', 'importance': 'high'}
NEXT_WEEK = (date.today() + timedelta(days=7)).isoformat()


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


class Module3Test(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        for target in MODULES:
            p = mock.patch(f'{target}.get_db', return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.ids = {}
        for name, role in [('Pia', 'proposer'), ('Paul', 'proposer'), ('Ali', 'approver'), ('Bina', 'approver'),
                           ('Auda', 'auditor'), ('Adam', 'admin')]:
            self.ids[name] = str(self.db.users.insert_one({
                'name': name, 'email': f'{name.lower()}@co.com', 'role': role,
                'password_hash': generate_password_hash('password123')}).inserted_id)

    # ---- helpers ----
    def login(self, name):
        res = self.client.post('/api/auth/login', json={'email': f'{name.lower()}@co.com', 'password': 'password123'})
        self.assertEqual(res.status_code, 200)

    def new_decision(self):
        self.login('Pia')
        res = self.client.post('/api/decisions', json=DECISION)
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()['_id']

    def submit(self, did, approvers=('Ali', 'Bina')):
        self.login('Pia')
        self.client.put(f'/api/decisions/{did}/approvers', json={'approver_ids': [self.ids[a] for a in approvers]})
        make_ready(self.db, did)
        res = self.client.post(f'/api/decisions/{did}/submit')
        self.assertEqual(res.status_code, 200, res.get_json())

    def review(self, name, did, action, comment=''):
        self.login(name)
        return self.client.post(f'/api/decisions/{did}/review', json={'action': action, 'comment': comment})

    def approved_decision(self):
        did = self.new_decision()
        self.submit(did)
        self.assertEqual(self.review('Ali', did, 'approve').status_code, 200)
        self.assertEqual(self.review('Bina', did, 'approve').status_code, 200)
        return did

    def types(self, did):
        return [l['type'] for l in self.db.activity_logs.find({'decision_id': __import__('bson').ObjectId(did)}).sort('created_at', 1)]

    def get(self, did, what):
        return self.client.get(f'/api/decisions/{did}/{what}')

    # ---- activity logging ----
    def test_creation_and_edit_are_logged_with_actor(self):
        did = self.new_decision()
        self.assertEqual(self.types(did), ['decision_created'])
        log = self.db.activity_logs.find_one({})
        self.assertEqual(log['actor_name'], 'Pia')
        self.assertEqual(log['metadata']['original']['purpose'], DECISION['purpose'])
        self.assertEqual(self.client.put(f'/api/decisions/{did}', json={'purpose': 'Reach clients in Dhaka quickly'}).status_code, 200)
        log = self.db.activity_logs.find_one({'type': 'decision_updated'})
        self.assertEqual(log['metadata']['changes']['purpose']['from'], DECISION['purpose'])
        self.assertEqual(log['metadata']['changes']['purpose']['to'], 'Reach clients in Dhaka quickly')

    def test_unchanged_edit_is_not_logged(self):
        did = self.new_decision()
        self.client.put(f'/api/decisions/{did}', json={'title': DECISION['title']})
        self.assertNotIn('decision_updated', self.types(did))

    def test_approval_rejection_and_changes_are_logged(self):
        did = self.new_decision()
        self.submit(did)
        self.assertEqual(self.review('Ali', did, 'approve').status_code, 200)
        self.assertEqual(self.review('Bina', did, 'request_changes', 'Need cost numbers').status_code, 200)
        self.assertEqual(self.types(did), ['decision_created', 'approvers_assigned', 'submitted_for_approval',
                                           'approved', 'changes_requested'])
        change = self.db.activity_logs.find_one({'type': 'changes_requested'})
        self.assertEqual(change['actor_name'], 'Bina')
        self.assertEqual(change['metadata']['comment'], 'Need cost numbers')
        # rejection
        did2 = self.new_decision()
        self.submit(did2)
        self.review('Ali', did2, 'reject', 'Too expensive')
        self.assertIn('rejected', self.types(did2))

    def test_resubmission_keeps_earlier_round(self):
        did = self.new_decision()
        self.submit(did)
        self.review('Ali', did, 'request_changes', 'Add a budget')
        self.login('Pia')
        self.client.put(f'/api/decisions/{did}', json={'description': 'Rent a small office in Gulshan, budget 5000 USD'})
        self.client.post(f'/api/decisions/{did}/submit')
        self.review('Ali', did, 'approve')
        self.review('Bina', did, 'approve')
        # the live approval step was reset by the resubmission...
        steps = self.client.get(f'/api/decisions/{did}/approval-chain').get_json()['approval_steps']
        self.assertEqual(steps[0]['status'], 'approved')
        # ...but the first round's comment is still in the history
        approvals = self.get(did, 'why').get_json()['approvals']
        self.assertTrue(approvals['recorded'])
        self.assertEqual([r['round'] for r in approvals['rounds']], [1, 2])
        self.assertTrue(approvals['rounds'][1]['resubmission'])
        first = approvals['rounds'][0]['reviews'][0]
        self.assertEqual((first['approver'], first['action'], first['comment']), ('Ali', 'changes_requested', 'Add a budget'))
        self.assertEqual(len(approvals['rounds'][1]['reviews']), 2)

    def test_logging_failure_does_not_fail_the_operation(self):
        self.login('Pia')
        with mock.patch('app.activity.ensure_indexes', side_effect=RuntimeError('db down')):
            with self.assertLogs('app.activity', level='ERROR') as logs:
                res = self.client.post('/api/decisions', json=DECISION)
        self.assertEqual(res.status_code, 201)
        self.assertIn('ACTIVITY LOG WRITE FAILED', logs.output[0])
        self.assertIn('decision_created', logs.output[0])   # the full event is in the log for recovery
        self.assertEqual(self.db.decisions.count_documents({}), 1)

    def test_indexes_created(self):
        self.new_decision()
        keys = [tuple(v['key']) for v in self.db.activity_logs.index_information().values()]
        self.assertIn((('decision_id', 1), ('created_at', 1)), keys)

    # ---- implementation ----
    def test_implement_flow_and_permissions(self):
        did = self.new_decision()
        self.login('Pia')
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 409)   # still a draft
        self.submit(did)
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 409)   # pending
        self.review('Ali', did, 'approve')
        self.review('Bina', did, 'approve')
        self.login('Ali')
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 403)   # approver
        self.login('Paul')
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 403)   # not the owner
        self.login('Auda')
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 403)   # auditor
        self.login('Pia')
        res = self.client.post(f'/api/decisions/{did}/implement', json={'note': 'Lease signed'})
        self.assertEqual(res.status_code, 200, res.get_json())
        doc = self.db.decisions.find_one({'title': DECISION['title']})
        self.assertEqual((doc['status'], doc['implemented_by_name']), ('implemented', 'Pia'))
        self.assertIsNotNone(doc['implemented_at'])
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 409)   # duplicate
        log = self.db.activity_logs.find_one({'type': 'implemented'})
        self.assertEqual((log['actor_name'], log['metadata']['note']), ('Pia', 'Lease signed'))

    def test_admin_can_implement_seeded_approved_decision(self):
        did = str(self.db.decisions.insert_one({'title': 'Old approved', 'status': 'approved',
                                                'created_at': datetime(2026, 1, 1)}).inserted_id)
        self.login('Pia')
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 403)
        self.login('Adam')
        self.assertEqual(self.client.post(f'/api/decisions/{did}/implement').status_code, 200)

    # ---- why query ----
    def test_why_returns_everything(self):
        did = self.new_decision()
        self.login('Pia')
        self.client.put(f'/api/decisions/{did}', json={'purpose': 'Reach clients in Dhaka quickly'})
        up = self.client.post(f'/api/decisions/{did}/evidence', content_type='multipart/form-data', data={
            'title': 'Market study', 'description': 'Client map', 'file': (io.BytesIO(b'office clients dhaka market'), 'study.txt')})
        self.assertEqual(up.status_code, 201, up.get_json())
        eid = up.get_json()['_id']
        self.client.post('/api/assumptions', json={'decision_id': did, 'title': 'Rent stays flat', 'review_date': NEXT_WEEK})
        self.client.post(f'/api/decisions/{did}/meetings', json={
            'title': 'Kickoff call', 'meeting_date': '2026-12-01', 'attendees': 'Pia, Ali',
            'transcript': 'We agreed the Gulshan office is closer to most clients.'})
        self.submit(did)
        self.review('Ali', did, 'approve')
        body = self.get(did, 'why').get_json()
        r = body['reasons']
        self.assertTrue(r['original_recorded'])
        self.assertEqual(r['original']['purpose'], DECISION['purpose'])            # original, not the edit
        self.assertEqual(r['current']['purpose'], 'Reach clients in Dhaka quickly')
        self.assertEqual(r['edits'][0]['actor'], 'Pia')
        self.assertEqual([e['title'] for e in body['evidence']], ['Market study'])
        self.assertEqual(body['evidence'][0]['original_filename'], 'study.txt')
        self.assertEqual(body['meetings'][0]['attendees'], ['Pia', 'Ali'])
        self.assertIn('Gulshan', body['meetings'][0]['transcript'])
        self.assertEqual(body['assumptions'][0]['title'], 'Rent stays flat')
        self.assertEqual(body['approvals']['rounds'][0]['reviews'][0]['approver'], 'Ali')
        # the existing secure download route still serves the file
        dl = self.client.get(body['evidence'][0]['download_url'])
        self.assertEqual((dl.status_code, dl.data), (200, b'office clients dhaka market'))
        dl.close()
        self.client.delete(f'/api/evidence/{eid}')   # removes the uploaded test file again

    def test_why_for_old_decision_says_history_is_missing(self):
        did = str(self.db.decisions.insert_one({
            'title': 'Seeded', 'description': 'd', 'purpose': 'p', 'status': 'approved', '_seeded': True,
            'created_at': datetime(2026, 1, 1)}).inserted_id)
        self.login('Auda')
        body = self.get(did, 'why').get_json()
        self.assertFalse(body['reasons']['original_recorded'])
        self.assertIn('not recorded', body['reasons']['note'])
        self.assertFalse(body['approvals']['recorded'])
        self.assertIn('no approval record', body['approvals']['note'])
        self.assertTrue(body['decision']['sample'])
        self.assertFalse(body['history_recorded'])
        self.assertEqual((body['evidence'], body['meetings'], body['assumptions']), ([], [], []))

    def test_invalid_missing_and_unauthenticated(self):
        self.login('Pia')
        for what in ('why', 'timeline'):
            self.assertEqual(self.get('not-an-id', what).status_code, 400)
            self.assertEqual(self.get('0' * 24, what).status_code, 404)
        anon = create_app().test_client()
        self.assertEqual(anon.get(f"/api/decisions/{'0' * 24}/why").status_code, 401)
        self.assertEqual(anon.get(f"/api/decisions/{'0' * 24}/timeline").status_code, 401)
        self.assertEqual(anon.get('/why').status_code, 302)
        self.assertEqual(anon.get('/timeline').status_code, 302)

    # ---- timeline ----
    def test_timeline_has_all_event_types_in_order_without_duplicates(self):
        did = self.new_decision()
        self.login('Pia')
        self.client.put(f'/api/decisions/{did}', json={'purpose': 'A new purpose that is long enough'})
        up = self.client.post(f'/api/decisions/{did}/evidence', content_type='multipart/form-data',
                              data={'title': 'Quote', 'file': (io.BytesIO(b'rent quote for the office'), 'quote.txt')})
        eid = up.get_json()['_id']
        a = self.client.post('/api/assumptions', json={'decision_id': did, 'title': 'Rent flat', 'review_date': NEXT_WEEK}).get_json()
        self.client.put(f"/api/assumptions/{a['_id']}", json={'status': 'validated'})
        t = self.client.post('/api/tasks', json={'decision_id': did, 'title': 'Sign lease', 'assigned_to': 'Pia',
                                                 'deadline': NEXT_WEEK}).get_json()
        self.client.patch(f"/api/tasks/{t['_id']}/status", json={'status': 'in_progress'})
        pts = [('2026-12-01', 1.0), ('2026-12-02', 1.01), ('2026-12-03', 1.02)]
        with mock.patch('app.routes.risk_routes.fetch_rates', return_value=pts):
            self.assertEqual(self.client.post(f'/api/decisions/{did}/risk', json={}).status_code, 201)
        self.client.post(f'/api/decisions/{did}/meetings', json={'title': 'Kickoff', 'transcript': 'x' * 30})
        self.submit(did)
        self.review('Ali', did, 'request_changes', 'More detail')
        self.login('Pia')
        self.client.post(f'/api/decisions/{did}/submit')
        self.review('Ali', did, 'approve')
        self.review('Bina', did, 'approve')
        self.login('Pia')
        self.client.post(f'/api/decisions/{did}/implement')

        body = self.get(did, 'timeline').get_json()
        types = [e['type'] for e in body['events']]
        for expected in ('decision_created', 'decision_updated', 'evidence_uploaded', 'assumption_created',
                         'assumption_updated', 'task_created', 'task_status_changed', 'risk_assessed',
                         'transcript_added', 'approvers_assigned', 'submitted_for_approval', 'changes_requested',
                         'resubmitted_for_approval', 'approved', 'implemented'):
            self.assertIn(expected, types)
        # chronological, ids sequential
        ats = [e['at'] for e in body['events']]
        self.assertEqual(ats, sorted(ats))
        self.assertEqual(types[0], 'decision_created')
        self.assertEqual(types[-1], 'implemented')
        # no duplicates: each logged record appears once, nothing is derived on top of the log
        for once in ('evidence_uploaded', 'assumption_created', 'task_created', 'task_status_changed',
                     'risk_assessed', 'transcript_added', 'decision_created'):
            self.assertEqual(types.count(once), 1, once)
        self.assertEqual(types.count('approved'), 2)
        self.assertTrue(all(e['source'] == 'log' for e in body['events']))
        self.assertIsNone(body['history_note'])
        change = next(e for e in body['events'] if e['type'] == 'changes_requested')
        self.assertEqual((change['actor'], change['metadata']['comment']), ('Ali', 'More detail'))
        self.client.delete(f'/api/evidence/{eid}')

    def test_timeline_for_old_decision_uses_existing_records_once(self):
        old = datetime(2026, 3, 1, 10, 0)
        oid = self.db.decisions.insert_one({'title': 'Legacy', 'status': 'draft', 'created_at': old}).inserted_id
        self.db.evidence.insert_one({'decision_id': oid, 'title': 'Old report', 'created_at': old + timedelta(days=1)})
        self.db.assumptions.insert_one({'decision_id': oid, 'title': 'Old assumption',
                                        'created_at': old + timedelta(days=2), 'updated_at': old + timedelta(days=5)})
        self.db.tasks.insert_one({'decision_id': oid, 'title': 'Old task', 'assigned_to': 'X', 'created_at': old,
                                  'status_history': [{'from': None, 'to': 'pending', 'changed_at': old},
                                                     {'from': 'pending', 'to': 'completed', 'changed_at': old + timedelta(days=3)}]})
        self.db.decisions.update_one({'_id': oid}, {'$set': {'approval_steps': [
            {'order': 1, 'approver_name': 'Ali', 'status': 'approved', 'comment': None, 'acted_at': old + timedelta(days=4)}]}})
        self.login('Auda')
        body = self.get(str(oid), 'timeline').get_json()
        types = [e['type'] for e in body['events']]
        self.assertEqual(types, ['decision_created', 'task_created', 'evidence_uploaded', 'assumption_created',
                                 'task_status_changed', 'approved', 'assumption_updated'])
        self.assertTrue(all(e['source'] == 'record' for e in body['events']))
        self.assertIn('not recorded', body['history_note'])
        self.assertTrue(body['events'][0]['at'].endswith('+00:00'))

    def test_timeline_empty_state(self):
        oid = self.db.decisions.insert_one({'title': 'Bare'}).inserted_id   # no timestamps at all
        self.login('Pia')
        body = self.get(str(oid), 'timeline').get_json()
        self.assertEqual((body['count'], body['events']), (0, []))
        self.assertTrue(body['history_note'])

    def test_auditor_can_read_but_not_write(self):
        did = self.new_decision()
        self.login('Auda')
        self.assertEqual(self.get(did, 'why').status_code, 200)
        self.assertEqual(self.get(did, 'timeline').status_code, 200)
        res = self.client.post(f'/api/decisions/{did}/meetings', json={'title': 'Meeting', 'transcript': 'x' * 30})
        self.assertEqual(res.status_code, 403)

    # ---- transcripts ----
    def test_transcript_upload_validation_and_file(self):
        did = self.new_decision()
        url = f'/api/decisions/{did}/meetings'
        self.assertEqual(self.client.post(url, json={'title': 'x', 'transcript': 'y' * 30}).status_code, 400)
        self.assertEqual(self.client.post(url, json={'title': 'Good title', 'transcript': 'short'}).status_code, 400)
        self.assertEqual(self.client.post(url, json={'title': 'Good title', 'transcript': 'y' * 30, 'meeting_date': '12/01'}).status_code, 400)
        bad = self.client.post(url, content_type='multipart/form-data', data={
            'title': 'Good title', 'file': (io.BytesIO(b'y' * 40), 'notes.pdf')})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(url, content_type='multipart/form-data', data={
            'title': 'File meeting', 'meeting_date': '2026-12-02', 'attendees': 'A, B',
            'file': (io.BytesIO(b'We discussed the lease terms at length.'), 'notes.txt')})
        self.assertEqual(ok.status_code, 201, ok.get_json())
        m = self.get(did, 'why').get_json()['meetings'][0]
        self.assertEqual((m['title'], m['source'], m['added_by']), ('File meeting', 'Uploaded file: notes.txt', 'Pia'))
        # uploaded transcripts are found by Full Text Search
        found = self.client.get('/api/search', query_string={'q': 'lease terms'}).get_json()
        self.assertEqual(found['results'][0]['decision_id'], did)

    # ---- regression ----
    def test_graph_and_search_still_work(self):
        did = self.new_decision()
        self.assertEqual(self.client.get(f'/api/decisions/{did}/graph').status_code, 200)
        self.assertEqual(self.client.get('/api/search', query_string={'q': 'Dhaka'}).status_code, 200)
        for path in ('/why', '/timeline', '/graph', '/search', '/'):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            res.close()


if __name__ == '__main__':
    unittest.main()
