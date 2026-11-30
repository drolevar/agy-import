import contextlib, copy, io, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import check_agy_release as detector

TAG='1.5.20'
DIGEST='7a29d559fed896471a846e067023eee84e4bed60654f1dd0c9e00f70671565eb'

def release_payload():
    return {'tag_name':TAG,'draft':False,'prerelease':False,'published_at':'now','assets':[{'name':'agy_cli_linux_x64.tar.gz','digest':'sha256:'+DIGEST,'browser_download_url':'https://example.invalid/asset'}]}

def cp():
    return type('CP',(),{'returncode':0,'stdout':'','stderr':''})()

class DetectorRehearsal(unittest.TestCase):
    def run_detector(self,state,certified=False,pr=None,extraargv=()):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); (root/'compatibility').mkdir()
            builds=[{'version':TAG,'archive_sha256':DIGEST}] if certified else []
            (root/'compatibility/certified-builds.json').write_text(json.dumps({'schema_version':1,'builds':builds}))
            oldcwd=os.getcwd(); os.chdir(root)
            argv=['check_agy_release.py','--repository','drolevar/agy-import',*extraargv]
            out=io.StringIO()
            try:
                with mock.patch.object(sys,'argv',argv), \
                     mock.patch.dict(os.environ,{'GH_TOKEN':'token'}), \
                     mock.patch.object(detector.urllib.request,'urlopen',return_value=io.BytesIO(json.dumps([release_payload()]).encode())), \
                     mock.patch.object(detector,'ensure_state_branch'), \
                     mock.patch.object(detector,'remote_state',return_value=(state,'blob')), \
                     mock.patch.object(detector,'save_remote') as save, \
                     mock.patch.object(detector,'open_pr_for_fingerprint',return_value=pr), \
                     mock.patch.object(detector,'upsert_blocked_issue',return_value='created'), \
                     mock.patch.object(detector,'gh',return_value=cp()) as gh, \
                     contextlib.redirect_stdout(out):
                    code=detector.main()
            finally:
                os.chdir(oldcwd)
            return code,out.getvalue(),save,gh

    def test_unchanged_upstream_no_dispatch(self):
        code,out,save,gh=self.run_detector(copy.deepcopy(detector.EMPTY),certified=True)
        self.assertEqual(code,0); self.assertIn('already certified',out); gh.assert_not_called()

    def test_new_exact_build_reserves_one_task_before_dispatch(self):
        code,out,save,gh=self.run_detector({**copy.deepcopy(detector.EMPTY),'tasks':{},'attempted':{},'observed':{},'certified':{},'published':{},'blocked':{}})
        self.assertEqual(code,0); self.assertIn('"action": "dispatch"',out)
        self.assertEqual(save.call_count,1)
        state=save.call_args.args[1]
        fingerprint=TAG+':'+DIGEST
        self.assertEqual(state['attempted'][fingerprint]['count'],1)
        self.assertEqual(state['tasks'][fingerprint]['status'],'reserved')
        self.assertTrue(any('workflow' in str(call.args[0]) for call in gh.call_args_list))

    def test_repeated_delivery_with_active_pr_no_duplicate_paid_work(self):
        fp=TAG+':'+DIGEST
        state={**copy.deepcopy(detector.EMPTY),'attempted':{fp:{'count':1}},'tasks':{fp:{'status':'reserved','release':release_payload()}}}
        code,out,save,gh=self.run_detector(state,pr={'number':9,'title':'x','body':'agy-maintenance-fingerprint:'+fp,'headRefName':'agent/generated'})
        self.assertEqual(code,0); self.assertIn('active maintenance PR exists',out)
        self.assertFalse(any('workflow' in str(call.args[0]) for call in gh.call_args_list))

    def test_retry_exhaustion_blocks_once(self):
        fp=TAG+':'+DIGEST
        identity={'tag':TAG,'version':TAG,'asset_digest':DIGEST}
        state={**copy.deepcopy(detector.EMPTY),'attempted':{fp:{'count':3}},'tasks':{fp:{'status':'failed','release':identity,'terminal_outcome':'agent_failure_no_pr'}}}
        code,out,save,gh=self.run_detector(state)
        self.assertEqual(code,2); self.assertIn('retry budget exhausted',out)
        self.assertFalse(any('workflow' in str(call.args[0]) for call in gh.call_args_list))

    def test_reserved_task_without_pr_suppresses_duplicate_dispatch(self):
        fp=TAG+':'+DIGEST
        identity={'tag':TAG,'version':TAG,'asset_digest':DIGEST}
        state={**copy.deepcopy(detector.EMPTY),'attempted':{fp:{'count':1}},'tasks':{fp:{'status':'reserved','release':identity}}}
        code,out,save,gh=self.run_detector(state)
        self.assertEqual(code,0)
        self.assertIn('active maintenance reservation exists',out)
        self.assertFalse(any('workflow' in str(call.args[0]) for call in gh.call_args_list))

    def test_dispatch_failure_transitions_reservation_out_of_active(self):
        fp=TAG+':'+DIGEST
        state=copy.deepcopy(detector.EMPTY)
        failing=type('CP',(),{'returncode':1,'stdout':'','stderr':'HTTP 422 invalid dispatch'})()
        def fail_dispatch(args, input_data=None, check=True):
            if args[:2]==['workflow','run']: return failing
            return cp()
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); (root/'compatibility').mkdir(); (root/'compatibility/certified-builds.json').write_text(json.dumps({'schema_version':1,'builds':[]}))
            oldcwd=os.getcwd(); os.chdir(root)
            try:
                with mock.patch.object(sys,'argv',['check_agy_release.py','--repository','drolevar/agy-import']), mock.patch.dict(os.environ,{'GH_TOKEN':'token'}), mock.patch.object(detector.urllib.request,'urlopen',return_value=io.BytesIO(json.dumps([release_payload()]).encode())), mock.patch.object(detector,'ensure_state_branch'), mock.patch.object(detector,'remote_state',side_effect=[(state,'blob'),(state,'blob2')]), mock.patch.object(detector,'save_remote') as save2, mock.patch.object(detector,'open_pr_for_fingerprint',return_value=None), mock.patch.object(detector,'gh',side_effect=fail_dispatch), contextlib.redirect_stdout(io.StringIO()):
                    code=detector.main()
            finally: os.chdir(oldcwd)
        self.assertEqual(code,1)
        final=save2.call_args.args[1]
        self.assertNotIn(final['tasks'][fp]['status'],{'reserved','dispatched','running'})
        self.assertIn(final['tasks'][fp]['terminal_outcome'],{'dispatch_rejected'})

    def test_uncertain_dispatch_is_resolved_without_allocating_duplicate_attempt(self):
        fp=TAG+':'+DIGEST
        identity={'tag':TAG,'version':TAG,'asset_digest':DIGEST}
        state={**copy.deepcopy(detector.EMPTY),'attempted':{fp:{'count':1}},'tasks':{fp:{'status':'dispatch_uncertain','release':identity,'reservation_id':'initial-'+fp+'-1-test','dispatch_uncertainty':{'reservation_id':'initial-'+fp+'-1-test','checks':1}}}}
        code,out,save,gh=self.run_detector(state)
        self.assertEqual(code,0)
        self.assertIn('dispatch uncertainty',out)
        self.assertFalse(any(call.args and call.args[0][:2]==['workflow','run'] for call in gh.call_args_list))
        final=save.call_args.args[1]
        self.assertEqual(final['attempted'][fp]['count'],1)
        self.assertEqual(final['tasks'][fp]['status'],'dispatch_uncertain')

if __name__=='__main__': unittest.main()
