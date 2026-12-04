"""Reproduce the current-head no-change repair recorded for maintenance PR 18."""
import copy
import unittest
from unittest import mock

from test_maintenance_pipeline import World, fp, HEAD21, state_store


class EvidenceRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.world = w = World()
        self.fp = key = fp(21)
        w.adopt()
        w.review(findings=True)
        w.state['attempted'][key]['count'] = 2
        w.state['tasks'][key].update({
            'status': 'repair_no_output', 'pr_number': 18,
            'terminal_kind': 'repair', 'terminal_outcome': 'repair_success_no_new_head',
            'terminal_run_id': 456, 'reservation_id': 'repair-id',
            'repair_triggers': {'x': {'head_sha': HEAD21, 'reason': 'review',
                'trigger_id': 'review-88', 'reservation_id': 'repair-id',
                'terminal_run_id': 456, 'outcome': 'repair_success_no_new_head'}},
        })
        w.state['blocked'][key] = {'reason': 'repair_success_no_new_head', 'run_id': 456}
        self.evidence = {'head': HEAD21, 'artifact_id': 123, 'run_id': 12, 'run_attempt': 1,
                         'commit': 'a'*40, 'digest': 'sha256:'+'c'*64, 'helper_version': '0.1.2'}
        w.candidate_evidence.return_value = self.evidence

    def test_readonly_then_single_review_then_approval_releases_block_only(self):
        w = self.world
        before = copy.deepcopy(w.state)
        self.assertEqual(w.tick(True)['status'], 'would_request_evidence_review')
        self.assertEqual(w.state, before)
        self.assertEqual(w.mutations, [])
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        self.assertEqual(len(w.mutations), 2)
        self.assertIn(self.fp, w.state['blocked'])
        w.review('APPROVED')
        w.reviews[18][0]['id'] = 99
        w.reviews[18][0]['submitted_at'] = '2099-01-01T00:00:00Z'
        self.assertEqual(w.tick()['status'], 'evidence_review_reconciled')
        self.assertNotIn(self.fp, w.state['blocked'])
        self.assertEqual(w.merge_calls, [])
        self.assertEqual(w.tick()['status'], 'merge_reconciled')
        self.assertEqual(w.state['attempted'], before['attempted'])
        self.assertEqual(len(w.mutations), 2)

    def test_stale_receipt_wrong_head_and_failed_checks_stay_blocked(self):
        w = self.world
        t = w.state['tasks'][self.fp]['repair_triggers']['x']
        for key, value in [('terminal_run_id', 457), ('reservation_id','other'), ('head_sha','e'*40)]:
            with self.subTest(key=key), mock.patch.dict(t, {key:value}):
                self.assertEqual(w.tick()['status'], 'blocked')
        w.prs[18]['statusCheckRollup'][1]['conclusion'] = 'FAILURE'
        self.assertEqual(w.tick()['status'], 'blocked')
        w.candidate_evidence.assert_not_called()
        self.assertEqual(w.mutations, [])

    def test_coalesced_and_aliased_review_receipts_preserve_one_request(self):
        w = self.world
        task = w.state['tasks'][self.fp]
        original = task['repair_triggers'].pop('x')
        for reason, trigger_id in [('review', 'review-77'), ('copilot-review:submitted', '88')]:
            key = state_store.record_repair_trigger(task, HEAD21, reason, trigger_id, 'repair-id', 2)
            task['repair_triggers'][key].update(
                terminal_run_id=456, outcome=original['outcome'])
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        self.assertEqual(len(w.mutations), 2)
        self.assertEqual(w.state['attempted'][self.fp]['count'], 2)

    def test_new_main_patch_is_reconciled_after_independent_approval(self):
        w = self.world
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        w.review('APPROVED')
        w.reviews[18][0].update(id=103, submitted_at='2099-01-01T00:00:00Z')
        # The verified candidate is still for its old base. Normal reconciliation
        # must refresh it, then apply the current version policy before merging.
        w.snapshots[18]['main_intent']['helper_version'] = '0.1.2'
        w.snapshots[18]['behind'] = True
        self.assertEqual(w.tick()['status'], 'evidence_review_reconciled')
        self.assertEqual(w.tick()['status'], 'base_refresh_requested')
        self.assertEqual(w.merge_calls, [])
        self.assertEqual(w.state['attempted'][self.fp]['count'], 2)

    def test_effective_approval_survives_later_nonactionable_comment(self):
        w = self.world
        w.tick()
        w.review('APPROVED')
        approved = w.reviews[18][0]
        approved.update(id=100, submitted_at='2099-01-01T00:00:00Z')
        w.reviews[18].append(dict(approved, id=101, state='COMMENTED', body='No findings'))
        self.assertEqual(w.tick()['status'], 'evidence_review_reconciled')
        self.assertEqual(w.tick()['status'], 'merge_reconciled')
        self.assertEqual(w.state['attempted'][self.fp]['count'], 2)

    def test_independent_new_finding_before_recovery_poll(self):
        w = self.world
        w.review(findings=True)
        w.reviews[18][0]['id'] = 101
        w.threads[0]['comments']['nodes'][0]['pullRequestReview']['databaseId'] = 101
        self.assertEqual(w.tick()['status'], 'evidence_review_reconciled')
        self.assertEqual(w.tick()['status'], 'review_repair')
        self.assertEqual(w.state['attempted'][self.fp]['count'], 3)

    def test_new_current_review_finding_can_use_only_remaining_attempt(self):
        w = self.world
        w.tick()
        w.review(findings=True)
        w.reviews[18][0].update(id=101, submitted_at='2099-01-01T00:00:00Z')
        w.threads[0]['comments']['nodes'][0]['pullRequestReview']['databaseId'] = 101
        self.assertEqual(w.tick()['status'], 'evidence_review_reconciled')
        self.assertEqual(w.tick()['status'], 'review_repair')
        self.assertEqual(w.tick()['status'], 'reservation_active')
        self.assertEqual(w.state['attempted'][self.fp]['count'], 3)
        self.assertEqual(sum(call[:2] == ['workflow','run'] for call in w.mutations), 1)

    def test_review_arriving_before_poll_does_not_consume_followup_delivery(self):
        w = self.world
        w.review(findings=True)
        w.reviews[18][0]['id'] = 101
        w.threads[0]['comments']['nodes'][0]['pullRequestReview']['databaseId'] = 101
        self.assertEqual(w.tick()['status'], 'evidence_review_reconciled')
        self.assertEqual(w.tick()['status'], 'review_repair')
        # Complete that final repair on the same head using the shared transition.
        task = w.state['tasks'][self.fp]
        run = {'databaseId':900,'status':'completed','conclusion':'success',
               'url':'https://github.com/drolevar/agy-import/actions/runs/900'}
        with mock.patch.object(state_store,'upsert_blocked_issue'):
            state_store.apply_terminal_outcome('drolevar/agy-import', w.state, self.fp,
                task, 'repair', run, 'success', ghfunc=w.gh)
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        self.assertEqual(sum(c[1].endswith('/copilot-code-review') for c in w.mutations), 1)
        self.assertEqual(w.state['attempted'][self.fp]['count'], 3)

    def test_carried_finding_and_uncertain_delivery_do_not_allocate_again(self):
        w = self.world
        original = w.gh
        def uncertain(args, *a, **kw):
            result = original(args, *a, **kw)
            if args[1].endswith('/copilot-code-review'):
                result.returncode = 1
            return result
        w.gh = uncertain
        self.assertEqual(w.tick()['request'], 'review_request_uncertain')
        w.reviews[18][0].update(id=105, submitted_at='2099-01-01T00:00:00Z',
            body='[Open](https://github.com/drolevar/agy-import/pull/18#discussion_r144)')
        w.threads[0]['comments']['nodes'][0]['databaseId'] = 144
        self.assertEqual(w.tick()['status'], 'awaiting_evidence_review')
        self.assertEqual(len(w.mutations), 2)
        self.assertIn(self.fp, w.state['blocked'])
        self.assertEqual(w.state['attempted'][self.fp]['count'], 2)


