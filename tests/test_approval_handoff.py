import unittest
from unittest.mock import patch

from test_maintenance_pipeline import HEAD21 as HEAD, MERGE, World, fp, pipeline
from maintenance_approval import wait_for_approval


class ApprovalHandoff(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.world.adopt()

    def test_late_approval_without_review_event(self):
        pr = self.world.prs[18]
        reviews = [[], [{'commit_id': HEAD, 'user': {'login': pipeline.automerge.COPILOT},
                         'id': 51, 'state': 'APPROVED'}]]
        with patch.object(pipeline.state_store, 'remote_state', return_value=(self.world.state, 'blob')), \
             patch.object(pipeline, 'read_pr', return_value=pr), \
             patch.object(pipeline, 'reviews_for', side_effect=reviews), patch('time.sleep') as sleep:
            self.assertTrue(wait_for_approval('drolevar/agy-import', HEAD, polls=2))
            sleep.assert_called_once()

    def test_wrong_head_or_closed_pr_does_not_wake(self):
        for changes in ({'headRefOid': '1' * 40}, {'state': 'CLOSED'}, {'isDraft': True}):
            with self.subTest(changes=changes), \
                 patch.object(pipeline.state_store, 'remote_state', return_value=(self.world.state, 'blob')), \
                 patch.object(pipeline, 'read_pr', return_value={**self.world.prs[18], **changes}), \
                 patch.object(pipeline, 'reviews_for') as reviews:
                self.assertFalse(wait_for_approval('drolevar/agy-import', HEAD, polls=1))
                reviews.assert_not_called()

    def test_stale_review_times_out_without_writes(self):
        with patch.object(pipeline.state_store, 'remote_state', return_value=(self.world.state, 'blob')), \
             patch.object(pipeline, 'read_pr', return_value=self.world.prs[18]), \
             patch.object(pipeline, 'reviews_for', return_value=[
                 {'commit_id': '2' * 40, 'user': {'login': pipeline.automerge.COPILOT}, 'state': 'APPROVED'}]), \
             patch('time.sleep') as sleep:
            self.assertFalse(wait_for_approval('drolevar/agy-import', HEAD, polls=1))
            sleep.assert_not_called()

    def test_verified_publication_immediately_selects_next_build(self):
        self.world.prs[18].update(state='MERGED', mergeCommit={'oid': MERGE})
        self.world.publication_result = {'status': 'published', 'tag': 'helper/v0.1.2', 'commit': MERGE}
        result = self.world.tick(controller=pipeline.run_tick)
        self.assertEqual(result['status'], 'published')
        self.assertIn(fp(21), self.world.state['pipeline']['completed'])
        self.assertEqual(self.world.state['pipeline']['active_fingerprint'], fp(22))
        self.assertIn('next', result)

    def test_waiting_publication_and_dry_run_do_not_dispatch_follow_up(self):
        for status, dry in [('publication_pending', False), ('blocked', False), ('published', True)]:
            with patch.object(pipeline, 'tick', return_value={'status': status}) as tick:
                self.assertEqual(pipeline.run_tick('repo', dry), {'status': status})
                tick.assert_called_once()
