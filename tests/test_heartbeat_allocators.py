"""Composed regressions for periodic callers of the existing paid allocators."""
import base64
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT=Path(__file__).parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
sys.path.insert(0,str(ROOT/'tests'))
import check_agy_release as state
import maintenance_repair as repair
from test_controller_integration import ControllerWorld, FP, HEAD, cp, initial_state, release_identity, runrow


class ReviewWorld(ControllerWorld):
    def __init__(self,review_state='COMMENTED',threads=()):
        super().__init__(initial_state())
        self.reviews=[{'id':88,'commit_id':HEAD,'state':review_state,
            'submitted_at':'2026-12-03T12:00:00Z','body':'No open issues',
            'user':{'login':repair.COPILOT}}]
        self.threads=list(threads)

    def gh(self,args,input_data=None,check=True):
        if args[0]=='api' and '/reviews?' in args[1]:
            return cp(json.dumps(self.reviews))
        if args[:2]==['api','graphql']:
            return cp(json.dumps({'data':{'repository':{'pullRequest':{'reviewThreads':{
                'nodes':self.threads,'pageInfo':{'hasNextPage':False,'endCursor':None}}}}}}))
        return super().gh(args,input_data=input_data,check=check)


def thread(resolved=False,outdated=False,review_id=88):
    return {'isResolved':resolved,'isOutdated':outdated,'comments':{
        'pageInfo':{'hasNextPage':False},'nodes':[{'body':'The runtime version differs from release intent.',
        'author':{'login':repair.COPILOT_GRAPHQL},'pullRequestReview':{'databaseId':review_id}}]}}


def call_repair(world,reason='check-failure',trigger='run-901-attempt-1',head=None,dry_run=False,save=None):
    with mock.patch.object(repair,'gh',side_effect=world.gh), \
         mock.patch.object(state,'gh',side_effect=world.gh), \
         mock.patch.object(state,'ensure_state_branch') as ensure, \
         mock.patch.object(state,'remote_state',side_effect=world.remote_state), \
         mock.patch.object(state,'save_remote',side_effect=save or world.save_remote):
        code=repair.dispatch_repair('drolevar/agy-import',7,reason,trigger,head or world.pr['headRefOid'],dry_run)
    return code,ensure


class DurableRepairReceiptsTest(unittest.TestCase):
    def test_rejected_dispatch_replay_does_not_consume_next_attempt(self):
        world=ControllerWorld(initial_state())
        world.workflow_callback=lambda args: cp('',1,'HTTP 422: invalid dispatch')
        first,_=call_repair(world)
        self.assertEqual(first,1)
        self.assertNotIn('active_repair',world.state['tasks'][FP])
        self.assertEqual(world.state['attempted'][FP]['count'],2)
        before=copy.deepcopy(world.state)
        second,_=call_repair(world)
        self.assertEqual(second,0)
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(world.state,before)

    def test_event_and_heartbeat_review_aliases_share_one_receipt(self):
        world=ReviewWorld('CHANGES_REQUESTED')
        world.workflow_callback=lambda args: cp('',1,'HTTP 422: invalid dispatch')
        call_repair(world,'copilot-review:changes_requested','review-88')
        call_repair(world,'review','88')
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(world.state['attempted'][FP]['count'],2)

    def test_event_run_id_and_heartbeat_attempt_one_share_receipt(self):
        world=ControllerWorld(initial_state())
        world.workflow_callback=lambda args: cp('',1,'HTTP 422: invalid dispatch')
        call_repair(world,trigger='run-901')
        call_repair(world,trigger='run-901-attempt-1')
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(world.state['attempted'][FP]['count'],2)

    def test_coalesced_trigger_receipts_survive_terminal_new_head(self):
        world=ControllerWorld(initial_state())
        call_repair(world,trigger='run-901-attempt-1')
        reservation=world.reservation_ids[0]
        world.run_rows=[runrow(reservation)]
        call_repair(world,trigger='run-902-attempt-1')
        self.assertEqual(len(world.state['tasks'][FP]['repair_triggers']),2)
        world.pr['headRefOid']='n'*40
        world.run_rows=[runrow(reservation,'completed','success')]
        call_repair(world,trigger='run-902-attempt-1')
        self.assertNotIn('active_repair',world.state['tasks'][FP])
        self.assertEqual(world.state['tasks'][FP]['terminal_outcome'],'repair_completed_new_head')
        # A repeated old notification (even if the PR returns to that head) is
        # not a fresh allocation merely because active_repair was retired.
        world.pr['headRefOid']=HEAD
        call_repair(world,trigger='run-902-attempt-1')
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(world.state['attempted'][FP]['count'],2)

    def test_changed_head_does_not_discard_still_running_reservation(self):
        world=ControllerWorld(initial_state())
        call_repair(world)
        reservation=world.reservation_ids[0]
        world.run_rows=[runrow(reservation,'in_progress')]
        world.pr['headRefOid']='n'*40
        call_repair(world,trigger='run-902-attempt-1')
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(world.state['attempted'][FP]['count'],2)
        self.assertEqual(world.state['tasks'][FP]['active_repair']['head_sha'],HEAD)

    def test_new_failing_head_after_reconciliation_can_consume_next_attempt(self):
        world=ControllerWorld(initial_state())
        call_repair(world)
        reservation=world.reservation_ids[0]
        world.run_rows=[runrow(reservation,'completed','success')]
        world.pr['headRefOid']='n'*40
        call_repair(world,trigger='run-902-attempt-1')
        self.assertEqual(world.dispatch_count(),1)
        call_repair(world,trigger='run-902-attempt-1')
        self.assertEqual(world.dispatch_count(),2)
        self.assertEqual(world.state['attempted'][FP]['count'],3)


