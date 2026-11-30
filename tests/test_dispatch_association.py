import copy, json, os, unittest
from unittest import mock
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import check_agy_release as detector
import maintenance_reconcile

FP='1.5.20:abc'; RID='initial-'+FP+'-1-deadbeefcafe'

def cp(stdout='',code=0,stderr=''):
    return type('CP',(),{'stdout':stdout,'stderr':stderr,'returncode':code})()

def runrow(status='queued',conclusion=None,title=None,runid=123):
    return {'databaseId':runid,'status':status,'conclusion':conclusion,'url':'https://example/run/123','createdAt':'2026-11-30T00:00:00Z','displayTitle':title or 'agy-maintenance-reservation:'+RID}

class DispatchAssociationTest(unittest.TestCase):
    def task_state(self):
        state=copy.deepcopy(detector.EMPTY)
        state['tasks'][FP]={'status':'reserved','release':{'tag':'1.5.20','asset_digest':'abc'},'reservation_id':RID}
        state['attempted'][FP]={'count':1}
        return state

    def test_queued_run_is_matched_by_exact_display_title_without_logs(self):
        rows=[runrow('queued'),runrow('queued',title='agy-maintenance-reservation:other',runid=124)]
        def fake_gh(args,check=True):
            if args[:2]==['run','list']:
                self.assertIn('displayTitle',args[-1])
                return cp(json.dumps(rows))
            if args[:2]==['run','view'] and '--log' in args:
                raise AssertionError('queued-run lookup must not require logs')
            raise AssertionError(args)
        with mock.patch.object(detector,'gh',side_effect=fake_gh):
            found=detector.find_reservation_run('drolevar/agy-import',RID)
        self.assertEqual(found['databaseId'],123)

    def test_in_progress_run_is_matched_when_logs_unavailable(self):
        def fake_gh(args,check=True):
            if args[:2]==['run','list']: return cp(json.dumps([runrow('in_progress')]))
            if args[:2]==['run','view'] and '--log' in args: return cp('',1,'run in progress')
            raise AssertionError(args)
        with mock.patch.object(detector,'gh',side_effect=fake_gh):
            found=detector.find_reservation_run('drolevar/agy-import',RID)
        self.assertEqual(found['databaseId'],123)

    def reconcile_dispatch(self,run_rows=None,list_error=False,dispatch_stderr='timeout'):
        state=self.task_state()
        saves=[]
        def fake_gh(args,check=True):
            if args[:2]==['run','list']:
                if list_error: return cp('',1,'temporary API failure')
                return cp(json.dumps(run_rows or []))
            if args[:2]==['run','view'] and '--log' in args: return cp('',1,'log unavailable')
            if args[:2]==['pr','list']: return cp('[]')
            if args[:2]==['pr','view']: return cp(json.dumps({'headRefOid':'n'*40,'number':7,'state':'OPEN'}))
            raise AssertionError(args)
        def save(repo,state,blob,message): saves.append(copy.deepcopy(state))
        with mock.patch.object(detector,'remote_state',return_value=(state,'blob')),mock.patch.object(detector,'save_remote',side_effect=save),mock.patch.object(detector,'gh',side_effect=fake_gh):
            detector.reconcile_dispatch_result('drolevar/agy-import',FP,RID,cp('',1,dispatch_stderr))
        self.assertTrue(saves)
        return saves[-1]['tasks'][FP],saves[-1]

    def test_definite_rejection_without_accepted_run_is_terminal_rejection(self):
        task,state=self.reconcile_dispatch([],False,'HTTP 422: validation failed')
        self.assertEqual(task['status'],'dispatch_rejected')
        self.assertEqual(task['terminal_outcome'],'dispatch_rejected')
        self.assertNotIn(task['status'],{'dispatch_uncertain','reserved','dispatched'})

    def test_uncertain_response_with_queued_run_records_active_association(self):
        task,state=self.reconcile_dispatch([runrow('queued')],False,'i/o timeout')
        self.assertEqual(task['status'],'dispatched')
        self.assertEqual(task['run_id'],123)
        self.assertNotIn('terminal_outcome',task)

    def test_completed_failed_run_found_during_dispatch_recovery_is_terminal_not_pending(self):
        row=runrow('completed','failure')
        task,state=self.reconcile_dispatch([row],False,'i/o timeout')
        self.assertEqual(task['status'],'failed')
        self.assertEqual(task['terminal_outcome'],'agent_failure_no_pr')
        self.assertEqual(task['terminal_run_id'],123)
        self.assertNotEqual(task['status'],'completed_pending_reconcile')

    def test_lookup_failure_is_uncertain_not_failed_or_duplicate_allocatable(self):
        task,state=self.reconcile_dispatch([],True,'i/o timeout')
        self.assertEqual(task['status'],'dispatch_uncertain')
        self.assertEqual(task['terminal_outcome'] if 'terminal_outcome' in task else None,None)
        self.assertIn('dispatch_uncertainty',task)
    def test_delayed_visibility_resolves_without_allocating_new_attempt(self):
        state=self.task_state()
        task=state['tasks'][FP]
        task['status']='dispatch_uncertain'
        task['dispatch_uncertainty']={'reservation_id':RID,'checks':1}
        calls=[]
        def fake_gh(args,check=True):
            if args[:2]==['run','list']:
                calls.append(1)
                return cp(json.dumps([] if len(calls)==1 else [runrow('queued')]))
            if args[:2]==['run','view'] and '--log' in args: return cp('',1,'log unavailable')
            raise AssertionError(args)
        with mock.patch.object(detector,'gh',side_effect=fake_gh):
            first=detector.resolve_uncertain_reservation('drolevar/agy-import',state,FP)
            second=detector.resolve_uncertain_reservation('drolevar/agy-import',state,FP)
        self.assertEqual(first[0],'unresolved')
        self.assertEqual(second[0],'active')
        self.assertEqual(task['status'],'dispatched')
        self.assertEqual(task['run_id'],123)
        self.assertEqual(task['reservation_id'],RID)
        self.assertEqual(state['attempted'][FP]['count'],1)

    def test_lookup_uncertainty_is_bounded_to_explicit_blocked_outcome(self):
        state=self.task_state()
        task=state['tasks'][FP]
        task['status']='dispatch_uncertain'
        task['dispatch_uncertainty']={'reservation_id':RID,'checks':1}
        def fake_gh(args,check=True):
            if args[:2]==['run','list']: return cp('',1,'temporary API failure')
            raise AssertionError(args)
        with mock.patch.object(detector,'gh',side_effect=fake_gh):
            second=detector.resolve_uncertain_reservation('drolevar/agy-import',state,FP)
            third=detector.resolve_uncertain_reservation('drolevar/agy-import',state,FP)
        self.assertEqual(second[0],'unresolved')
        self.assertEqual(third[0],'blocked')
        self.assertEqual(task['status'],'dispatch_blocked')
        self.assertEqual(task['terminal_outcome'],'dispatch_association_lookup_unavailable')
        self.assertEqual(state['blocked'][FP]['reason'],'dispatch_association_lookup_unavailable')
        self.assertEqual(state['attempted'][FP]['count'],1)


