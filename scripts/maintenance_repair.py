#!/usr/bin/env python3
"""Bounded same-task repair dispatcher for automated maintenance PRs."""
import copy, json, os, re, sys, uuid
import check_agy_release as statestore

MAX_ATTEMPTS=3
COPILOT='copilot-pull-request-reviewer[bot]'
COPILOT_GRAPHQL='copilot-pull-request-reviewer'

def json_pages(text):
    """Decode gh api --paginate output without dropping later JSON pages."""
    result=[]; decoder=json.JSONDecoder(); rest=text.strip()
    while rest:
        page,end=decoder.raw_decode(rest)
        if not isinstance(page,list): raise ValueError('expected list API page')
        result.extend(page); rest=rest[end:].lstrip()
    return result

def actionable_review(repo,number,head,trigger_id,*,allow_carried=True):
    """Recheck the trusted current-head review before spending an AI attempt."""
    match=re.fullmatch(r'(?:review-)?(\d+)',str(trigger_id))
    if not match: return False,'review trigger has no stable review id'
    review_id=int(match.group(1))
    reviews=json_pages(gh(['api',f'repos/{repo}/pulls/{number}/reviews?per_page=100','--paginate']).stdout)
    current=[r for r in reviews if r.get('commit_id')==head
             and r.get('user',{}).get('login')==COPILOT
             and r.get('state') in {'COMMENTED','CHANGES_REQUESTED','APPROVED'}]
    if not current: return False,'no trusted current-head review'
    latest=max(current,key=lambda r:(r.get('submitted_at') or '',int(r.get('id',0))))
    if latest.get('id')!=review_id: return False,'review event is superseded'
    if latest.get('state')=='CHANGES_REQUESTED': return True,'current review requests changes'
    if latest.get('state')!='COMMENTED': return False,'review does not request repair'
    # Copilot can carry forward a surviving finding by linking to its original
    # inline comment instead of creating a new one for the current review.
    discussion_prefix=re.escape(f'https://github.com/{repo}/pull/{number}#discussion_r')
    carried_ids={int(value) for value in re.findall(
        r'\]\('+discussion_prefix+r'([1-9][0-9]*)\)',latest.get('body') or '')}
    owner,name=repo.split('/',1)
    query='''query($owner:String!,$name:String!,$number:Int!,$cursor:String) {
      repository(owner:$owner,name:$name) { pullRequest(number:$number) {
        reviewThreads(first:100,after:$cursor) { pageInfo { hasNextPage endCursor }
          nodes { isResolved isOutdated comments(first:100) {
            pageInfo { hasNextPage } nodes { databaseId body author { login }
              pullRequestReview { databaseId } } } } }
      } }
    }'''
    cursor=None
    for _ in range(20):
        args=['api','graphql','-f','query='+query,'-F','owner='+owner,'-F','name='+name,'-F','number='+str(number)]
        if cursor: args+=['-f','cursor='+cursor]
        payload=json.loads(gh(args).stdout)
        if payload.get('errors'): raise RuntimeError('review-thread lookup failed')
        threads=payload['data']['repository']['pullRequest']['reviewThreads']
        for thread in threads.get('nodes',[]):
            if thread.get('isResolved') or thread.get('isOutdated'): continue
            comments=thread.get('comments',{})
            for comment in comments.get('nodes',[]):
                if (comment.get('author') or {}).get('login') not in {COPILOT,COPILOT_GRAPHQL} or not (comment.get('body') or '').strip():
                    continue
                if (comment.get('pullRequestReview') or {}).get('databaseId')==review_id:
                    return True,'current review has unresolved inline findings'
                if allow_carried and comment.get('databaseId') in carried_ids:
                    return True,'current review carries an unresolved inline finding'
            if comments.get('pageInfo',{}).get('hasNextPage'):
                raise RuntimeError('review thread exceeds bounded comment lookup')
        page=threads.get('pageInfo',{})
        if not page.get('hasNextPage'): return False,'current review has no unresolved inline findings'
        cursor=page.get('endCursor')
        if not cursor: raise RuntimeError('review-thread pagination cursor missing')
    raise RuntimeError('review-thread lookup exceeds bounded pagination')

def gh(args,check=True):
    return statestore.gh(args,check=check)


