import copy, json, os, unittest
from unittest import mock
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import maintenance_repair
import check_agy_release as statestore

FP='1.5.20:abc'; HEAD='h'*40

def cp(stdout='',code=0): return type('CP',(),{'stdout':stdout,'stderr':'','returncode':code})()

class RepairRehearsal(unittest.TestCase):
    def run_repair(self,attempts):
        pr={'number':7,'state':'OPEN','isDraft':False,'baseRefName':'main','headRefName':'maintenance/agy-x','headRefOid':HEAD,'headRepository':{'name':'agy-import'},'headRepositoryOwner':{'login':'drolevar'},'body':'agy-maintenance-fingerprint:'+FP}
        release={'tag':'1.5.20','asset_digest':'abc'}
        state=copy.deepcopy(statestore.EMPTY); state['attempted'][FP]={'count':attempts}; state['tasks'][FP]={'status':'in_progress','release':release}
        def fake_gh(args,check=True):
            if args[:2]==['pr','view']: return cp(json.dumps(pr))
            if args[:2]==['workflow','run']: return cp('')
            raise AssertionError(args)
        env={'GH_REPO':'drolevar/agy-import','PR_NUMBER':'7','REPAIR_REASON':'copilot-review:changes_requested'}
        with mock.patch.dict(os.environ,env),mock.patch.object(maintenance_repair,'gh',side_effect=fake_gh) as gh,mock.patch.object(statestore,'ensure_state_branch'),mock.patch.object(statestore,'remote_state',return_value=(state,'blob')),mock.patch.object(statestore,'save_remote') as save,mock.patch.object(statestore,'upsert_blocked_issue',return_value='created'):
            code=maintenance_repair.main()
        return code,save,gh

    def test_review_feedback_reserves_same_pr_repair(self):
        code,save,gh=self.run_repair(1)
        self.assertEqual(code,0)
        state=save.call_args.args[1]
        self.assertEqual(state['attempted'][FP]['count'],2)
        self.assertEqual(state['tasks'][FP]['pr_number'],7)
        workflow=[c for c in gh.call_args_list if c.args[0][:2]==['workflow','run']]
        self.assertTrue(workflow)
        self.assertIn('repair_pr=7',workflow[0].args[0])

    def test_retry_exhaustion_blocks_without_paid_dispatch(self):
        code,save,gh=self.run_repair(3)
        self.assertEqual(code,2)
        self.assertFalse(any(c.args[0][:2]==['workflow','run'] for c in gh.call_args_list))

if __name__=='__main__': unittest.main()