class CompletionTitleTest(unittest.TestCase):
    def test_completion_uses_display_title_when_log_is_unusable(self):
        state=copy.deepcopy(detector.EMPTY)
        state['tasks'][FP]={'status':'dispatched','release':{'tag':'1.5.20','asset_digest':'abc'},'reservation_id':RID}
        state['attempted'][FP]={'count':1}
        def fake_gh(args,check=True):
            if args[:2]==['run','view'] and '--log' in args: return cp('',1,'log unavailable')
            if args[:2]==['run','view']: return cp(json.dumps({'databaseId':123,'status':'completed','conclusion':'cancelled','url':'https://example/run'}))
            raise AssertionError(args)
        env={'GH_REPO':'drolevar/agy-import','RUN_ID':'123','RUN_CONCLUSION':'cancelled','RUN_DISPLAY_TITLE':'agy-maintenance-reservation:'+RID}
        with mock.patch.dict(os.environ,env),mock.patch.object(statestore if False else detector,'ensure_state_branch'),mock.patch.object(detector,'remote_state',return_value=(state,'blob')),mock.patch.object(detector,'save_remote') as save,mock.patch.object(detector,'open_pr_for_fingerprint',return_value=None),mock.patch.object(maintenance_reconcile,'gh',side_effect=fake_gh):
            code=maintenance_reconcile.main()
        self.assertEqual(code,0)
        task=save.call_args.args[1]['tasks'][FP]
        self.assertEqual(task['terminal_outcome'],'agent_cancelled_no_pr')

if __name__=='__main__': unittest.main()
