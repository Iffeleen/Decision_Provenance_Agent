"""
Tests for Ifreet's Feature 12: Evidence -> Decision linking.
Uses an in-memory fake MongoDB, so no database or internet is needed.

Run from backend/:
    python -m unittest tests/test_evidence_links.py
"""
import io
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import mongomock
from bson import ObjectId

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.routes import evidence_link_routes  # noqa: E402

ROUTE_MODULES = ('graph_routes', 'decision_routes', 'evidence_routes', 'evidence_link_routes')


class EvidenceLinkTest(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        evidence_link_routes._indexed_dbs.clear()
        upload_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, upload_dir)
        patches = [mock.patch(f'app.routes.{m}.get_db', return_value=self.db) for m in ROUTE_MODULES]
        patches += [mock.patch('app.auth.get_db', return_value=self.db),
                    mock.patch('app.routes.evidence_routes.UPLOAD_FOLDER', upload_dir),
                    mock.patch.dict(os.environ, {'EVIDENCE_AI_READING': 'off'})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = create_app().test_client()
        self.users = {name: self.db.users.insert_one({'name': name.title(), 'email': f'{name}@co.com',
                                                      'role': role}).inserted_id
                      for name, role in [('ifreet', 'proposer'), ('other', 'proposer'), ('approver', 'approver'),
                                         ('auditor', 'auditor'), ('admin', 'admin')]}
        self.login('ifreet')
        self.d1, self.d2 = self.decision('Approve project budget'), self.decision('Hire two designers')
        self.login('other')
        self.d3 = self.decision('Other team decision')
        self.login('ifreet')

    def login(self, name):
        with self.client.session_transaction() as sess:
            sess['user_id'] = str(self.users[name])

    def decision(self, title):
        res = self.client.post('/api/decisions', json={
            'title': title, 'description': 'A decision used in the linking tests',
            'purpose': 'Check that evidence links work', 'proposed_by': 'Tester',
            'decision_date': '2026-12-16', 'importance': 'medium'})
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()['_id']

    def upload(self, decision_id, name='budget.csv'):
        res = self.client.post(f'/api/decisions/{decision_id}/evidence',
                               data={'file': (io.BytesIO(b'item,cost\ndesign,500\n'), name)},
                               content_type='multipart/form-data')
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()['_id']

    def link(self, decision_id, evidence_id):
        return self.client.post(f'/api/decisions/{decision_id}/evidence-links', json={'evidence_id': evidence_id})

    def links_of(self, decision_id, history=False):
        return self.client.get(f'/api/decisions/{decision_id}/evidence-links' + ('?history=1' if history else '')).get_json()

    def decisions_of(self, evidence_id, history=False):
        return self.client.get(f'/api/evidence/{evidence_id}/decisions' + ('?history=1' if history else '')).get_json()

    def test_upload_is_linked_and_both_directions_work(self):
        e1 = self.upload(self.d1)
        body = self.links_of(self.d1)
        self.assertEqual(body['count'], 1)
        link = body['links'][0]
        self.assertEqual((link['origin'], link['linked_by_name'], link['status']), ('upload', 'Ifreet', 'active'))
        self.assertEqual(link['evidence']['uploaded_by_name'], 'Ifreet')
        self.assertEqual(link['evidence']['download_url'], f'/api/evidence/{e1}/file')
        self.assertNotIn('stored_filename', str(body))  # no storage names leak
        back = self.decisions_of(e1)
        self.assertEqual([l['decision']['title'] for l in back['links']], ['Approve project budget'])
        self.assertEqual(back['links'][0]['decision']['status'], 'draft')

    def test_many_files_per_decision_and_one_file_for_many_decisions(self):
        e1, e2 = self.upload(self.d1, 'budget.csv'), self.upload(self.d1, 'transcript.txt')
        self.assertEqual(self.link(self.d2, e1).status_code, 201)
        self.assertEqual(self.links_of(self.d1)['count'], 2)
        self.assertEqual(self.links_of(self.d2)['links'][0]['evidence']['_id'], e1)
        self.assertEqual({l['decision']['_id'] for l in self.decisions_of(e1)['links']}, {self.d1, self.d2})
        self.assertEqual(self.db.evidence.count_documents({}), 2)  # linking never copies the file record
        logged = self.db.activity_logs.find_one({'type': 'evidence_linked', 'decision_id': ObjectId(self.d2)})
        self.assertEqual((logged['actor_name'], logged['metadata']['ref_id']), ('Ifreet', e1))

    def test_duplicate_and_concurrent_duplicate_links_are_refused(self):
        e1 = self.upload(self.d1)
        self.assertEqual(self.link(self.d2, e1).status_code, 201)
        self.assertEqual(self.link(self.d2, e1).status_code, 409)
        self.assertEqual(self.link(self.d1, e1).status_code, 409)  # the upload link already exists
        # Two requests racing past the API checks: the unique index stops the second insert.
        actor = (self.users['ifreet'], 'Ifreet')
        first = evidence_link_routes.create_link(self.db, ObjectId(self.d3), ObjectId(e1), 'manual', actor)
        second = evidence_link_routes.create_link(self.db, ObjectId(self.d3), ObjectId(e1), 'manual', actor)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(self.db.evidence_links.count_documents(
            {'decision_id': ObjectId(self.d3), 'evidence_id': ObjectId(e1), 'status': 'active'}), 1)

    def test_unlink_keeps_file_and_history_and_can_relink(self):
        e1 = self.upload(self.d1)
        link_id = self.link(self.d2, e1).get_json()['_id']
        res = self.client.post(f'/api/evidence-links/{link_id}/unlink')
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self.links_of(self.d2)['count'], 0)
        history = self.links_of(self.d2, history=True)['links']
        self.assertEqual((history[0]['status'], history[0]['unlinked_by_name']), ('unlinked', 'Ifreet'))
        download = self.client.get(f'/api/evidence/{e1}/file')
        self.assertEqual(download.status_code, 200)
        download.close()
        self.assertEqual(self.client.post(f'/api/evidence-links/{link_id}/unlink').status_code, 409)

        self.assertEqual(self.link(self.d2, e1).status_code, 201)
        self.assertEqual([l['status'] for l in self.links_of(self.d2, history=True)['links']], ['active', 'unlinked'])
        self.assertEqual(self.db.activity_logs.count_documents({'type': 'evidence_unlinked'}), 1)

    def test_approval_lock_and_before_after_approval(self):
        e1, e2 = self.upload(self.d1, 'early.csv'), self.upload(self.d2, 'late.csv')
        upload_link = self.links_of(self.d1)['links'][0]['_id']
        approved_time = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.db.decisions.update_one({'_id': ObjectId(self.d1)}, {'$set': {
            'status': 'approved', 'approval_steps': [{'status': 'approved', 'acted_at': approved_time}]}})
        self.db.evidence_links.update_one({'_id': ObjectId(upload_link)},
                                          {'$set': {'linked_at': approved_time - timedelta(days=1)}})
        self.assertEqual(self.link(self.d1, e2).status_code, 201)  # still allowed, but marked
        timing = {l['evidence']['title']: l['approval_timing'] for l in self.links_of(self.d1)['links']}
        self.assertEqual(timing, {'early.csv': 'before_approval', 'late.csv': 'after_approval'})
        body = self.links_of(self.d1)
        self.assertFalse(body['can_unlink'])
        self.assertEqual(self.client.post(f'/api/evidence-links/{upload_link}/unlink').status_code, 409)

        self.db.decisions.update_one({'_id': ObjectId(self.d2)}, {'$set': {'status': 'rejected'}})
        self.assertEqual(self.link(self.d2, e1).status_code, 409)

    def test_permissions(self):
        e1 = self.upload(self.d1)
        link_id = self.links_of(self.d1)['links'][0]['_id']
        self.login('other')
        self.assertEqual(self.link(self.d3, e1).status_code, 403)   # not their evidence
        self.assertEqual(self.link(self.d1, e1).status_code, 403)   # not their decision
        self.assertEqual(self.client.post(f'/api/evidence-links/{link_id}/unlink').status_code, 403)
        self.assertEqual(self.client.get(f'/api/decisions/{self.d1}/linkable-evidence').status_code, 403)
        self.assertEqual(self.client.get(f'/api/decisions/{self.d3}/linkable-evidence').get_json()['total'], 0)
        self.login('approver')
        self.assertEqual(self.link(self.d1, e1).status_code, 403)
        self.login('auditor')
        self.assertEqual(self.link(self.d2, e1).status_code, 403)
        self.assertEqual(self.links_of(self.d1)['count'], 1)        # auditors can still read
        self.login('admin')
        self.assertEqual(self.link(self.d3, e1).status_code, 201)
        with self.client.session_transaction() as sess:
            sess.clear()
        self.assertEqual(self.client.get(f'/api/decisions/{self.d1}/evidence-links').status_code, 401)
        self.assertEqual(self.client.get(f'/api/evidence/{e1}/decisions').status_code, 401)
        self.assertEqual(self.client.get(f'/api/evidence/{e1}/file').status_code, 401)

    def test_invalid_ids_and_missing_records(self):
        e1 = self.upload(self.d1)
        missing = str(ObjectId())
        self.assertEqual(self.client.get('/api/decisions/bad-id/evidence-links').status_code, 400)
        self.assertEqual(self.client.get(f'/api/decisions/{missing}/evidence-links').status_code, 404)
        self.assertEqual(self.client.get('/api/evidence/bad-id/decisions').status_code, 400)
        self.assertEqual(self.client.get(f'/api/evidence/{missing}/decisions').status_code, 404)
        self.assertEqual(self.client.post(f'/api/decisions/{self.d2}/evidence-links', json={}).status_code, 400)
        self.assertEqual(self.client.post(f'/api/decisions/{self.d2}/evidence-links', data='x').status_code, 400)
        self.assertEqual(self.link(self.d2, 'bad-id').status_code, 400)
        self.assertEqual(self.link(self.d2, missing).status_code, 404)
        self.assertEqual(self.link(missing, e1).status_code, 404)
        self.assertEqual(self.client.post('/api/evidence-links/bad-id/unlink').status_code, 400)
        self.assertEqual(self.client.post(f'/api/evidence-links/{missing}/unlink').status_code, 404)
        self.assertEqual(self.client.get(f'/api/decisions/{self.d2}/linkable-evidence?page=x').status_code, 400)

    def test_older_evidence_gets_its_link_once_and_unlink_sticks(self):
        created = datetime(2026, 11, 1, tzinfo=timezone.utc)
        old_id = self.db.evidence.insert_one({'decision_id': ObjectId(self.d1), 'title': 'Old quote', 'type': 'pdf',
                                              'source': 'Uploaded file', 'created_at': created}).inserted_id
        first = self.links_of(self.d1)['links']
        self.assertEqual((first[0]['origin'], first[0]['linked_at']), ('legacy', created.isoformat()))
        self.links_of(self.d1)
        self.decisions_of(str(old_id))
        self.assertEqual(self.db.evidence_links.count_documents({}), 1)
        self.client.post(f"/api/evidence-links/{first[0]['_id']}/unlink")
        self.assertEqual(self.links_of(self.d1)['count'], 0)  # not recreated after unlinking

    def test_search_and_pagination_of_linkable_evidence(self):
        ids = [self.upload(self.d1, f'report-{i}.csv') for i in range(12)]
        self.upload(self.d1, 'diagram.csv')
        self.link(self.d2, ids[0])
        page1 = self.client.get(f'/api/decisions/{self.d2}/linkable-evidence?q=REPORT').get_json()
        self.assertEqual((page1['total'], page1['pages'], len(page1['items'])), (11, 2, 10))
        page2 = self.client.get(f'/api/decisions/{self.d2}/linkable-evidence?q=report&page=2').get_json()
        self.assertEqual(len(page2['items']), 1)
        self.assertNotIn(ids[0], [e['_id'] for e in page1['items'] + page2['items']])  # already linked here
        odd = self.client.get(f'/api/decisions/{self.d2}/linkable-evidence?q=(.*').get_json()
        self.assertEqual(odd['total'], 0)

    def test_delete_is_blocked_while_file_supports_other_decisions(self):
        e1 = self.upload(self.d1)
        link_id = self.link(self.d2, e1).get_json()['_id']
        self.assertEqual(self.client.delete(f'/api/evidence/{e1}').status_code, 409)
        self.client.post(f'/api/evidence-links/{link_id}/unlink')
        self.assertEqual(self.client.delete(f'/api/evidence/{e1}').status_code, 200)
        history = self.links_of(self.d1, history=True)['links']
        self.assertEqual((history[0]['status'], history[0]['evidence']), ('unlinked', None))
        self.assertEqual(self.db.evidence_links.count_documents({}), 2)  # nothing deleted from history

    def test_links_survive_a_restart(self):
        e1 = self.upload(self.d1)
        self.link(self.d2, e1)
        self.client = create_app().test_client()
        self.login('ifreet')
        self.assertEqual(self.decisions_of(e1)['count'], 2)


if __name__ == '__main__':
    unittest.main()