class ActionableReviewTest(unittest.TestCase):
    def test_commented_no_findings_does_not_spend(self):
        world=ReviewWorld()
        before=copy.deepcopy(world.state)
        call_repair(world,'review','88')
        self.assertEqual(world.dispatch_count(),0)
        self.assertEqual(world.state,before)
        self.assertEqual(world.saves,[])

    def test_resolved_outdated_or_other_review_threads_do_not_spend(self):
        for finding in (thread(resolved=True),thread(outdated=True),thread(review_id=87)):
            with self.subTest(finding=finding):
                world=ReviewWorld(threads=[finding])
                call_repair(world,'review','88')
                self.assertEqual(world.dispatch_count(),0)
                self.assertEqual(world.state['attempted'][FP]['count'],1)

    def test_unresolved_current_head_finding_dispatches_same_pr(self):
        world=ReviewWorld(threads=[thread()])
        call_repair(world,'review','88')
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(world.state['attempted'][FP]['count'],2)
        self.assertIn('repair_pr=7',world.workflow_calls[0])
        self.assertIn('repair_head='+HEAD,world.workflow_calls[0])

    def test_newer_approval_supersedes_old_commented_finding(self):
        world=ReviewWorld(threads=[thread()])
        world.reviews.append({'id':89,'commit_id':HEAD,'state':'APPROVED',
            'submitted_at':'2026-12-03T12:01:00Z','user':{'login':repair.COPILOT}})
        call_repair(world,'review','88')
        self.assertEqual(world.dispatch_count(),0)

    def test_untrusted_reviewer_or_old_head_cannot_spend(self):
        for field,value in (('user',{'login':'someone-else'}),('commit_id','o'*40)):
            with self.subTest(field=field):
                world=ReviewWorld(threads=[thread()])
                world.reviews[0][field]=value
                call_repair(world,'review','88')
                self.assertEqual(world.dispatch_count(),0)

    def test_dry_run_actionable_review_has_no_writes(self):
        world=ReviewWorld(threads=[thread()])
        before=copy.deepcopy(world.state)
        code,ensure=call_repair(world,'review','88',dry_run=True)
        self.assertEqual(code,0)
        ensure.assert_not_called()
        self.assertEqual(world.state,before)
        self.assertEqual(world.dispatch_count(),0)
        self.assertEqual(world.saves,[])


