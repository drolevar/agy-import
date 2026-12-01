import contextlib, copy, io, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import check_agy_release as detector
import maintenance_repair
import maintenance_reconcile

TAG='1.5.20'; DIGEST='abc'; FP=TAG+':'+DIGEST; HEAD='h'*40; RUN_ID=321

def cp(stdout='',code=0,stderr=''):
    return type('CP',(),{'stdout':stdout,'stderr':stderr,'returncode':code})()

def release_payload():
    return {'tag_name':TAG,'draft':False,'prerelease':False,'published_at':'now','assets':[{'name':'agy_cli_linux_x64.tar.gz','digest':'sha256:'+DIGEST,'browser_download_url':'https://example.invalid/asset'}]}

def release_identity():
    return {'tag':TAG,'version':TAG,'asset_name':'agy_cli_linux_x64.tar.gz','asset_digest':DIGEST,'asset_url':'https://example.invalid/asset','published_at':'now'}

def runrow(reservation_id,status='queued',conclusion=None,runid=RUN_ID):
    return {'databaseId':runid,'status':status,'conclusion':conclusion,'url':'https://example/run/'+str(runid),'createdAt':'2026-11-30T00:00:00Z','displayTitle':'agy-maintenance-reservation:'+reservation_id}

class ControllerWorld:
    def __init__(self,state,pr_state='OPEN',head=HEAD):
        self.state=copy.deepcopy(state)
        self.saves=[]
        self.issue_creates=[]
        self.issue_lists=0
        self.workflow_calls=[]
        self.run_list_calls=0
        self.reservation_ids=[]
        self.run_rows=[]
        self.run_rows_callback=None
        self.workflow_callback=None
        self.strict_blob_precondition=False
        self.blob_conflicts=[]
        self.pr={'number':7,'state':pr_state,'isDraft':False,'baseRefName':'main','headRefName':'maintenance/agy-x','headRefOid':head,'headRepository':{'name':'agy-import'},'headRepositoryOwner':{'login':'drolevar'},'body':'agy-maintenance-fingerprint:'+FP}

    def remote_state(self,repo):
        return copy.deepcopy(self.state),'blob'+str(len(self.saves))

    def save_remote(self,repo,state,blob,message):
        expected='blob'+str(len(self.saves))
        if self.strict_blob_precondition and blob!=expected:
            self.blob_conflicts.append((blob,expected,message))
            return
        self.saves.append((copy.deepcopy(state),message))
        self.state=copy.deepcopy(state)

    def gh(self,args,input_data=None,check=True):
        if args[:2]==['pr','view']:
            return cp(json.dumps(self.pr))
        if args[:2]==['pr','list']:
            rows=[{'number':7,'title':'maintenance','body':'agy-maintenance-fingerprint:'+FP,'headRefName':'maintenance/agy-x'}] if self.pr.get('state')=='OPEN' else []
            return cp(json.dumps(rows))
        if args[:2]==['run','view'] and '--log-failed' in args: return cp('controlled failing test output')
        if args[:2]==['workflow','run']:
            self.workflow_calls.append(list(args))
            for index,arg in enumerate(args):
                if arg=='-f' and args[index+1].startswith('reservation_id='):
                    self.reservation_ids.append(args[index+1].split('=',1)[1])
            if self.workflow_callback: return self.workflow_callback(list(args))
            return cp()
        if args[:2]==['run','list']:
            self.run_list_calls+=1
            rows=self.run_rows_callback() if self.run_rows_callback else self.run_rows
            return cp(json.dumps(rows))
        if args[:2]==['run','view'] and '--log' in args:
            return cp('',1,'log unavailable')
        if args[:2]==['run','view']:
            rid=self.reservation_ids[-1] if self.reservation_ids else ''
            row=(self.run_rows_callback() if self.run_rows_callback else self.run_rows)
            row=(row or [runrow(rid)])[0]
            return cp(json.dumps(row))
        if args[:2]==['issue','list']:
            self.issue_lists+=1
            return cp('[]')
        if args[:2]==['issue','create']:
            self.issue_creates.append(list(args))
            return cp('https://example.invalid/issue/1')
        raise AssertionError('unexpected transport: '+repr(args))

    def dispatch_count(self):
        return len(self.workflow_calls)

def initial_state(attempts=1,status='in_progress'):
    state=copy.deepcopy(detector.EMPTY)
    state['attempted'][FP]={'count':attempts,'last_release':release_identity(),'last_attempt':attempts}
    state['tasks'][FP]={'status':status,'release':release_identity(),'pr_number':7}
    return state

