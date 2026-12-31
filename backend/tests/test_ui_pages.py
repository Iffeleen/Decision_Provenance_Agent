"""
Tests for the redesigned pages: they are served, their shared files load before login,
and the graph works for a decision that already has approvers.

Run from backend/:
    python -m unittest tests/test_ui_pages.py
"""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_eshika_module2  # noqa: E402  (its login and decision helpers)

FRONTEND = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'frontend')


class UiPagesTest(unittest.TestCase):
    setUp = test_eshika_module2.EshikaModule2Test.setUp
    login = test_eshika_module2.EshikaModule2Test.login
    new_decision = test_eshika_module2.EshikaModule2Test.new_decision

    def get(self, path):
        with self.client.get(path) as res:
            return res.status_code

    def test_shared_files_load_on_the_login_page_but_pages_need_login(self):
        self.assertEqual(self.get('/assets/app.css'), 200)
        self.assertEqual(self.get('/assets/app.js'), 200)
        self.assertEqual(self.get('/assets/../../backend/run.py'), 404)
        self.assertEqual(self.get('/decisions'), 302)
        self.assertEqual(self.get('/api/decisions'), 401)

    def test_every_menu_link_opens_a_page(self):
        with open(os.path.join(FRONTEND, 'assets', 'app.js'), encoding='utf-8') as f:
            links = set(re.findall(r"\['(/[a-z]*)(?:#[a-z]+)?', '", f.read()))
        self.assertGreater(len(links), 12)
        self.login('Adam')
        for path in links | {'/decision'}:
            self.assertEqual(self.get(path), 200, path)

    def test_graph_and_decision_work_when_approvers_are_assigned(self):
        decision_id = self.new_decision()
        for path in (f'/api/decisions/{decision_id}', f'/api/decisions/{decision_id}/graph'):
            self.assertEqual(self.get(path), 200, path)
        steps = self.client.get(f'/api/decisions/{decision_id}').get_json()['approval_steps']
        self.assertEqual(steps[0]['approver_id'], self.ids['Ali'])


if __name__ == '__main__':
    unittest.main()
