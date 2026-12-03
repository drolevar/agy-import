import copy, json, os, unittest
from unittest import mock
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import maintenance_repair
import check_agy_release as statestore

FP='1.5.20:abc'; HEAD='h'*40

def cp(stdout='',code=0,stderr=''): return type('CP',(),{'stdout':stdout,'stderr':stderr,'returncode':code})()

class RepairRehearsal(unittest.TestCase):
    def fixture(self,attempts=1,head=HEAD,active=None):
        pr={'number':7,'state':'OPEN','isDraft':False,'baseRefName':'main','headRefName':'maintenance/agy-x','headRefOid':head,'headRepository':{'name':'agy-import'},'headRepositoryOwner':{'login':'drolevar'},'body':'agy-maintenance-fingerprint:'+FP}
        release={'tag':'1.5.20','asset_digest':'abc'}
        state=copy.deepcopy(statestore.EMPTY); state['attempted'][FP]={'count':attempts}; state['tasks'][FP]={'status':'in_progress','release':release}
        if active: state['tasks'][FP]['active_repair']=active
        return pr,state

    def run_repair(self,attempts=1,head=HEAD,trigger_head=None,active=None,reason='copilot-review:changes_requested',state=None):
        pr,default_state=self.fixture(attempts,head,active)
        state=state or default_state
        def fake_gh(args,check=True):
            if args[:2]==['pr','view']: return cp(json.dumps(pr))
            if args[0]=='api' and '/reviews?' in args[1]:
                return cp(json.dumps([{'id':99,'commit_id':head,'state':'CHANGES_REQUESTED','user':{'login':maintenance_repair.COPILOT}}]))
            if args[:2]==['run','list']: return cp('[]')
            if args[:2]==['workflow','run']: return cp('')
            raise AssertionError(args)
        env={'GH_REPO':'drolevar/agy-import','PR_NUMBER':'7','REPAIR_REASON':reason,'TRIGGER_HEAD_SHA':trigger_head or head,'TRIGGER_ID':'review-99'}
        with mock.patch.dict(os.environ,env),mock.patch.object(maintenance_repair,'gh',side_effect=fake_gh) as gh,mock.patch.object(statestore,'gh',side_effect=fake_gh),mock.patch.object(statestore,'ensure_state_branch'),mock.patch.object(statestore,'remote_state',return_value=(state,'blob')),mock.patch.object(statestore,'save_remote') as save,mock.patch.object(statestore,'upsert_blocked_issue',return_value='created'):
            code=maintenance_repair.main()
        return code,save,gh,state

    def dispatch_count(self,gh):
        return sum(1 for c in gh.call_args_list if c.args[0][:2]==['workflow','run'])

    def test_review_feedback_reserves_same_pr_repair(self):
        code,save,gh,state=self.run_repair(1)
        self.assertEqual(code,0)
        state=save.call_args.args[1]
        self.assertEqual(state['attempted'][FP]['count'],2)
        self.assertEqual(state['tasks'][FP]['pr_number'],7)
        workflow=[c for c in gh.call_args_list if c.args[0][:2]==['workflow','run']]
        self.assertTrue(workflow)
        self.assertIn('repair_pr=7',workflow[0].args[0])
        self.assertIn('repair_head='+HEAD,workflow[0].args[0])
        values=workflow[0].args[0]
        aw=next(values[i+1] for i,v in enumerate(values[:-1]) if v=='-f' and values[i+1].startswith('aw_context=')).split('=',1)[1]
        self.assertEqual(json.loads(aw),{'item_type':'pull_request','item_number':7,'pr_head_sha':HEAD,'repo':'drolevar/agy-import'})
        self.assertTrue(any(v.startswith('repair_context=reason: copilot-review') for v in values))

    def test_retry_exhaustion_blocks_without_paid_dispatch(self):
        code,save,gh,state=self.run_repair(3)
        self.assertEqual(code,2)
        self.assertFalse(any(c.args[0][:2]==['workflow','run'] for c in gh.call_args_list))

    def test_duplicate_events_for_same_head_allocate_one_repair(self):
        code1,save1,gh1,state=self.run_repair(1)
        self.assertEqual(self.dispatch_count(gh1),1)
        active=state['tasks'][FP]['active_repair']
        code2,save2,gh2,state2=self.run_repair(2,active=active,state=state)
        self.assertEqual(code2,0)
        self.assertEqual(self.dispatch_count(gh2),0)
        self.assertEqual(state2['attempted'][FP]['count'],2)

    def test_superseded_cancelled_run_is_ignored(self):
        old='o'*40; new='n'*40
        code,save,gh,state=self.run_repair(1,head=new,trigger_head=old,reason='check-cancelled')
        self.assertEqual(code,0)
        self.assertEqual(self.dispatch_count(gh),0)
        self.assertFalse(save.called)

    def test_review_while_repair_reserved_is_coalesced_without_dispatch(self):
        active={'head_sha':HEAD,'attempt':2,'triggers':['check-failure:run-1'],'status':'reserved'}
        code,save,gh,state=self.run_repair(2,active=active,reason='copilot-review:changes_requested')
        self.assertEqual(self.dispatch_count(gh),0)
        self.assertIn('review',str(save.call_args.args[1]['tasks'][FP]['active_repair']['triggers']))
        self.assertEqual(state['attempted'][FP]['count'],2)

    def test_new_head_waits_for_existing_reservation_to_finish(self):
        active={'head_sha':'o'*40,'attempt':2,'triggers':['event-old'],'status':'reserved'}
        code,save,gh,state=self.run_repair(2,active=active)
        self.assertEqual(self.dispatch_count(gh),0)
        self.assertEqual(state['attempted'][FP]['count'],2)
        self.assertEqual(state['tasks'][FP]['active_repair']['head_sha'],'o'*40)

    def test_new_repaired_head_after_terminal_completion_allocates_next_attempt(self):
        code,save,gh,state=self.run_repair(2)
        self.assertEqual(self.dispatch_count(gh),1)
        self.assertEqual(state['attempted'][FP]['count'],3)

