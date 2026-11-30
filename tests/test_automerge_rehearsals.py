import contextlib, io, json, os, unittest
from unittest import mock
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import maintenance_automerge as automerge

HEAD='h'*40; BASE='b'*40; COPILOT='copilot-pull-request-reviewer[bot]'

def cp(stdout='',code=0):
    return type('CP',(),{'stdout':stdout,'stderr':'','returncode':code})()

class AutomergeRehearsal(unittest.TestCase):
    def run_case(self,reviews,checks):
        pr={'id':'PR_id','number':7,'state':'OPEN','isDraft':False,'baseRefName':'main','headRefName':'maintenance/agy-1-5-20','headRefOid':HEAD,'headRepository':{'name':'agy-import'},'headRepositoryOwner':{'login':'drolevar'},'statusCheckRollup':checks}
        def fake_gh(args,check=True):
            if args[:2]==['pr','view']: return cp(json.dumps(pr))
            if args[:2]==['api','repos/drolevar/agy-import/pulls/7/reviews']: return cp(json.dumps(reviews))
            if args[:2]==['api','graphql']: return cp('{"data":{"enablePullRequestAutoMerge":{}}}')
            raise AssertionError(args)
        env={'GH_REPO':'drolevar/agy-import','PR_NUMBER':'7','TRUSTED_POLICY':'/tmp/policy','PR_BASE':BASE}
        out=io.StringIO()
        with mock.patch.dict(os.environ,env,clear=False),mock.patch.object(automerge,'gh',side_effect=fake_gh) as gh,mock.patch.object(automerge.subprocess,'run',return_value=cp()) as run,contextlib.redirect_stdout(out):
            code=automerge.main()
        return code,out.getvalue(),gh,run

    def test_exact_current_approval_and_checks_enable_sha_guarded_merge(self):
        reviews=[{'commit_id':HEAD,'state':'APPROVED','user':{'login':COPILOT}}]
        checks=[{'name':'maintenance-gate','conclusion':'SUCCESS'},{'name':'test','conclusion':'SUCCESS'}]
        code,out,gh,run=self.run_case(reviews,checks)
        self.assertEqual(code,0)
        self.assertTrue(any(call.args[0][:2]==['api','graphql'] for call in gh.call_args_list))

    def test_stale_approval_does_not_count(self):
        reviews=[{'commit_id':'old','state':'APPROVED','user':{'login':COPILOT}}]
        checks=[{'name':'maintenance-gate','conclusion':'SUCCESS'},{'name':'test','conclusion':'SUCCESS'}]
        code,out,gh,run=self.run_case(reviews,checks)
        self.assertIn('"copilot_current_approval": false',out)
        self.assertFalse(any(call.args[0][:2]==['api','graphql'] for call in gh.call_args_list))

    def test_missing_required_check_blocks(self):
        reviews=[{'commit_id':HEAD,'state':'APPROVED','user':{'login':COPILOT}}]
        checks=[{'name':'maintenance-gate','conclusion':'SUCCESS'}]
        code,out,gh,run=self.run_case(reviews,checks)
        self.assertIn('test',out)
        self.assertFalse(any(call.args[0][:2]==['api','graphql'] for call in gh.call_args_list))

    def test_current_changes_requested_blocks(self):
        reviews=[{'commit_id':HEAD,'state':'CHANGES_REQUESTED','user':{'login':COPILOT}},{'commit_id':HEAD,'state':'APPROVED','user':{'login':COPILOT}}]
        checks=[{'name':'maintenance-gate','conclusion':'SUCCESS'},{'name':'test','conclusion':'SUCCESS'}]
        code,out,gh,run=self.run_case(reviews,checks)
        self.assertIn('"current_changes_requested": 1',out)
        self.assertFalse(any(call.args[0][:2]==['api','graphql'] for call in gh.call_args_list))

if __name__=='__main__': unittest.main()