class AllocationStateBoundaryTest(unittest.TestCase):
    def test_repair_waits_for_its_queue_slot(self):
        world=ControllerWorld(initial_state())
        world.state['pipeline']={'schema_version':1,'active_fingerprint':'another:fingerprint'}
        call_repair(world)
        self.assertEqual(world.dispatch_count(),0)
        self.assertEqual(world.state['attempted'][FP]['count'],1)
        self.assertEqual(world.saves,[])

    def test_initial_allocator_waits_for_its_queue_slot(self):
        world=ControllerWorld(initial_state())
        world.pr['state']='CLOSED'
        world.state['pipeline']={'schema_version':1,'active_fingerprint':'another:fingerprint'}
        with mock.patch.object(state,'ensure_state_branch'), \
             mock.patch.object(state,'remote_state',side_effect=world.remote_state), \
             mock.patch.object(state,'save_remote',side_effect=world.save_remote), \
             mock.patch.object(state,'gh',side_effect=world.gh):
            self.assertEqual(state.dispatch_initial('drolevar/agy-import',release_identity()),0)
        self.assertEqual(world.dispatch_count(),0)
        self.assertEqual(world.saves,[])

    def test_state_cas_conflict_aborts_before_paid_dispatch(self):
        world=ControllerWorld(initial_state())
        with self.assertRaises(state.StateConflict):
            call_repair(world,save=mock.Mock(side_effect=state.StateConflict('changed')))
        self.assertEqual(world.dispatch_count(),0)
        self.assertEqual(world.state['attempted'][FP]['count'],1)

    def test_save_remote_never_retries_stale_json_after_conflict(self):
        with mock.patch.object(state,'gh',return_value=cp('',1,'HTTP 409: sha does not match')) as gh:
            with self.assertRaises(state.StateConflict):
                state.save_remote('drolevar/agy-import',state.empty_state(),'old-sha','reserve')
        self.assertEqual(gh.call_count,1)

    def test_save_remote_sends_oversized_state_and_revision_on_stdin(self):
        maintenance_state = state.empty_state()
        # Linux limits each argument to 32 pages, including its terminating NUL.
        maintenance_state["tasks"]["large"] = {"diagnostics": "x" * (32 * os.sysconf("SC_PAGESIZE"))}
        raw_state = (json.dumps(maintenance_state, indent=2, sort_keys=True) + "\n").encode()

        with tempfile.TemporaryDirectory() as directory:
            fake_gh = Path(directory) / "gh"
            fake_gh.write_text(
                '#!/usr/bin/env python3\n'
                'import json, sys\n'
                'from pathlib import Path\n'
                'request = {"args": sys.argv[1:], "body": json.load(sys.stdin)}\n'
                'Path(__file__).with_name("request.json").write_text(json.dumps(request))\n'
                'print(json.dumps({"content": {"sha": "new-sha"}}))\n',
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": directory + os.pathsep + os.environ["PATH"]}):
                new_sha = state.save_remote("drolevar/agy-import", maintenance_state, "old-sha", "reserve")
            request = json.loads(fake_gh.with_name("request.json").read_text(encoding="utf-8"))

        self.assertEqual(new_sha, "new-sha")
        self.assertEqual(request["args"], [
            "api", f"repos/drolevar/agy-import/contents/{state.STATE_PATH}", "-X", "PUT", "--input", "-",
        ])
        body = request["body"]
        content = base64.b64decode(body.pop("content"), validate=True)
        self.assertTrue(content == raw_state, "The request must contain the full serialized state")
        self.assertEqual(body, {"message": "reserve", "branch": "maintenance-state", "sha": "old-sha"})

    def test_new_empty_states_do_not_share_nested_maps(self):
        with mock.patch.object(state,'gh',return_value=cp('',1,'HTTP 404: Not Found')):
            first,_=state.remote_state('drolevar/agy-import')
            second,_=state.remote_state('drolevar/agy-import')
        first['attempted'][FP]={'count':3}
        self.assertNotIn(FP,second['attempted'])
        self.assertNotIn(FP,state.EMPTY['attempted'])

    def test_branch_lookup_failure_cannot_initialize_new_state(self):
        with mock.patch.object(state,'gh',return_value=cp('',1,'HTTP 503: Unavailable')) as gh:
            with self.assertRaises(RuntimeError): state.ensure_state_branch('drolevar/agy-import')
        self.assertEqual(gh.call_count,1)

    def test_failed_pr_lookup_is_not_evidence_of_absent_pr(self):
        with mock.patch.object(state,'gh',return_value=cp('',1,'HTTP 503: Unavailable')):
            with self.assertRaises(RuntimeError): state.open_pr_for_fingerprint('drolevar/agy-import',FP)


if __name__=='__main__': unittest.main()
