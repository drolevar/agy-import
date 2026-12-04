"""Finite heartbeat sequences across durable state and real shared allocators."""
import base64
import contextlib
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT=Path(__file__).parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import check_agy_release as state_store
import maintenance_pipeline as pipeline
import maintenance_repair as repair

REPO='drolevar/agy-import'
MAIN='a'*40
HEAD21='b'*40
HEAD22='c'*40
MERGE='d'*40


def cp(stdout='',code=0,stderr=''):
    return type('Completed',(),{'stdout':stdout,'returncode':code,'stderr':stderr})()


def identity(patch):
    tag=f'1.5.{patch}'
    return {'tag':tag,'version':tag,'asset_name':pipeline.ASSET,
        'asset_digest':f'{patch:064x}',
        'asset_url':f'https://github.com/{pipeline.UPSTREAM}/releases/download/{tag}/{pipeline.ASSET}',
        'published_at':f'2026-12-03T{patch % 24:02}:00:00Z'}


def fp(patch):
    return pipeline.fingerprint(identity(patch))


def build(patch):
    item=identity(patch)
    return {'release_tag':item['tag'],'version':item['version'],
        'archive_sha256':item['asset_digest'],'effective_binary_sha256':f'{patch+100:064x}',
        'os':'linux','arch':'amd64','status':'certified'}


def intent(version='0.1.2',patches=(18,20,21)):
    return {'schema_version':1,'publish':True,'helper_version':version,
        'supported_agy_builds':[f'1.5.{p}' for p in patches],
        'notes':f'docs/release-notes/v{version}.md'}


def pr(number,patch,head):
    return {'id':f'PR_{number}','number':number,'state':'OPEN','isDraft':False,
        'baseRefName':'main','baseRefOid':MAIN,'headRefName':f'maintenance/agy-1.5.{patch}',
        'headRefOid':head,'headRepositoryOwner':{'login':'drolevar'},
        'headRepository':{'name':'agy-import'},'body':'agy-maintenance-fingerprint:'+fp(patch),
        'mergeStateStatus':'CLEAN','mergeable':'MERGEABLE','mergeCommit':None,
        'statusCheckRollup':[{'name':'maintenance-gate','conclusion':'SUCCESS'},
                            {'name':'test','conclusion':'SUCCESS'}]}