def run_repair(world,reason='check-failure',trigger='event'):
    env={'GH_REPO':'drolevar/agy-import','PR_NUMBER':'7','REPAIR_REASON':reason,'TRIGGER_HEAD_SHA':world.pr['headRefOid'],'TRIGGER_ID':trigger}
    with mock.patch.dict(os.environ,env), \
         mock.patch.object(maintenance_repair,'gh',side_effect=world.gh), \
         mock.patch.object(detector,'gh',side_effect=world.gh), \
         mock.patch.object(detector,'ensure_state_branch'), \
         mock.patch.object(detector,'remote_state',side_effect=world.remote_state), \
         mock.patch.object(detector,'save_remote',side_effect=world.save_remote):
        return maintenance_repair.main()

def run_detector(world,extraargv=()):
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); (root/'compatibility').mkdir()
        (root/'compatibility/certified-builds.json').write_text(json.dumps({'schema_version':1,'builds':[]}))
        oldcwd=os.getcwd(); os.chdir(root)
        out=io.StringIO()
        try:
            argv=['check_agy_release.py','--repository','drolevar/agy-import',*extraargv]
            with mock.patch.object(sys,'argv',argv), \
                 mock.patch.dict(os.environ,{'GH_TOKEN':'token'}), \
                 mock.patch.object(detector.urllib.request,'urlopen',return_value=io.BytesIO(json.dumps([release_payload()]).encode())), \
                 mock.patch.object(detector,'ensure_state_branch') as ensure, \
                 mock.patch.object(detector,'remote_state',side_effect=world.remote_state), \
                 mock.patch.object(detector,'save_remote',side_effect=world.save_remote), \
                 mock.patch.object(detector,'gh',side_effect=world.gh), \
                 contextlib.redirect_stdout(out):
                code=detector.main()
        finally:
            os.chdir(oldcwd)
    return code,out.getvalue(),ensure