class TrustedControllerConfigurationTest(unittest.TestCase):
    def test_repair_controller_uses_trusted_main_and_agent_has_activation_guard(self):
        root=Path(__file__).parents[1]
        workflow=(root/'.github/workflows/maintenance-repair.yml').read_text()
        self.assertIn('ref: main',workflow)
        self.assertNotIn('git checkout ${{ github.event.pull_request.head.sha }}',workflow)
        lock=(root/'.github/workflows/agy-maintenance.lock.yml').read_text()
        self.assertIn("if: vars.MAINTENANCE_ENABLED == 'true'",lock)
        source=(root/'.github/workflows/agy-maintenance.md').read_text()
        for token in ('${{ inputs.repair_pr }}','${{ inputs.repair_reason }}','${{ inputs.repair_head }}','${{ inputs.repair_context }}'):
            self.assertIn(token,source)

    def test_repair_dispatch_failure_clears_active_reservation(self):
        def fake_gh(args,check=True):
            pr={'number':7,'state':'OPEN','isDraft':False,'baseRefName':'main','headRefName':'maintenance/agy-x','headRefOid':HEAD,'headRepository':{'name':'agy-import'},'headRepositoryOwner':{'login':'drolevar'},'body':'agy-maintenance-fingerprint:'+FP}
            if args[:2]==['pr','view']: return cp(json.dumps(pr))
            if args[:2]==['run','view'] and '--log-failed' in args: return cp('controlled failing test output')
            if args[:2]==['workflow','run']: return cp('',1,'HTTP 422: validation failed')
            if args[:2]==['run','list']: return cp('[]')
            raise AssertionError(args)
        release={'tag':'1.5.20','asset_digest':'abc'}
        state=copy.deepcopy(statestore.EMPTY); state['attempted'][FP]={'count':1}; state['tasks'][FP]={'status':'in_progress','release':release}
        env={'GH_REPO':'drolevar/agy-import','PR_NUMBER':'7','REPAIR_REASON':'check-failure','TRIGGER_HEAD_SHA':HEAD,'TRIGGER_ID':'run-1'}
        with mock.patch.dict(os.environ,env),mock.patch.object(maintenance_repair,'gh',side_effect=fake_gh),mock.patch.object(statestore,'gh',side_effect=fake_gh),mock.patch.object(statestore,'ensure_state_branch'),mock.patch.object(statestore,'remote_state',side_effect=[(state,'blob'),(state,'blob2')]),mock.patch.object(statestore,'save_remote') as save:
            code=maintenance_repair.main()
        self.assertEqual(code,1)
        final=save.call_args.args[1]['tasks'][FP]
        self.assertNotIn('active_repair',final)
        self.assertEqual(final['status'],'dispatch_rejected')

    def test_repair_uncertain_dispatch_uses_queued_run_title_and_keeps_single_attempt(self):
        release={'tag':'1.5.20','asset_digest':'abc'}
        state=copy.deepcopy(statestore.EMPTY); state['attempted'][FP]={'count':1}; state['tasks'][FP]={'status':'in_progress','release':release}
        pr={'number':7,'state':'OPEN','isDraft':False,'baseRefName':'main','headRefName':'maintenance/agy-x','headRefOid':HEAD,'headRepository':{'name':'agy-import'},'headRepositoryOwner':{'login':'drolevar'},'body':'agy-maintenance-fingerprint:'+FP}
        reservation={}
        def fake_gh(args,check=True):
            if args[:2]==['pr','view']: return cp(json.dumps(pr))
            if args[:2]==['run','view'] and '--log-failed' in args: return cp('controlled failing test output')
            if args[:2]==['workflow','run']:
                for index,arg in enumerate(args):
                    if arg=='-f' and args[index+1].startswith('reservation_id='):
                        reservation['id']=args[index+1].split('=',1)[1]
                return cp('',1,'i/o timeout')
            if args[:2]==['run','list']:
                row={'databaseId':321,'status':'queued','conclusion':None,'url':'https://example/run/321','createdAt':'2026-11-30T00:00:00Z','displayTitle':'agy-maintenance-reservation:'+reservation['id']}
                return cp(json.dumps([row]))
            raise AssertionError(args)
        env={'GH_REPO':'drolevar/agy-import','PR_NUMBER':'7','REPAIR_REASON':'check-failure','TRIGGER_HEAD_SHA':HEAD,'TRIGGER_ID':'run-1'}
        with mock.patch.dict(os.environ,env),mock.patch.object(maintenance_repair,'gh',side_effect=fake_gh),mock.patch.object(statestore,'gh',side_effect=fake_gh),mock.patch.object(statestore,'ensure_state_branch'),mock.patch.object(statestore,'remote_state',side_effect=[(state,'blob'),(state,'blob2')]),mock.patch.object(statestore,'save_remote') as save:
            code=maintenance_repair.main()
        self.assertEqual(code,1)
        final=save.call_args.args[1]['tasks'][FP]
        self.assertEqual(final['status'],'dispatched')
        self.assertEqual(final['run_id'],321)
        self.assertEqual(final['active_repair']['status'],'dispatched')
        self.assertEqual(final['active_repair']['run_id'],321)
        self.assertEqual(save.call_args.args[1]['attempted'][FP]['count'],2)

    def test_repair_uncertain_dispatch_without_visible_run_remains_uncertain_and_active(self):
        release={'tag':'1.5.20','asset_digest':'abc'}
        state=copy.deepcopy(statestore.EMPTY); state['attempted'][FP]={'count':1}; state['tasks'][FP]={'status':'in_progress','release':release}
        pr={'number':7,'state':'OPEN','isDraft':False,'baseRefName':'main','headRefName':'maintenance/agy-x','headRefOid':HEAD,'headRepository':{'name':'agy-import'},'headRepositoryOwner':{'login':'drolevar'},'body':'agy-maintenance-fingerprint:'+FP}
        def fake_gh(args,check=True):
            if args[:2]==['pr','view']: return cp(json.dumps(pr))
            if args[:2]==['run','view'] and '--log-failed' in args: return cp('controlled failing test output')
            if args[:2]==['workflow','run']: return cp('',1,'i/o timeout')
            if args[:2]==['run','list']: return cp('',1,'temporary API failure')
            raise AssertionError(args)
        env={'GH_REPO':'drolevar/agy-import','PR_NUMBER':'7','REPAIR_REASON':'check-failure','TRIGGER_HEAD_SHA':HEAD,'TRIGGER_ID':'run-1'}
        with mock.patch.dict(os.environ,env),mock.patch.object(maintenance_repair,'gh',side_effect=fake_gh),mock.patch.object(statestore,'gh',side_effect=fake_gh),mock.patch.object(statestore,'ensure_state_branch'),mock.patch.object(statestore,'remote_state',side_effect=[(state,'blob'),(state,'blob2')]),mock.patch.object(statestore,'save_remote') as save:
            code=maintenance_repair.main()
        self.assertEqual(code,1)
        final=save.call_args.args[1]['tasks'][FP]
        self.assertEqual(final['status'],'dispatch_uncertain')
        self.assertIn('active_repair',final)
        self.assertEqual(final['active_repair']['status'],'dispatch_uncertain')
        self.assertNotIn('terminal_outcome',final)

if __name__=='__main__': unittest.main()