class World:
    def __init__(self):
        self.state=state_store.empty_state()
        for patch,count,status in ((18,3,'in_progress'),(19,2,'no_output'),
                                  (20,2,'no_output'),(21,1,'in_progress'),(22,1,'in_progress')):
            self.state['observed'][fp(patch)]=identity(patch)
            self.state['attempted'][fp(patch)]={'count':count,'last_release':identity(patch)}
            self.state['tasks'][fp(patch)]={'status':status,'release':identity(patch)}
        for patch in (18,20):
            self.state['published'][fp(patch)]={'helper_version':'0.1.1',
                'helper_tag':'helper/v0.1.1','commit_sha':MAIN,'agy_build':build(patch)}
        self.state['tasks'][fp(21)]['pr_number']=18
        self.state['tasks'][fp(22)]['pr_number']=19
        self.prs={18:pr(18,21,HEAD21),19:pr(19,22,HEAD22)}
        self.snapshots={number:{'head':item['headRefOid'],'main':MAIN,'behind':False,
            'protected_base_differences':[],
            'intent':intent(patches=(18,20,21 if number==18 else 22)),
            'main_intent':intent('0.1.1',(18,20)),
            'builds':[build(p) for p in (18,20,21 if number==18 else 22)],
            'main_builds':[build(18),build(20)]} for number,item in self.prs.items()}
        self.reviews={18:[],19:[]}
        self.threads=[]
        self.run_rows=[]
        self.failed_runs={}
        self.mutations=[]
        self.saves=[]
        self.merge_calls=[]
        self.publication_result={'status':'waiting'}
        self.publication_calls=[]
        self.update_callback=None
        self.update_result=cp('{"message":"Updating pull request branch."}')
        self.candidate_evidence=mock.Mock(return_value={
            'run_id':10,'artifact_id':20,'head':HEAD21,'commit':MERGE,
            'helper_version':'0.1.2','run_attempt':1,'digest':'sha256:'+'f'*64})
        self.issues=[]
        self.reject_save=False

    def remote_state(self,repo):
        return copy.deepcopy(self.state),'blob-'+str(len(self.saves))

    def save_remote(self,repo,state,blob,message):
        if self.reject_save or blob!='blob-'+str(len(self.saves)):
            raise state_store.StateConflict('concurrent controller wrote state')
        self.state=copy.deepcopy(state)
        self.saves.append((copy.deepcopy(state),message))
        return 'blob-'+str(len(self.saves))

    def upstream(self):
        releases=[]
        for patch in (23,22,21,20,19,18):
            item=identity(patch)
            releases.append({'tag_name':item['tag'],'published_at':item['published_at'],
                'draft':False,'prerelease':False,'assets':[{'name':item['asset_name'],
                'digest':'sha256:'+item['asset_digest'],'browser_download_url':item['asset_url']}]})
        return releases

    def rest_prs(self):
        return [{'number':p['number'],'state':'open','draft':p['isDraft'],'body':p['body'],
            'base':{'ref':p['baseRefName']},'head':{'ref':p['headRefName'],
            'repo':{'full_name':REPO}}} for p in self.prs.values() if p['state']=='OPEN']

    def pages(self,endpoint):
        if endpoint==f'repos/{pipeline.UPSTREAM}/releases?per_page=100': return self.upstream()
        if endpoint==f'repos/{REPO}/pulls?state=open&per_page=100': return self.rest_prs()
        for number in self.prs:
            if endpoint==f'repos/{REPO}/pulls/{number}/reviews?per_page=100':
                return copy.deepcopy(self.reviews[number])
        raise AssertionError('unexpected paginated read: '+endpoint)

    def gh(self,args,input_data=None,check=True):
        if args[:2]==['pr','view']:
            return cp(json.dumps(self.prs[int(args[2])]))
        if args[:2]==['pr','list']:
            return cp(json.dumps([p for p in self.prs.values() if p['state']=='OPEN']))
        if args[:2]==['run','list']:
            return cp(json.dumps(self.run_rows))
        if args[:2]==['run','view'] and '--log-failed' in args:
            return cp('trusted failing workflow diagnostic')
        if args[:2]==['run','view'] and '--log' in args:
            return cp('',1,'logs unavailable')
        if args[:2]==['workflow','run']:
            self.mutations.append(list(args))
            reservation=next(a.split('=',1)[1] for a in args if a.startswith('reservation_id='))
            self.run_rows=[{'databaseId':900,'status':'queued','conclusion':None,
                'displayTitle':state_store.reservation_run_title(reservation),
                'url':'https://github.com/drolevar/agy-import/actions/runs/900'}]
            return cp()
        if args[:2]==['api','graphql']:
            return cp(json.dumps({'data':{'repository':{'pullRequest':{'reviewThreads':{
                'nodes':copy.deepcopy(self.threads),'pageInfo':{'hasNextPage':False}}}}}}))
        if args[0]=='api':
            endpoint=args[1]
            for number in self.prs:
                if endpoint==f'repos/{REPO}/issues/{number}/comments':
                    self.mutations.append(list(args)); return cp('{"id":101}')
                if endpoint==f'repos/{REPO}/pulls/{number}/reviews?per_page=100':
                    return cp(json.dumps(self.reviews[number]))
                if endpoint==f'repos/{REPO}/pulls/{number}/update-branch':
                    self.mutations.append(list(args))
                    if self.update_callback: self.update_callback(number)
                    return self.update_result
                if endpoint==f'repos/{REPO}/pulls/{number}/copilot-code-review':
                    self.mutations.append(list(args)); return cp('{}')
            if endpoint.startswith(f'repos/{REPO}/actions/runs/'):
                return cp(json.dumps(self.failed_runs[int(endpoint.rsplit('/',1)[1])]))
            if endpoint==f'repos/{REPO}/contents/release/intent.json?ref={MERGE}':
                return cp(json.dumps({'content':base64.b64encode(json.dumps(self.snapshots[18]['intent']).encode()).decode()}))
        if args[:2]==['issue','list']:
            needle=args[args.index('--search')+1]
            return cp(json.dumps([issue for issue in self.issues if needle in issue['body']]))
        if args[:2]==['issue','create']:
            self.mutations.append(list(args))
            number=100+len(self.issues)
            self.issues.append({'number':number,'body':args[args.index('--body')+1]})
            return cp(f'https://github.com/drolevar/agy-import/issues/{number}')
        raise AssertionError('unexpected transport: '+repr(args))

    def advance(self,*args,**kwargs):
        self.publication_calls.append((args,kwargs))
        return copy.deepcopy(self.publication_result)

    def merge(self,*args):
        self.merge_calls.append(args); return 0

    def review(self,state='COMMENTED',findings=False):
        self.reviews[18]=[{'id':88,'commit_id':self.prs[18]['headRefOid'],'state':state,
            'submitted_at':'2026-12-03T12:00:00Z','user':{'login':repair.COPILOT},'body':'No open issues' if not findings else 'One finding'}]
        self.threads=[{'isResolved':False,'isOutdated':False,'comments':{
            'pageInfo':{'hasNextPage':False},'nodes':[{'body':'Fix the runtime version.',
            'author':{'login':repair.COPILOT_GRAPHQL},'pullRequestReview':{'databaseId':88}}]}}] if findings else []

    def adopt(self):
        pipeline.admit(self.state,pipeline.release_identities(self.upstream()),self.rest_prs(),REPO)

    def tick(self,dry_run=False,controller=pipeline.tick):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ,{'AUTO_RELEASE_ENABLED':'true','MAINTENANCE_ENABLED':'true'}))
            stack.enter_context(mock.patch.object(state_store,'ensure_state_branch'))
            stack.enter_context(mock.patch.object(state_store,'remote_state',side_effect=self.remote_state))
            stack.enter_context(mock.patch.object(state_store,'save_remote',side_effect=self.save_remote))
            stack.enter_context(mock.patch.object(state_store,'gh',side_effect=self.gh))
            stack.enter_context(mock.patch.object(pipeline,'api_pages',side_effect=self.pages))
            stack.enter_context(mock.patch.object(pipeline,'git_snapshot',side_effect=lambda n,h:copy.deepcopy(self.snapshots[n])))
            stack.enter_context(mock.patch.object(pipeline,'candidate_review_evidence',self.candidate_evidence))
            stack.enter_context(mock.patch.object(pipeline,'guarded_merge',side_effect=self.merge))
            stack.enter_context(mock.patch.object(pipeline.publication,'advance',side_effect=self.advance))
            return controller(REPO,dry_run=dry_run)


