#!/usr/bin/env python3
"""Bounded same-task repair dispatcher for automated maintenance PRs."""
import json, os, re, sys, uuid
import check_agy_release as statestore

MAX_ATTEMPTS=3

def gh(args,check=True):
    return statestore.gh(args,check=check)


def repair_context(repo, reason, trigger_id):
    parts=[f'reason: {reason}']
    if trigger_id.startswith('run-') and trigger_id[4:].isdigit():
        run_id=trigger_id[4:]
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

def main():
    repo=os.environ.get('GH_REPO') or os.environ.get('GITHUB_REPOSITORY')
    number=os.environ.get('PR_NUMBER')
    reason=os.environ.get('REPAIR_REASON','unspecified')
    if not repo or not number: print('repository or PR number missing'); return 0
    pr=json.loads(gh(['pr','view',number,'--repo',repo,'--json','number,state,isDraft,baseRefName,headRefName,headRefOid,headRepository,headRepositoryOwner,body']).stdout)
    owner,name=repo.split('/',1)
    if pr.get('state')!='OPEN' or pr.get('isDraft') or pr.get('baseRefName')!='main': return failclosed('PR is not an open non-draft main PR')
    if not pr.get('headRefName','').startswith('maintenance/agy-'): return failclosed('not a maintenance branch')
    if pr.get('headRepositoryOwner',{}).get('login')!=owner or pr.get('headRepository',{}).get('name')!=name: return failclosed('not same-repository')
    match=re.search(r'agy-maintenance-fingerprint:([^\s]+)',pr.get('body') or '')
    if not match: return failclosed('stable fingerprint marker missing')
    fingerprint=match.group(1)
    statestore.ensure_state_branch(repo)
    state,blob=statestore.remote_state(repo)
    task=state['tasks'].get(fingerprint)
    if not task or 'release' not in task: return failclosed('fingerprint is not reserved in durable state')
    if statestore.has_uncertain_reservation(task):
        resolution,changed=statestore.resolve_uncertain_reservation(repo,state,fingerprint)
        if changed:
            statestore.save_remote(repo,state,blob,'Resolve uncertain repair dispatch')
        print(json.dumps({'dispatch':False,'reason':'dispatch uncertainty '+resolution,'fingerprint':fingerprint,'resolution':resolution,'outcome':task.get('terminal_outcome')}))
        if resolution!='active':
            return 2 if resolution=='blocked' else 0
        if changed:
            state,blob=statestore.remote_state(repo)
            task=state['tasks'].get(fingerprint)
    if fingerprint in state.get('blocked',{}):
        print(json.dumps({'dispatch':False,'blocked':True,'reason':state['blocked'][fingerprint].get('reason','previously blocked')}))
        return 2
    head=pr.get('headRefOid')
    trigger_head=os.environ.get('TRIGGER_HEAD_SHA') or head
    trigger_id=os.environ.get('TRIGGER_ID') or reason
    if trigger_head and head and trigger_head != head:
        print(json.dumps({'dispatch':False,'reason':'superseded event for old PR head','trigger_head':trigger_head,'current_head':head}))
        return 0
    active=task.get('active_repair')
    if active and active.get('status') in {'reserved','dispatched','running'}:
        if active.get('head_sha')==head:
            triggers=active.setdefault('triggers',[])
            marker=reason+':'+trigger_id
            if marker not in triggers: triggers.append(marker)
            state['tasks'][fingerprint]=task
            statestore.save_remote(repo,state,blob,'Coalesce maintenance repair trigger')
            print(json.dumps({'dispatch':False,'reason':'repair already reserved for current head','head':head,'attempt':active.get('attempt')}))
            return 0
        task['superseded_repairs']=task.get('superseded_repairs',[])+[active]
        task.pop('active_repair',None)
    attempts=state['attempted'].get(fingerprint,{}).get('count',0)
    if attempts>=MAX_ATTEMPTS:
        identity=task['release']
        issue=statestore.upsert_blocked_issue(repo,fingerprint,identity,attempts,False)
        state['blocked'][fingerprint]={'reason':'retry budget exhausted','attempts':attempts,'release':identity,'last_reason':reason}
        statestore.save_remote(repo,state,blob,'Block exhausted maintenance repair')
        print(json.dumps({'dispatch':False,'blocked':True,'issue':issue,'attempts':attempts}))
        return 2
    release=task['release']; attempt=attempts+1
    reservation_id=f"repair-{fingerprint}-{attempt}-{uuid.uuid4().hex[:12]}"
    state['attempted'][fingerprint]={'count':attempt,'last_release':release,'last_attempt':attempt}
    task.update({'status':'repair_reserved','attempt':attempt,'pr_number':int(number),'last_reason':reason,'active_repair':{'head_sha':head,'attempt':attempt,'status':'reserved','triggers':[reason+':'+trigger_id],'reservation_id':reservation_id},'reservation_id':reservation_id})
    state['tasks'][fingerprint]=task
    statestore.save_remote(repo,state,blob,f'Reserve maintenance repair attempt {attempt}')
    aw_context=json.dumps({'item_type':'pull_request','item_number':int(number),'pr_head_sha':head,'repo':repo},separators=(',',':'))
    context=repair_context(repo,reason,trigger_id)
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
if __name__=='__main__': sys.exit(main())
