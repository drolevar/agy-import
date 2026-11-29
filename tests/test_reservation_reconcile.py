import copy, json, os, unittest
from unittest import mock
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import check_agy_release as statestore
import maintenance_reconcile

FP='1.5.20:abc'; RID='reservation-1'; HEAD='h'*40

def cp(stdout='',code=0): return type('CP',(),{'stdout':stdout,'stderr':'','returncode':code})()

class ReservationReconcileTest(unittest.TestCase):
    def state(self,repair=False):
        state=copy.deepcopy(statestore.EMPTY); release={'tag':'1.5.20','asset_digest':'abc'}
        state['attempted'][FP]={'count':1}
        task={'status':'reserved','release':release,'reservation_id':RID,'run_id':123}
        if repair: task['reservation_id']='initial-'+RID; task['active_repair']={'head_sha':HEAD,'attempt':1,'status':'reserved','triggers':['event-1'],'reservation_id':RID,'run_id':123}; task['pr_number']=7
        state['tasks'][FP]=task
        return state

    def run_reconcile(self,state,conclusion='failure',runlog=None,pr=None):
        runlog=runlog or f'Inputs\n  fingerprint: {FP}\n  reservation_id: {RID}\n'
        def fake_gh(args,check=True):
            if args[:2]==['run','view'] and '--log' in args: return cp(runlog)
            if args[:2]==['run','view']: return cp(json.dumps({'databaseId':123,'status':'completed','conclusion':conclusion,'url':'https://example/run'}))
            if args[:2]==['pr','view']: return cp(json.dumps(pr or {'headRefOid':'n'*40,'number':7,'state':'OPEN'}))
            raise AssertionError(args)
        env={'GH_REPO':'drolevar/agy-import','RUN_ID':'123','RUN_CONCLUSION':conclusion}
        with mock.patch.dict(os.environ,env),mock.patch.object(statestore,'ensure_state_branch'),mock.patch.object(statestore,'remote_state',return_value=(state,'blob')),mock.patch.object(statestore,'save_remote') as save,mock.patch.object(statestore,'open_pr_for_fingerprint',return_value=None),mock.patch.object(statestore,'upsert_blocked_issue',return_value='created'),mock.patch.object(maintenance_reconcile,'gh',side_effect=fake_gh):
            code=maintenance_reconcile.main()
        return code,save,state

    def test_agent_failure_before_pr_creation_marks_terminal_not_active(self):
        state=self.state()
        code,save,newstate=self.run_reconcile(state,'failure')
        self.assertEqual(code,0)
        task=save.call_args.args[1]['tasks'][FP]
        self.assertEqual(task['status'],'failed')
        self.assertEqual(task['terminal_outcome'],'agent_failure_no_pr')
        self.assertNotIn(task['status'],{'reserved','dispatched','running'})

    def test_duplicate_completion_delivery_is_noop(self):
        state=self.state(); state['tasks'][FP].update({'status':'failed','terminal_outcome':'agent_failure_no_pr','terminal_run_id':123})
        code,save,newstate=self.run_reconcile(state,'failure')
        self.assertEqual(code,0)
        save.assert_not_called()

    def test_repair_failure_without_new_head_blocks_once_and_clears_active(self):
        state=self.state(repair=True)
        pr={'headRefOid':HEAD,'number':7,'state':'OPEN'}
        code,save,newstate=self.run_reconcile(state,'failure',pr=pr)
        self.assertEqual(code,0)
        final=save.call_args.args[1]
        task=final['tasks'][FP]
        self.assertNotIn('active_repair',task)
        self.assertEqual(task['terminal_outcome'],'repair_failure_no_new_head')
        self.assertIn(FP,final['blocked'])

    def test_successful_repair_with_new_head_completes_reservation(self):
        state=self.state(repair=True)
        code,save,newstate=self.run_reconcile(state,'success',pr={'headRefOid':'n'*40,'number':7,'state':'OPEN'})
        self.assertEqual(code,0)
        task=save.call_args.args[1]['tasks'][FP]
        self.assertNotIn('active_repair',task)
        self.assertEqual(task['status'],'in_progress')
        self.assertEqual(task['terminal_outcome'],'repair_completed_new_head')

    def test_initial_success_without_pr_is_no_output_terminal(self):
        state=self.state()
        code,save,newstate=self.run_reconcile(state,'success')
        self.assertEqual(code,0)
        task=save.call_args.args[1]['tasks'][FP]
        self.assertEqual(task['status'],'no_output')
        self.assertEqual(task['terminal_outcome'],'agent_success_no_pr')

if __name__=='__main__': unittest.main()