class HeartbeatSequenceTest(unittest.TestCase):
    def test_generated_pr_without_review_advances_through_exact_squash_to_publication(self):
        w = World()
        w.adopt()
        before = copy.deepcopy(w.state['attempted'])
        tree = 'f'*40
        with mock.patch.object(pipeline.test_first, 'matching_tree', return_value=tree), \
             mock.patch.object(pipeline.publication, 'api', side_effect=[
                 {'parents':[{'sha':MAIN},{'sha':HEAD21}]},
                 {'parents':[{'sha':MAIN}], 'tree':{'sha':'0'*40}},
                 {'parents':[{'sha':MAIN}], 'tree':{'sha':tree}}]):
            result = w.tick()
            self.assertEqual(result['status'], 'generated_merge_reconciled')
            self.assertEqual(w.merge_calls[0][2]['generated_tree'], tree)
            w.prs[18].update(state='MERGED', mergeCommit={'oid':MERGE})
            with self.assertRaisesRegex(RuntimeError, 'publication refused'):
                w.tick()
            self.assertFalse(w.publication_calls)
            self.assertEqual(w.tick()['status'], 'publication_pending')
        self.assertEqual(w.publication_calls[0][0][1:3], (fp(21), MERGE))
        self.assertEqual(w.mutations, [])
        self.assertEqual(w.state['attempted'], before)

    def test_incompatible_new_base_refreshes_generated_pr_before_any_repair(self):
        w = World()
        w.adopt()
        w.prs[18]['headRefName'] = pipeline.test_first.branch_name(fp(21))
        w.state['tasks'][fp(21)]['probes'] = {'old-base':[]}
        w.snapshots[18].update(behind=True, protected_base_differences=['scripts/maintenance_pipeline.py'])
        with mock.patch.object(pipeline, 'git', return_value=cp('old-base')), \
             mock.patch.object(pipeline.test_first, 'matching_tree', return_value='f'*40), \
             mock.patch.object(pipeline.test_first, 'ensure_probe', return_value={'status':'incompatible'}), \
             mock.patch.object(repair, 'dispatch_repair') as paid:
            self.assertEqual(w.tick()['status'], 'infrastructure_refresh_requested')
            paid.assert_not_called()
        self.assertEqual(len(w.mutations),1)
        self.assertIn('expected_head_sha='+HEAD21,w.mutations[0])

    def test_existing_probe_inconclusive_never_dispatches_initial_agent(self):
        w = World()
        w.prs.pop(18)
        del w.state['tasks'][fp(21)]['pr_number']
        before = copy.deepcopy(w.state['attempted'])
        with mock.patch.object(pipeline.test_first, 'main_sha', return_value=MAIN), \
             mock.patch.object(pipeline.test_first, 'ensure_probe', return_value={'status':'preflight_inconclusive'}):
            self.assertEqual(w.tick()['status'], 'preflight_inconclusive')
        self.assertEqual(w.state['attempted'], before)
        self.assertEqual(w.mutations, [])

    def test_only_confirmed_failure_supplies_probe_evidence_to_agent(self):
        w = World()
        w.prs.pop(18)
        del w.state['tasks'][fp(21)]['pr_number']
        with mock.patch.object(pipeline.test_first, 'main_sha', return_value=MAIN), \
             mock.patch.object(pipeline.test_first, 'ensure_probe', return_value={
                 'status':'incompatible','failure':'exact retry failed', 'run_id':123}):
            self.assertEqual(w.tick()['status'], 'initial_reconciled')
        self.assertEqual(len(w.mutations), 1)
        self.assertIn('agy-maintenance.lock.yml', w.mutations[0])
        self.assertIn('/actions/runs/123', next(i for i in w.mutations[0] if i.startswith('repair_context=')))


    def test_legacy_adoption_preserves_budgets_published_and_historical_tasks(self):
        world=World(); before=copy.deepcopy(world.state)
        world.review()
        result=world.tick()
        self.assertEqual(result['status'],'awaiting_approval')
        self.assertEqual(world.state['attempted'],before['attempted'])
        self.assertEqual(world.state['published'],before['published'])
        for patch in (18,19,20):
            self.assertEqual(world.state['tasks'][fp(patch)],before['tasks'][fp(patch)])
        self.assertEqual(world.state['pipeline']['queue'],[fp(21),fp(22),fp(23)])
        self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(21))
        self.assertEqual(world.mutations,[])

    def test_all_adopted_branches_cross_protected_base_before_first_merge(self):
        world=World(); world.review('APPROVED')
        for snap in world.snapshots.values():
            snap.update({'behind':True,'protected_base_differences':['.github/workflows/maintenance-pipeline.yml']})
        def updated(number):
            world.snapshots[number].update({'behind':False,'protected_base_differences':[]})
        world.update_callback=updated
        first=world.tick(); second=world.tick(); third=world.tick()
        self.assertEqual(first['status'],'infrastructure_refresh_requested')
        self.assertEqual(first['pr'],18)
        self.assertEqual(second['status'],'infrastructure_refresh_requested')
        self.assertEqual(second['pr'],19)
        self.assertEqual(third['status'],'merge_reconciled')
        self.assertEqual(len(world.merge_calls),1)
        self.assertEqual(len(world.mutations),2)
        self.assertTrue(all('/update-branch' in call[1] for call in world.mutations))

    def test_repeated_heartbeat_review_finding_dispatches_one_reserved_repair(self):
        world=World(); world.review(findings=True)
        first=world.tick(); second=world.tick(); third=world.tick()
        self.assertEqual(first['status'],'review_repair')
        self.assertEqual(second['status'],'reservation_active')
        self.assertEqual(third['status'],'reservation_active')
        self.assertEqual(sum(m[:2]==['workflow','run'] for m in world.mutations),1)
        self.assertEqual(world.state['attempted'][fp(21)]['count'],2)
        self.assertEqual(len(world.state['tasks'][fp(21)]['repair_triggers']),1)
        self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(21))

    def test_commented_without_findings_never_spends_or_requests_rereview(self):
        world=World(); world.review()
        for _ in range(3):
            self.assertEqual(world.tick()['status'],'awaiting_approval')
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.merge_calls,[])

    def test_current_review_can_carry_forward_one_still_current_inline_finding(self):
        link=f'https://github.com/{REPO}/pull/18#discussion_r4762190098'
        for case in ('current','resolved','outdated','different_pr','unreferenced','other_author'):
            with self.subTest(case=case):
                world=World(); world.review(findings=True)
                thread=world.threads[0]
                comment=thread['comments']['nodes'][0]
                comment.update({'databaseId':4762190098,'pullRequestReview':{'databaseId':87}})
                world.reviews[18][0]['body']=f'[Open issue]({link})'
                if case=='resolved': thread['isResolved']=True
                if case=='outdated': thread['isOutdated']=True
                if case=='different_pr': world.reviews[18][0]['body']=f'[Open issue]({link.replace("/18#", "/19#")})'
                if case=='unreferenced': world.reviews[18][0]['body']='No open issues'
                if case=='other_author': comment['author']['login']='other-reviewer'
                result=world.tick()
                if case=='current':
                    self.assertEqual(result['status'],'review_repair')
                    self.assertEqual(world.tick()['status'],'reservation_active')
                else:
                    self.assertEqual(result['status'],'awaiting_approval')
                self.assertEqual(sum(m[:2]==['workflow','run'] for m in world.mutations),int(case=='current'))
                self.assertEqual(world.state['attempted'][fp(21)]['count'],1+int(case=='current'))
                self.assertEqual(world.merge_calls,[])

    def test_candidate_artifact_mention_cannot_override_review_decision(self):
        for findings,approval,expected in ((True,False,'review_repair'),
                                          (False,True,'merge_reconciled'),
                                          (False,False,'awaiting_review')):
            with self.subTest(expected=expected):
                world=World()
                world.review(findings=findings)
                current=world.reviews[18][0]
                current['body']='Current certified-helper-candidate reviewed.'
                if approval:
                    world.reviews[18].insert(0,dict(current,id=87,state='APPROVED'))
                self.assertEqual(world.tick()['status'],expected)
                requests=[c for c in world.mutations if c[1].endswith('/copilot-code-review')]
                self.assertEqual(len(requests),int(expected=='awaiting_review'))

    def test_commented_before_required_ci_gets_one_after_ci_review_request(self):
        world=World(); world.review()
        world.reviews[18][0]['submitted_at']='2026-12-03T11:00:00Z'
        world.prs[18]['statusCheckRollup'][0]['completedAt']='2026-12-03T11:10:00Z'
        world.prs[18]['statusCheckRollup'][1]['completedAt']='2026-12-03T11:20:00Z'
        for _ in range(3):
            self.assertEqual(world.tick()['status'],'awaiting_review')
        review_requests=[m for m in world.mutations
            if m[:2]==['api',f'repos/{REPO}/pulls/18/copilot-code-review']]
        self.assertEqual(len(review_requests),1)
        self.assertIn(HEAD21,world.state['tasks'][fp(21)]['review_requests'])
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)
        self.assertEqual(sum(m[:2]==['workflow','run'] for m in world.mutations),0)
        self.assertEqual(world.merge_calls,[])

    def test_commented_after_required_ci_does_not_request_automatic_rereview(self):
        world=World(); world.review()
        world.reviews[18][0]['submitted_at']='2026-12-03T12:00:00Z'
        world.prs[18]['statusCheckRollup'][0]['completedAt']='2026-12-03T11:10:00Z'
        world.prs[18]['statusCheckRollup'][1]['completedAt']='2026-12-03T11:20:00Z'
        for _ in range(3):
            self.assertEqual(world.tick()['status'],'awaiting_approval')
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.merge_calls,[])

    def test_missing_review_is_requested_once_for_the_same_head(self):
        world=World()
        first=world.tick(); second=world.tick()
        self.assertEqual(first['status'],'awaiting_review')
        self.assertEqual(second['status'],'awaiting_review')
        self.assertEqual(len(world.mutations),2)
        self.assertTrue(world.mutations[0][1].endswith('/comments'))
        self.assertTrue(world.mutations[1][1].endswith('/copilot-code-review'))
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)

    def test_old_head_failed_check_cannot_allocate_repair(self):
        world=World()
        world.prs[18]['statusCheckRollup'][1].update({'conclusion':'FAILURE',
            'detailsUrl':'https://github.com/drolevar/agy-import/actions/runs/555/job/666'})
        world.failed_runs[555]={'head_sha':'e'*40,'conclusion':'failure','run_attempt':1,
            'path':'.github/workflows/helper.yml',
            'pull_requests':[{'number':18,'head':{'sha':'e'*40}}]}
        self.assertEqual(world.tick()['status'],'awaiting_current_checks')
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)

    def test_current_failed_check_supersedes_older_same_name_run(self):
        world=World()
        world.prs[18]['statusCheckRollup'][1].update({'conclusion':'FAILURE',
            'startedAt':'2026-12-03T10:00:00Z','completedAt':'2026-12-03T10:05:00Z',
            'detailsUrl':'https://github.com/drolevar/agy-import/actions/runs/555/job/666'})
        world.prs[18]['statusCheckRollup'].append({'name':'test','conclusion':'FAILURE',
            'startedAt':'2026-12-03T11:00:00Z','completedAt':'2026-12-03T11:05:00Z',
            'detailsUrl':'https://github.com/drolevar/agy-import/actions/runs/556/job/667'})
        world.failed_runs[555]={'head_sha':'e'*40,'conclusion':'failure','run_attempt':1,
            'path':'.github/workflows/helper.yml',
            'pull_requests':[{'number':18,'head':{'sha':'e'*40}}]}
        world.failed_runs[556]={'head_sha':HEAD21,'conclusion':'failure','run_attempt':2,
            'path':'.github/workflows/helper.yml',
            'pull_requests':[{'number':18,'head':{'sha':HEAD21}}]}
        result=world.tick()
        self.assertEqual(result['status'],'check_repair')
        self.assertEqual(world.state['attempted'][fp(21)]['count'],2)
        receipts=world.state['tasks'][fp(21)]['repair_triggers'].values()
        self.assertEqual([r['trigger_id'] for r in receipts],['run-556-attempt-2'])

    def test_non_code_workflow_failure_consumes_no_ai_attempt(self):
        world=World()
        world.prs[18]['statusCheckRollup'][1].update({'conclusion':'FAILURE',
            'detailsUrl':'https://github.com/drolevar/agy-import/actions/runs/555/job/666'})
        world.failed_runs[555]={'head_sha':HEAD21,'conclusion':'failure','run_attempt':1,
            'path':'.github/workflows/maintenance-review-request.yml',
            'pull_requests':[{'number':18,'head':{'sha':HEAD21}}]}
        self.assertEqual(world.tick()['status'],'ci_infrastructure_attention')
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)

    def test_cas_conflict_prevents_agent_dispatch(self):
        world=World(); world.adopt(); world.review(findings=True); world.reject_save=True
        with self.assertRaises(state_store.StateConflict): world.tick()
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)

    def test_publication_holds_slot_until_verified_then_advances(self):
        world=World(); world.adopt()
        world.prs[18].update({'state':'MERGED','mergeCommit':{'oid':MERGE}})
        pending=world.tick()
        self.assertEqual(pending['status'],'publication_pending')
        self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(21))
        self.assertEqual(world.state['pipeline']['queue'],[fp(21),fp(22),fp(23)])
        world.publication_result={'status':'published','tag':'helper/v0.1.2','commit':MERGE}
        complete=world.tick()
        self.assertEqual(complete['status'],'published')
        self.assertIsNone(world.state['pipeline']['active_fingerprint'])
        self.assertEqual(world.state['pipeline']['queue'],[fp(22),fp(23)])
        self.assertIn(fp(21),world.state['pipeline']['completed'])
        world.tick()
        self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(22))

    def test_merged_active_publication_precedes_queued_protected_base_refresh(self):
        world=World(); world.adopt()
        world.prs[18].update({'state':'MERGED','mergeCommit':{'oid':MERGE}})
        world.snapshots[19].update({'behind':True,'protected_base_differences':['scripts/maintenance_pipeline.py']})
        self.assertEqual(world.tick()['status'],'publication_pending')
        self.assertEqual(len(world.publication_calls),1)
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(21))

    def test_merged_active_pr_with_deleted_head_repository_still_recovers_publication(self):
        world=World(); world.adopt()
        world.state['tasks'][fp(21)]['merge_intent']={'head':HEAD21,'base':MAIN}
        world.prs[18].update({'state':'MERGED','mergeCommit':{'oid':MERGE},
            'headRepository':None,'headRepositoryOwner':None,'headRefName':''})
        self.assertEqual(world.tick()['status'],'publication_pending')
        self.assertEqual(len(world.publication_calls),1)
        self.assertEqual(world.publication_calls[0][0],(REPO,fp(21),MERGE,'0.1.2'))
        self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(21))
        self.assertEqual(world.mutations,[])

    def test_protected_base_refresh_failure_blocks_durably_without_paid_work(self):
        for mode,response in (('conflict',cp('',1,'HTTP 422: merge conflict')),
                              ('uncertain',cp('',1,'i/o timeout')),
                              ('accepted_but_invisible',cp())):
            with self.subTest(mode=mode):
                world=World(); world.adopt()
                world.snapshots[18].update({'behind':True,
                    'protected_base_differences':['scripts/maintenance_pipeline.py']})
                world.update_result=response
                if mode=='accepted_but_invisible':
                    world.state['tasks'][fp(21)]['base_refreshes']={HEAD21+':'+MAIN:{
                        'status':'requested','checks':3,'head':HEAD21,'base':MAIN}}
                before_attempts=copy.deepcopy(world.state['attempted'])
                first=world.tick(); second=world.tick()
                self.assertEqual(first['status'],'blocked')
                self.assertEqual(second['status'],'blocked')
                record=world.state['blocked'][fp(21)]
                self.assertEqual(record['stage'],'infrastructure')
                self.assertIn('Trusted base refresh cannot complete',record['reason'])
                self.assertEqual(world.state['attempted'],before_attempts)
                self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(21))
                self.assertEqual(sum(m[:2]==['workflow','run'] for m in world.mutations),0)
                self.assertEqual(sum(m[:2]==['issue','create'] for m in world.mutations),1)
                self.assertEqual(len(world.issues),1)
                self.assertIn('agy-maintenance-fingerprint:'+fp(21),world.issues[0]['body'])

    def test_publication_block_is_reported_without_preventing_later_reconciliation(self):
        world=World(); world.adopt()
        world.prs[18].update({'state':'MERGED','mergeCommit':{'oid':MERGE}})
        world.publication_result={'status':'blocked','commit':MERGE,'attempts':3,
            'reason':'publication run budget exhausted'}
        first=world.tick(); second=world.tick()
        self.assertEqual(first['status'],'publication_blocked')
        self.assertEqual(second['status'],'publication_blocked')
        self.assertEqual(len(world.publication_calls),2)
        self.assertNotIn(fp(21),world.state['blocked'])
        self.assertEqual(world.state['pipeline']['active_fingerprint'],fp(21))
        self.assertEqual(sum(m[:2]==['workflow','run'] for m in world.mutations),0)
        self.assertEqual(sum(m[:2]==['issue','create'] for m in world.mutations),1)
        self.assertEqual(len(world.issues),1)
        self.assertIn('publication run budget exhausted',world.issues[0]['body'])
        world.publication_result={'status':'published','tag':'helper/v0.1.2','commit':MERGE}
        recovered=world.tick()
        self.assertEqual(recovered['status'],'published')
        self.assertEqual(len(world.publication_calls),3)
        self.assertIn(fp(21),world.state['pipeline']['completed'])
        self.assertIsNone(world.state['pipeline']['active_fingerprint'])

    def test_dry_run_actionable_review_has_zero_external_mutations(self):
        world=World(); world.review(findings=True)
        before=copy.deepcopy(world.state)
        result=world.tick(dry_run=True)
        self.assertEqual(result['status'],'review_repair')
        self.assertEqual(world.state,before)
        self.assertEqual(world.saves,[])
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.merge_calls,[])

    def test_dry_run_branch_refresh_has_zero_external_mutations(self):
        world=World()
        world.snapshots[18].update({'behind':True,'protected_base_differences':['scripts/maintenance_pipeline.py']})
        before=copy.deepcopy(world.state)
        result=world.tick(dry_run=True)
        self.assertEqual(result['status'],'infrastructure_refresh_would_refresh')
        self.assertEqual(result['active_fingerprint'],fp(21))
        self.assertEqual(result['proposed_queue'],[
            {'fingerprint':fp(21),'pr_number':18,'attempts_consumed':1},
            {'fingerprint':fp(22),'pr_number':19,'attempts_consumed':1},
            {'fingerprint':fp(23),'pr_number':None,'attempts_consumed':0},
        ])
        self.assertEqual(world.state,before)
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.saves,[])

    def test_dry_run_initial_discovery_has_zero_external_mutations(self):
        world=World()
        world.prs.pop(18)
        world.state['tasks'][fp(21)].pop('pr_number')
        before=copy.deepcopy(world.state)
        with mock.patch.object(pipeline.test_first, 'main_sha', return_value=MAIN):
            self.assertEqual(world.tick(dry_run=True)['status'],'would_dispatch_preflight')
        self.assertEqual(world.state,before)
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.saves,[])

    def test_legacy_certified_or_published_without_pr_reports_a_blocker(self):
        for already_published in (False, True):
            with self.subTest(already_published=already_published):
                world=World()
                world.prs.pop(18)
                world.state['tasks'][fp(21)].pop('pr_number')
                if already_published:
                    world.state['published'][fp(21)]={'agy_build':build(21)}
                with mock.patch.object(state_store,'is_certified_release',
                                       return_value=not already_published,create=True), \
                        mock.patch.object(state_store,'dispatch_initial') as dispatch:
                    result=world.tick()
                self.assertEqual(result['status'],'blocked')
                self.assertIn('no recorded PR',result['reason'])
                dispatch.assert_not_called()
                self.assertEqual(world.state['attempted'][fp(21)]['count'],1)

    def test_dry_run_publication_reconciliation_preserves_active_slot(self):
        world=World(); world.adopt()
        world.prs[18].update({'state':'MERGED','mergeCommit':{'oid':MERGE}})
        world.publication_result={'status':'published','tag':'helper/v0.1.2','commit':MERGE}
        before=copy.deepcopy(world.state)
        self.assertEqual(world.tick(dry_run=True)['status'],'published')
        self.assertTrue(world.publication_calls[0][1]['dry_run'])
        self.assertEqual(world.state,before)
        self.assertEqual(world.mutations,[])
        self.assertEqual(world.saves,[])

    def test_next_queued_pr_repairs_version_and_cumulative_support_after_publication(self):
        world=World(); world.adopt()
        world.state['pipeline']['completed'][fp(21)]={'status':'published','commit':MERGE}
        world.state['pipeline']['queue'].remove(fp(21))
        world.state['pipeline']['active_fingerprint']=None
        world.state['published'][fp(21)]={'helper_version':'0.1.2','helper_tag':'helper/v0.1.2',
            'commit_sha':MERGE,'agy_build':build(21)}
        world.prs[18].update({'state':'MERGED','mergeCommit':{'oid':MERGE}})
        world.snapshots[19]['main']='f'*40
        world.snapshots[19]['main_intent']=intent('0.1.2',(18,20,21))
        world.snapshots[19]['main_builds']=[build(p) for p in (18,20,21)]
        result=world.tick()
        self.assertEqual(result['status'],'integration_repair')
        self.assertEqual(result['fingerprint'],fp(22))
        self.assertTrue(any('0.1.3' in reason for reason in result['reasons']))
        self.assertTrue(any('drops an already certified' in reason for reason in result['reasons']))
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)
        self.assertEqual(world.state['attempted'][fp(22)]['count'],2)
        self.assertEqual(sum(m[:2]==['workflow','run'] for m in world.mutations),1)

    def test_allowed_conflict_refresh_dispatches_only_after_the_new_head_is_visible(self):
        world=World()
        world.snapshots[18]['behind']=True
        world.update_result=cp('',1,'HTTP 422: merge conflict')
        refreshed='e'*40
        with mock.patch.object(pipeline,'prepare_conflict_merge',
                               return_value=(refreshed,['release/intent.json'])) as prepare, \
                mock.patch.object(pipeline,'git',return_value=cp()) as git:
            first=world.tick()
            self.assertEqual(first['status'],'conflict_refresh_requested')
            self.assertEqual(world.tick()['status'],'base_refresh_waiting')
            prepare.assert_called_once_with(HEAD21,MAIN)
            self.assertEqual(len([call for call in git.call_args_list if 'push' in call.args]),1)
            self.assertIn('--force-with-lease=refs/heads/maintenance/agy-1.5.21:'+HEAD21,
                          git.call_args.args)
        self.assertEqual(world.state['attempted'][fp(21)]['count'],1)
        world.prs[18]['headRefOid']=refreshed
        world.snapshots[18].update({'head':refreshed,'behind':False})
        result=world.tick()
        self.assertEqual(result['status'],'integration_repair')
        self.assertIn('release/intent.json',result['reasons'][0])
        self.assertEqual(world.state['attempted'][fp(21)]['count'],2)
        self.assertEqual(sum(m[:2]==['workflow','run'] for m in world.mutations),1)