class ControllerEntrypointIntegrationTest(unittest.TestCase):
    def test_repair_uncertainty_survives_detector_pr_bookkeeping_and_same_head_event(self):
        world=ControllerWorld(initial_state(attempts=1))
        world.strict_blob_precondition=True
        world.workflow_callback=lambda args: cp('',1,'i/o timeout')
        def delayed_rows():
            return [] if world.run_list_calls==1 else [runrow(world.reservation_ids[-1])]
        world.run_rows_callback=delayed_rows

        first=run_repair(world,trigger='first')
        self.assertEqual(first,1)
        self.assertEqual(world.dispatch_count(),1)
        task=world.state['tasks'][FP]
        self.assertEqual(task['status'],'dispatch_uncertain')
        self.assertEqual(task['active_repair']['status'],'dispatch_uncertain')

        code,out,ensure=run_detector(world)
        self.assertEqual(code,0)
        task=world.state['tasks'][FP]
        self.assertEqual(task['status'],'dispatched')
        self.assertEqual(task['active_repair']['status'],'dispatched')
        self.assertEqual(task['reservation_id'],world.reservation_ids[0])
        self.assertEqual(task['run_id'],RUN_ID)
        self.assertEqual(world.state['attempted'][FP]['count'],2)

        saves_before=len(world.saves)
        second=run_repair(world,trigger='second')
        self.assertEqual(second,0)
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(len(world.reservation_ids),1)
        self.assertEqual(world.state['attempted'][FP]['count'],2)
        self.assertEqual(world.state['tasks'][FP]['reservation_id'],world.reservation_ids[0])
        self.assertEqual(world.blob_conflicts,[])
        self.assertGreaterEqual(len(world.saves),saves_before)

    def test_final_initial_attempt_is_reconciled_before_exhaustion(self):
        state=copy.deepcopy(detector.EMPTY)
        state['attempted'][FP]={'count':2,'last_release':release_identity(),'last_attempt':2}
        world=ControllerWorld(state)
        world.pr['state']='CLOSED'
        world.workflow_callback=lambda args: cp('',1,'i/o timeout')
        def delayed_rows():
            return [] if world.run_list_calls==1 else [runrow(world.reservation_ids[-1])]
        world.run_rows_callback=delayed_rows

        first,out1,ensure1=run_detector(world)
        self.assertEqual(first,1)
        self.assertEqual(world.dispatch_count(),1)
        self.assertEqual(world.state['attempted'][FP]['count'],3)
        self.assertEqual(world.state['tasks'][FP]['status'],'dispatch_uncertain')

        second,out2,ensure2=run_detector(world)
        self.assertEqual(second,0)
        self.assertEqual(world.dispatch_count(),1)
        self.assertNotIn(FP,world.state['blocked'])
        task=world.state['tasks'][FP]
        self.assertEqual(task['status'],'dispatched')
        self.assertEqual(task['run_id'],RUN_ID)
        self.assertEqual(task['reservation_id'],world.reservation_ids[0])
        self.assertEqual(world.state['attempted'][FP]['count'],3)

    def test_nested_uncertain_repair_is_resolved_when_top_level_was_in_progress(self):
        reservation='repair-'+FP+'-2-legacyuncertain'
        state=initial_state(attempts=2,status='in_progress')
        state['tasks'][FP].update({'reservation_id':reservation,'active_repair':{'head_sha':HEAD,'attempt':2,'status':'dispatch_uncertain','triggers':['check-failure:e'],'reservation_id':reservation},'dispatch_uncertainty':{'reservation_id':reservation,'checks':1}})
        world=ControllerWorld(state)
        world.strict_blob_precondition=True
        world.run_rows=[runrow(reservation,'queued')]

        code=run_repair(world)
        self.assertEqual(code,0)
        self.assertEqual(world.dispatch_count(),0)
        task=world.state['tasks'][FP]
        self.assertEqual(task['status'],'dispatched')
        self.assertEqual(task['active_repair']['status'],'dispatched')
        self.assertEqual(task['run_id'],RUN_ID)
        self.assertEqual(task['reservation_id'],reservation)
        self.assertEqual(world.state['attempted'][FP]['count'],2)
        self.assertEqual(world.blob_conflicts,[])

    def test_failed_repair_completion_in_dry_run_has_zero_external_mutations(self):
        reservation='repair-'+FP+'-2-deadbeefcafe'
        state=initial_state(attempts=2,status='dispatch_uncertain')
        state['tasks'][FP].update({'reservation_id':reservation,'active_repair':{'head_sha':HEAD,'attempt':2,'status':'dispatch_uncertain','triggers':['check-failure:e'],'reservation_id':reservation},'dispatch_uncertainty':{'reservation_id':reservation,'checks':1}})
        world=ControllerWorld(state,pr_state='CLOSED')
        world.run_rows=[runrow(reservation,'completed','failure')]
        before_state=copy.deepcopy(world.state)

        code,out,ensure=run_detector(world,extraargv=('--dry-run',))
        self.assertEqual(code,0)
        self.assertIn('repair_failure_no_new_head',out)
        self.assertNotIn('"resolution": "active"',out)
        self.assertEqual(world.issue_creates,[])
        self.assertEqual(world.workflow_calls,[])
        self.assertEqual(world.saves,[])
        ensure.assert_not_called()
        self.assertEqual(world.state['attempted'][FP]['count'],2)
        self.assertEqual(world.state,before_state)

    def test_completion_before_dispatch_response_preserves_repair_terminal_outcome(self):
        world=ControllerWorld(initial_state(attempts=1))
        completion_ran=[]
        def workflow_then_completion(args):
            reservation=world.reservation_ids[-1]
            world.run_rows=[runrow(reservation,'completed','failure')]
            def completion_gh(cargs,check=True):
                if cargs[:2]==['run','view'] and '--json' in cargs:
                    return cp(json.dumps(world.run_rows[0]))
                if cargs[:2]==['pr','view']:
                    return cp(json.dumps(world.pr))
                if cargs[:2]==['issue','list']:
                    return cp('[]')
                if cargs[:2]==['issue','create']:
                    world.issue_creates.append(list(cargs))
                    return cp('https://example.invalid/issue/1')
                raise AssertionError('completion transport '+repr(cargs))
            with mock.patch.object(maintenance_reconcile,'gh',side_effect=completion_gh), \
                 mock.patch.object(detector,'ensure_state_branch'), \
                 mock.patch.object(detector,'remote_state',side_effect=world.remote_state), \
                 mock.patch.object(detector,'save_remote',side_effect=world.save_remote):
                completion_ran.append(maintenance_reconcile.reconcile('drolevar/agy-import',RUN_ID,'failure'))
            return cp('',1,'i/o timeout')
        world.workflow_callback=workflow_then_completion

        code=run_repair(world)
        self.assertEqual(code,1)
        self.assertEqual(completion_ran,[0])
        task=world.state['tasks'][FP]
        self.assertEqual(task['status'],'repair_failed')
        self.assertEqual(task['terminal_outcome'],'repair_failure_no_new_head')
        self.assertEqual(task['terminal_run_id'],RUN_ID)
        self.assertNotIn('active_repair',task)
        self.assertEqual(len(world.saves),2)
        self.assertEqual(len(world.issue_creates),1)
        self.assertEqual(world.state['attempted'][FP]['count'],2)

if __name__=='__main__': unittest.main()