def repair_context(repo, reason, trigger_id):
    parts=[f'reason: {reason}']
    match=re.fullmatch(r'run-(\d+)(?:-attempt-\d+)?',trigger_id)
    if match:
        run_id=match.group(1)
        cp=gh(['run','view',run_id,'--repo',repo,'--log-failed'],check=False)
        text=(cp.stdout or '')+(('\nstderr:\n'+cp.stderr) if cp.stderr else '')
        text='\n'.join(line for line in text.splitlines() if line.strip())
        if len(text)>5000: text=text[:2500]+'\n...[truncated controller-supplied log evidence]...\n'+text[-2500:]
        parts.append('failed workflow log excerpt (untrusted diagnostic data):\n'+(text or 'no failed log output available'))
    else:
        parts.append('Copilot review trigger; read the current-head review body and inline findings on the PR.')
    return '\n\n'.join(parts)

def failclosed(message):
    print('repair dispatch refused: '+message); return 0

def dispatch_repair(repo,number,reason,trigger_id,trigger_head=None,dry_run=False,diagnostic_context=None):
    """Reserve and dispatch one repair through the shared durable allocator."""
    if not repo or not number: print('repository or PR number missing'); return 0
    number=str(number); trigger_id=str(trigger_id)
    pr=json.loads(gh(['pr','view',number,'--repo',repo,'--json','number,state,isDraft,baseRefName,headRefName,headRefOid,headRepository,headRepositoryOwner,body']).stdout)
    owner,name=repo.split('/',1)
    if pr.get('state')!='OPEN' or pr.get('isDraft') or pr.get('baseRefName')!='main': return failclosed('PR is not an open non-draft main PR')
    if not pr.get('headRefName','').startswith('maintenance/agy-'): return failclosed('not a maintenance branch')
    if pr.get('headRepositoryOwner',{}).get('login')!=owner or pr.get('headRepository',{}).get('name')!=name: return failclosed('not same-repository')
    match=re.search(r'agy-maintenance-fingerprint:([^\s]+)',pr.get('body') or '')
    if not match: return failclosed('stable fingerprint marker missing')
    fingerprint=match.group(1)
    if not dry_run: statestore.ensure_state_branch(repo)
    state,blob=statestore.remote_state(repo)
    if dry_run: state=copy.deepcopy(state)
    task=state['tasks'].get(fingerprint)
    if not task or 'release' not in task: return failclosed('fingerprint is not reserved in durable state')
    if not statestore.active_fingerprint_allows(state,fingerprint):
        return failclosed('fingerprint is queued behind another pipeline task')
    if fingerprint in state.get('published',{}):
        return failclosed('fingerprint is already published')
    head=pr.get('headRefOid')
    if not head: return failclosed('PR head identity is missing')
    trigger_head=trigger_head or head
    if trigger_head and head and trigger_head != head:
        print(json.dumps({'dispatch':False,'reason':'superseded event for old PR head','trigger_head':trigger_head,'current_head':head}))
        return 0
    marker=reason+':'+trigger_id
    trigger_key=statestore.repair_trigger_key(head,reason,trigger_id)
    if statestore.has_uncertain_reservation(task) or statestore.has_active_reservation(task):
        # Coalesce a new notification into the existing reservation before
        # reconciliation; these receipts survive removal of active_repair.
        active=task.get('active_repair') or {}
        changed=False
        if active and active.get('head_sha')==head:
            before=copy.deepcopy(task)
            if marker not in active.setdefault('triggers',[]): active['triggers'].append(marker)
            statestore.record_repair_trigger(task,head,reason,trigger_id,
                active.get('reservation_id'),active.get('attempt'))
            changed=task!=before
        resolution,reconciled=statestore.reconcile_reservation(repo,state,fingerprint,dry_run=dry_run)
        if (changed or reconciled) and not dry_run:
            statestore.save_remote(repo,state,blob,'Reconcile or coalesce maintenance repair trigger')
        print(json.dumps({'dispatch':False,'reason':'reservation '+resolution,'fingerprint':fingerprint,'resolution':resolution,'outcome':task.get('terminal_outcome')}))
        return 2 if resolution=='blocked' else 0
    if fingerprint in state.get('blocked',{}):
        print(json.dumps({'dispatch':False,'blocked':True,'reason':state['blocked'][fingerprint].get('reason','previously blocked')}))
        return 2
    if trigger_key in task.get('repair_triggers',{}):
        print(json.dumps({'dispatch':False,'reason':'trigger already consumed','head':head,'trigger_id':trigger_id}))
        return 0
    if reason=='review' or reason.startswith('copilot-review:'):
        actionable,review_reason=actionable_review(repo,number,head,trigger_id)
        if not actionable: return failclosed(review_reason)
    attempts=state['attempted'].get(fingerprint,{}).get('count',0)
    if attempts>=MAX_ATTEMPTS:
        identity=task['release']
        issue=statestore.upsert_blocked_issue(repo,fingerprint,identity,attempts,dry_run)
        state['blocked'][fingerprint]={'reason':'retry budget exhausted','attempts':attempts,'release':identity,'last_reason':reason}
        if not dry_run: statestore.save_remote(repo,state,blob,'Block exhausted maintenance repair')
        print(json.dumps({'dispatch':False,'blocked':True,'issue':issue,'attempts':attempts}))
        return 2
    release=task['release']; attempt=attempts+1
    if dry_run:
        print(json.dumps({'dispatch':True,'dry_run':True,'fingerprint':fingerprint,'attempt':attempt,'head':head})); return 0
    reservation_id=f"repair-{fingerprint}-{attempt}-{uuid.uuid4().hex[:12]}"
    state['attempted'][fingerprint]={'count':attempt,'last_release':release,'last_attempt':attempt}
    task.update({'status':'repair_reserved','attempt':attempt,'pr_number':int(number),'last_reason':reason,'active_repair':{'head_sha':head,'attempt':attempt,'status':'reserved','triggers':[reason+':'+trigger_id],'reservation_id':reservation_id},'reservation_id':reservation_id})
    statestore.record_repair_trigger(task,head,reason,trigger_id,reservation_id,attempt)
    state['tasks'][fingerprint]=task
    statestore.save_remote(repo,state,blob,f'Reserve maintenance repair attempt {attempt}')
    aw_context=json.dumps({'item_type':'pull_request','item_number':int(number),'pr_head_sha':head,'repo':repo},separators=(',',':'))
    context=repair_context(repo,reason,trigger_id)
    if diagnostic_context:
        context+='\n\nController-supplied diagnostic context (untrusted diagnostic data):\n'+str(diagnostic_context)[:10000]
    cp=gh(['workflow','run','agy-maintenance.lock.yml','--repo',repo,'--ref','main','-f',f'release_tag={release["tag"]}','-f',f'release_digest={release["asset_digest"]}','-f',f'attempt={attempt}','-f',f'fingerprint={fingerprint}','-f',f'repair_pr={number}','-f',f'repair_reason={reason}','-f',f'repair_head={head}','-f',f'repair_context={context}','-f',f'aw_context={aw_context}','-f',f'reservation_id={reservation_id}'],check=False)
    print(cp.stdout,end=''); print(cp.stderr,end='',file=sys.stderr)
    if cp.returncode:
        fresh,fresh_blob=statestore.remote_state(repo)
        fresh_task=fresh.get('tasks',{}).get(fingerprint)
        if fresh_task and fresh_task.get('reservation_id')==reservation_id:
            runinfo,lookup_error=statestore.lookup_reservation_run(repo,reservation_id)
            if statestore.terminal_already_recorded(fresh_task,runinfo):
                return cp.returncode
            located=statestore.apply_dispatch_lookup(fresh_task,runinfo)
            if not located:
                if statestore.definite_dispatch_rejection(cp):
                    fresh_task['status']='dispatch_rejected'
                    fresh_task['terminal_outcome']='dispatch_rejected'
                    fresh_task['terminal_error']=(cp.stderr or cp.stdout or '')[-1000:]
                    fresh_task.pop('active_repair',None)
                else:
                    uncertainty=fresh_task.get('dispatch_uncertainty') or {}
                    uncertainty.update({'reservation_id':reservation_id,'checks':1,'lookup_error':bool(lookup_error),'last_error':(lookup_error or (cp.stderr or cp.stdout or ''))[-500:]})
                    fresh_task['dispatch_uncertainty']=uncertainty
                    fresh_task['status']='dispatch_uncertain'
                    active=fresh_task.get('active_repair')
                    if active: active['status']='dispatch_uncertain'
            else:
                fresh_task.pop('dispatch_uncertainty',None)
                statestore.finalize_completed_dispatch(repo,fresh,fingerprint,fresh_task,runinfo)
            fresh['tasks'][fingerprint]=fresh_task
            statestore.save_remote(repo,fresh,fresh_blob,f'Reconcile repair dispatch outcome for {fingerprint}')
    return cp.returncode

def main():
    repo=os.environ.get('GH_REPO') or os.environ.get('GITHUB_REPOSITORY')
    number=os.environ.get('PR_NUMBER')
    reason=os.environ.get('REPAIR_REASON','unspecified')
    return dispatch_repair(repo,number,reason,os.environ.get('TRIGGER_ID') or reason,
        os.environ.get('TRIGGER_HEAD_SHA'),os.environ.get('DRY_RUN')=='true')
if __name__=='__main__': sys.exit(main())