class PipelineMetadataTest(unittest.TestCase):
    def test_current_candidate_has_exact_next_version_and_cumulative_support(self):
        world=World()
        self.assertEqual(pipeline.metadata_errors(world.snapshots[18],fp(21),world.state),[])

    def test_reused_version_is_a_deterministic_repair_reason(self):
        world=World(); world.snapshots[18]['intent']['helper_version']='0.1.1'
        errors=pipeline.metadata_errors(world.snapshots[18],fp(21),world.state)
        self.assertTrue(any('next patch helper version 0.1.2' in error for error in errors))

    def test_same_version_but_different_binary_drops_certified_identity(self):
        world=World(); world.snapshots[18]['builds'][0]['effective_binary_sha256']='f'*64
        errors=pipeline.metadata_errors(world.snapshots[18],fp(21),world.state)
        self.assertTrue(any('drops an already certified' in error for error in errors))

    def test_dropped_build_wrong_notes_and_wrong_target_fail_independently(self):
        world=World(); snap=world.snapshots[18]
        snap['builds']=[build(18),build(22)]
        snap['intent']['notes']='docs/release-notes/v0.1.1.md'
        errors=pipeline.metadata_errors(snap,fp(21),world.state)
        self.assertTrue(any('notes path' in error for error in errors))
        self.assertTrue(any('drops an already certified' in error for error in errors))
        self.assertTrue(any('active fingerprint' in error for error in errors))
        self.assertTrue(any('target list' in error for error in errors))

    def test_upstream_admission_rejects_wrong_download_host_or_missing_digest(self):
        for field,value in (('browser_download_url','https://example.invalid/asset'),('digest',None)):
            with self.subTest(field=field):
                releases=World().upstream()
                releases[0]['assets'][0][field]=value
                with self.assertRaises(ValueError): pipeline.release_identities(releases)

    def test_duplicate_open_pr_claim_cannot_silently_select_one(self):
        world=World(); prs=world.rest_prs(); duplicate=copy.deepcopy(prs[0]); duplicate['number']=99
        with self.assertRaises(RuntimeError):
            pipeline.admit(world.state,pipeline.release_identities(world.upstream()),prs+[duplicate],REPO)