class CandidateBindingTest(unittest.TestCase):
    def test_exact_job_run_test_merge_digest_and_fingerprint(self):
        import tempfile
        import zipfile
        from pathlib import Path
        import candidate_review_evidence as evidence
        from test_release_bundle import bundle_inputs
        from test_maintenance_pipeline import REPO, MAIN, MERGE, pr

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = bundle_inputs(root, commit=MERGE)
            evidence.bundle.create_bundle(args)
            archive = root / 'bundle.zip'
            with zipfile.ZipFile(archive, 'w') as zipped:
                for file in Path(args.assets_dir).iterdir():
                    zipped.write(file, file.name)
            job = {'run_id':123, 'run_attempt':1, 'name':'test', 'conclusion':'success'}
            run = {'id':123, 'run_attempt':1, 'path':'.github/workflows/helper.yml',
                   'event':'pull_request','conclusion':'success','head_sha':HEAD21,
                   'head_repository':{'full_name':REPO},'pull_requests':[
                       {'number':18,'head':{'sha':HEAD21},'base':{'ref':'main','sha':MAIN}}]}
            artifact = {'id':321,'name':'certified-helper-candidate','expired':False,
                        'size_in_bytes':archive.stat().st_size,
                        'digest':'sha256:'+evidence.bundle.digest(archive.read_bytes()),
                        'workflow_run':{'id':123,'head_sha':HEAD21}}
            commit = {'parents':[{'sha':MAIN},{'sha':HEAD21}]}
            responses = {'actions/jobs/456':job,'actions/runs/123':run,'git/commits/'+MERGE:commit}
            pull = pr(18,21,HEAD21)
            pull['statusCheckRollup'][1]['detailsUrl'] = f'https://github.com/{REPO}/actions/runs/123/job/456'
            fingerprint = '1.5.20:'+'a'*64
            def verify(fp=fingerprint):
                return evidence.candidate_review_evidence(REPO, fp, pull, {'intent':{'helper_version':'0.1.1'}})
            with (mock.patch.object(evidence.artifacts,'api',side_effect=lambda _,key:responses[key]),
                  mock.patch.object(evidence.artifacts,'pages',return_value=[artifact]),
                  mock.patch.object(evidence.artifacts,'fetch_zip',side_effect=lambda _,i,p:p.write_bytes(archive.read_bytes()))):
                self.assertEqual(verify()['artifact_id'], 321)
                for obj,key,value in [(job,'run_attempt',2),(run,'path','.github/workflows/other.yml'),
                        (run,'head_sha',MAIN),(commit,'parents',[{'sha':MAIN}]),
                        (artifact,'digest','sha256:'+'f'*64),(artifact,'expired',True)]:
                    with self.subTest(key=key), mock.patch.dict(obj,{key:value}), self.assertRaises(ValueError):
                        verify()
                with self.assertRaises(ValueError):
                    verify('1.5.21:'+'a'*64)