class TrustedGitInspectionTest(unittest.TestCase):
    def test_conflict_refresh_preserves_both_parents_and_refuses_protected_renames(self):
        with tempfile.TemporaryDirectory() as directory:
            def local_git(*args, check=True, **kwargs):
                return subprocess.run(['git', '-C', directory, *args], check=check,
                                      capture_output=True, text=True, **kwargs)

            def write(path, value):
                file = Path(directory, path)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(value)

            def commit(message):
                local_git('add', '.')
                local_git('commit', '-qm', message)
                return local_git('rev-parse', 'HEAD').stdout.strip()

            local_git('init', '-qb', 'main')
            local_git('config', 'user.email', 'test@example.invalid')
            local_git('config', 'user.name', 'test')
            write('release/intent.json', 'base\n')
            write('.github/workflows/release.yml', 'a protected workflow\n')
            base = commit('base')
            local_git('switch', '-qc', 'maintenance')
            write('release/intent.json', 'next candidate\n')
            head = commit('candidate')
            local_git('switch', '-q', 'main')
            write('release/intent.json', 'already released\n')
            write('docs/release-notes/v0.1.2.md', 'preserve this\n')
            main = commit('first release')
            self.assertEqual(local_git('merge-tree', '--write-tree', head, main, check=False).returncode, 1)
            with mock.patch.object(pipeline, 'git', side_effect=local_git):
                merge, paths = pipeline.prepare_conflict_merge(head, main)
                self.assertEqual(paths, ['release/intent.json'])
                self.assertEqual(local_git('show', '-s', '--format=%P', merge).stdout.strip(), f'{head} {main}')
                self.assertEqual(local_git('show', f'{merge}:release/intent.json').stdout, 'next candidate\n')
                self.assertEqual(local_git('show', f'{merge}:docs/release-notes/v0.1.2.md').stdout, 'preserve this\n')
                local_git('switch', '-q', 'maintenance')
                local_git('mv', '.github/workflows/release.yml', 'release/workflow.yml')
                bad_head = commit('protected rename')
                with self.assertRaisesRegex(RuntimeError, 'protected'):
                    pipeline.prepare_conflict_merge(bad_head, main)
                policy = ROOT / '.github/maintenance/validate_pr_policy.py'
                checked = subprocess.run([sys.executable, str(policy), base, bad_head],
                                         cwd=directory, capture_output=True, text=True)
                self.assertNotEqual(checked.returncode, 0)
                self.assertIn('.github/workflows/release.yml', checked.stdout)

    def test_git_snapshot_reads_objects_without_checkout_or_execution(self):
        world=World(); commands=[]
        def git(*args,check=True):
            commands.append(args)
            if args[0]=='fetch': return cp()
            if args[0]=='rev-parse': return cp(MAIN if args[1].endswith('/main') else HEAD21)
            if args[0]=='diff': return cp('compatibility/certified-builds.json\0release/intent.json\0')
            if args[0]=='merge-base': return cp()
            if args[0]=='show':
                ref,path=args[1].split(':',1)
                if path=='release/intent.json': return cp(json.dumps(intent('0.1.1',(18,20)) if ref==MAIN else intent()))
                return cp(json.dumps({'builds':[build(18),build(20)]+([] if ref==MAIN else [build(21)])}))
            raise AssertionError('forbidden command '+repr(args))
        with mock.patch.object(pipeline,'git',side_effect=git):
            snapshot=pipeline.git_snapshot(18,HEAD21)
        self.assertEqual(snapshot['head'],HEAD21)
        self.assertFalse(any(command[0] in {'checkout','switch','worktree'} for command in commands))
        self.assertIn('+refs/pull/18/head:refs/remotes/maintenance/18',commands[0])
        self.assertFalse(any('--depth=1' in command for command in commands))


if __name__=='__main__': unittest.main()
