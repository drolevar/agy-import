#!/usr/bin/env python3
"""Deterministic upstream-release detector with durable state on maintenance-state branch."""
import argparse, base64, datetime, hashlib, json, os, subprocess, sys, tempfile, urllib.request, uuid
from pathlib import Path

STATE_PATH='.github/maintenance/state.json'
API='https://api.github.com/repos/google-antigravity/antigravity-cli/releases'
EMPTY={'schema_version':1,'observed':{},'attempted':{},'certified':{},'published':{},'blocked':{},'tasks':{}}

def gh(args, input_data=None, check=True):
    cp=subprocess.run(['gh',*args],input=input_data,capture_output=True,text=True)
    if check and cp.returncode: raise RuntimeError(cp.stderr or cp.stdout)
    return cp

def load_local(path):
    try:
        value=json.loads(Path(path).read_text())
    except FileNotFoundError:
        return dict(EMPTY)
    validate_state(value)
    return value

def validate_state(value):
    if not isinstance(value,dict) or value.get('schema_version')!=1: raise ValueError('invalid maintenance state schema')
    for key in EMPTY:
        if key!='schema_version' and not isinstance(value.get(key),dict): raise ValueError(f'invalid maintenance state member {key}')

def remote_state(repo):
    cp=gh(['api',f'repos/{repo}/contents/{STATE_PATH}?ref=maintenance-state'],check=False)
    if cp.returncode:
        detail=(cp.stderr or '')+(cp.stdout or '')
        if 'Not Found' in detail or '404' in detail:
            return dict(EMPTY),None
        raise RuntimeError('maintenance state API unavailable: '+detail.strip())
    payload=json.loads(cp.stdout)
    raw=base64.b64decode(payload['content']).decode()
    value=json.loads(raw); validate_state(value)
    return value,payload.get('sha')

def ensure_state_branch(repo):
    cp=gh(['api',f'repos/{repo}/git/refs/heads/maintenance-state'],check=False)
    if cp.returncode==0: return
    main=gh(['api',f'repos/{repo}/git/refs/heads/main'])
    sha=json.loads(main.stdout)['object']['sha']
    gh(['api',f'repos/{repo}/git/refs','-f','ref=refs/heads/maintenance-state','-f',f'sha={sha}'])
    initial=json.dumps(EMPTY,indent=2,sort_keys=True)+'\n'
    gh(['api',f'repos/{repo}/contents/{STATE_PATH}','-X','PUT','-f','message=Initialize maintenance state','-f',f'content={base64.b64encode(initial.encode()).decode()}','-f','branch=maintenance-state'])

def save_remote(repo,state,blob_sha,message):
    validate_state(state)
    raw=json.dumps(state,indent=2,sort_keys=True)+'\n'
    args=['api',f'repos/{repo}/contents/{STATE_PATH}','-X','PUT','-f',f'message={message}','-f',f'content={base64.b64encode(raw.encode()).decode()}','-f','branch=maintenance-state']
    if blob_sha: args += ['-f',f'sha={blob_sha}']
    gh(args,input_data=None)

RESERVATION_RUN_PREFIX='agy-maintenance-reservation:'
ACTIVE_RUN_STATUSES={'queued','in_progress','waiting','requested','pending'}
ACTIVE_RESERVATION_STATUSES={'reserved','repair_reserved','dispatched','running','completed_pending_reconcile'}

def terminal_already_recorded(task,runinfo):
    return bool(runinfo and task.get('terminal_run_id')==runinfo.get('databaseId'))

def has_uncertain_reservation(task):
    active=task.get('active_repair') or {}
    return task.get('status')=='dispatch_uncertain' or active.get('status')=='dispatch_uncertain'

def has_active_reservation(task):
    active=task.get('active_repair') or {}
    return task.get('status') in ACTIVE_RESERVATION_STATUSES or active.get('status') in {'reserved','dispatched','running'}

def reservation_run_title(reservation_id):
    return RESERVATION_RUN_PREFIX+reservation_id

def lookup_reservation_run(repo,reservation_id,limit=1000):
    """Return (matching run, lookup error). Exact run-name metadata works while queued."""
    cp=gh(['run','list','--repo',repo,'--workflow','agy-maintenance.lock.yml','--event','workflow_dispatch','--limit',str(limit),'--json','databaseId,status,conclusion,url,createdAt,displayTitle'],check=False)
    if cp.returncode: return None,(cp.stderr or cp.stdout or 'run list failed')
    try: runs=json.loads(cp.stdout or '[]')
    except Exception as e: return None,str(e)
    expected=reservation_run_title(reservation_id)
    for run in runs:
        if run.get('displayTitle')==expected:
            return run,None
    # Compatibility fallback for reservations created before reservation-bearing run names.
    # Missing or unavailable logs are never treated as proof that no run exists.
    for run in runs[:10]:
        if run.get('status') not in {'completed','success','failure','cancelled','timed_out'}:
            continue
        log=gh(['run','view',str(run.get('databaseId')),'--repo',repo,'--log'],check=False)
        if reservation_id in ((log.stdout or '')+(log.stderr or '')):
            return run,None
    return None,None

def find_reservation_run(repo,reservation_id,limit=1000):
    run,_=lookup_reservation_run(repo,reservation_id,limit)
    return run

def definite_dispatch_rejection(cp):
    text=((cp.stderr or '')+' '+(cp.stdout or '')).lower()
    definite=('http 422','validation failed','workflow not found','http 404','not found','http 400','bad request','http 401','bad credentials','http 403','forbidden','required input','missing input','http 429','rate limit')
    return any(marker in text for marker in definite)

def apply_dispatch_lookup(task,runinfo):
    """Record a located accepted run without deciding its terminal semantic outcome."""
    if not runinfo: return False
    task['run_id']=runinfo.get('databaseId')
    task['run_url']=runinfo.get('url')
    if runinfo.get('status') in ACTIVE_RUN_STATUSES:
        task['status']='dispatched'
        active=task.get('active_repair')
        if active:
            active['status']='dispatched'; active['run_id']=runinfo.get('databaseId')
    else:
        # Completion reconciliation is authoritative for success/no-output/repair-head semantics.
        task['status']='completed_pending_reconcile'
        active=task.get('active_repair')
        if active:
            active['status']='dispatched'; active['run_id']=runinfo.get('databaseId')
    return True

def reconcile_dispatch_result(repo,fingerprint,reservation_id,cp):
    """After a nonzero/uncertain dispatch call, check run metadata before terminalizing."""
    state,blob=remote_state(repo)
    task=state.get('tasks',{}).get(fingerprint)
    if not task or task.get('reservation_id')!=reservation_id:
        return state,blob,False
    runinfo,lookup_error=lookup_reservation_run(repo,reservation_id)
    if terminal_already_recorded(task,runinfo):
        return state,blob,False
    located=apply_dispatch_lookup(task,runinfo)
    if not located:
        if definite_dispatch_rejection(cp):
            task['status']='dispatch_rejected'
            task['terminal_outcome']='dispatch_rejected'
            task['terminal_error']=(cp.stderr or cp.stdout or '')[-1000:]
            task.pop('active_repair',None)
        else:
            uncertainty=task.get('dispatch_uncertainty') or {}
            uncertainty.update({'reservation_id':reservation_id,'checks':1,'lookup_error':bool(lookup_error),'last_error':(lookup_error or (cp.stderr or cp.stdout or ''))[-500:]})
            task['dispatch_uncertainty']=uncertainty
            task['status']='dispatch_uncertain'
            active=task.get('active_repair')
            if active: active['status']='dispatch_uncertain'
    else:
        task.pop('dispatch_uncertainty',None)
        finalize_completed_dispatch(repo,state,fingerprint,task,runinfo)
    state['tasks'][fingerprint]=task
    save_remote(repo,state,blob,f'Reconcile dispatch outcome for {fingerprint}')
    return state,blob,bool(runinfo and runinfo.get('status') in ACTIVE_RUN_STATUSES)

def resolve_uncertain_reservation(repo,state,fingerprint,dry_run=False):
    """Resolve one stored uncertain dispatch without allocating another paid attempt.

    Returns (resolution, changed). Resolution is active, unresolved, or blocked.
    At most three separate lookup failures/invisible scans produce an explicit
    blocked outcome; successful metadata lookup always wins over elapsed time.
    """
    task=state.get('tasks',{}).get(fingerprint)
    if not task or not has_uncertain_reservation(task): return 'not_uncertain',False
    reservation_id=task.get('reservation_id')
    runinfo,lookup_error=lookup_reservation_run(repo,reservation_id)
    uncertainty=task.setdefault('dispatch_uncertainty',{'reservation_id':reservation_id,'checks':0})
    if runinfo:
        apply_dispatch_lookup(task,runinfo)
        uncertainty['resolved']=True
        outcome=finalize_completed_dispatch(repo,state,fingerprint,task,runinfo,dry_run=dry_run)
        state['tasks'][fingerprint]=task
        return ('terminal' if outcome else 'active'),True
    task['status']='dispatch_uncertain'
    uncertainty['checks']=int(uncertainty.get('checks',0))+1
    uncertainty['lookup_error']=bool(lookup_error)
    uncertainty['last_error']=(lookup_error or 'no reservation-bearing run visible')[-500:]
    if uncertainty['checks']>=3:
        outcome='dispatch_association_lookup_unavailable' if lookup_error else 'dispatch_association_unconfirmed'
        task['status']='dispatch_blocked'
        task['terminal_outcome']=outcome
        task.pop('active_repair',None)
        state['blocked'][fingerprint]={'reason':outcome,'attempts':state.get('attempted',{}).get(fingerprint,{}).get('count',0),'release':task.get('release'),'reservation_id':reservation_id}
        state['tasks'][fingerprint]=task
        return 'blocked',True
    state['tasks'][fingerprint]=task
    return 'unresolved',True

def stamp_terminal(task,outcome,run,conclusion):
    task['terminal_outcome']=outcome
    task['terminal_run_id']=run.get('databaseId')
    task['terminal_run_url']=run.get('url')
    task['terminal_conclusion']=conclusion
    task['terminal_at']=datetime.datetime.now(datetime.timezone.utc).isoformat()

def apply_terminal_outcome(repo,state,fp,task,kind,run,conclusion,ghfunc=None,dry_run=False):
    """Apply the authoritative terminal outcome for one completed reservation."""
    ghfunc=ghfunc or gh
    conclusion=(conclusion or run.get('conclusion') or '').lower()
    active=task.get('active_repair') if kind=='repair' else None
    if active:
        pr=json.loads(ghfunc(['pr','view',str(task.get('pr_number')),'--repo',repo,'--json','number,state,headRefOid']).stdout)
        new_head=pr.get('headRefOid')
        head_changed=new_head and new_head!=active.get('head_sha')
        task.pop('active_repair',None)
        if conclusion=='success' and head_changed:
            task['status']='in_progress'; outcome='repair_completed_new_head'
        elif head_changed:
            task['status']='in_progress'; outcome='repair_failed_but_head_changed'
        else:
            task['status']='repair_failed' if conclusion!='success' else 'repair_no_output'
            outcome=('repair_'+(conclusion or 'failure')+'_no_new_head') if conclusion!='success' else 'repair_success_no_new_head'
            state['blocked'][fp]={'reason':outcome,'attempts':state['attempted'].get(fp,{}).get('count',0),'release':task.get('release'),'run_id':run.get('databaseId'),'run_url':run.get('url')}
            upsert_blocked_issue(repo,fp,task.get('release') or {'tag':fp,'asset_digest':''},state['attempted'].get(fp,{}).get('count',0),dry_run)
    else:
        pr=open_pr_for_fingerprint(repo,fp)
        if conclusion=='success':
            if pr:
                task['status']='in_progress'; task['pr_number']=pr['number']; outcome='agent_completed_pr'
            else:
                task['status']='no_output'; outcome='agent_success_no_pr'
        else:
            task['status']='failed'; outcome='agent_'+(conclusion or 'failure')+'_no_pr'
    stamp_terminal(task,outcome,run,conclusion)
    task['terminal_kind']=kind
    state['tasks'][fp]=task
    return outcome

def finalize_completed_dispatch(repo,state,fingerprint,task,runinfo,dry_run=False):
    if not runinfo or runinfo.get('status') in ACTIVE_RUN_STATUSES:
        return None
    kind='repair' if task.get('active_repair') else 'initial'
    return apply_terminal_outcome(repo,state,fingerprint,task,kind,runinfo,runinfo.get('conclusion') or '',dry_run=dry_run)

def open_pr_for_fingerprint(repo,fingerprint):
    cp=gh(['pr','list','--repo',repo,'--state','open','--json','number,title,body,headRefName','--limit','100'],check=False)
    if cp.returncode: return None
    needle=f'agy-maintenance-fingerprint:{fingerprint}'
    for pr in json.loads(cp.stdout or '[]'):
        if needle in (pr.get('title','')+'\n'+pr.get('body','')): return pr
    return None

def upsert_blocked_issue(repo,fingerprint,identity,attempts,dry_run):
    title=f"AGY maintenance blocked for {identity['tag']}"
    needle=f'agy-maintenance-fingerprint:{fingerprint}'
    cp=gh(['issue','list','--repo',repo,'--state','open','--search',needle,'--json','number'],check=False)
    if cp.returncode==0 and json.loads(cp.stdout or '[]'):
        return 'existing'
    if dry_run: return 'dry-run'
    body=(needle+'\n\nThe automated maintenance retry budget is exhausted.\n\n'
          f"Release: `{identity['tag']}`\nAsset digest: `{identity['asset_digest']}`\nAttempts: `{attempts}`\n\n"
          'Inspect the linked maintenance runs and explicitly reset durable state only after the root cause is repaired.')
    gh(['issue','create','--repo',repo,'--title',title,'--body',body])
    return 'created'

def main():
    p=argparse.ArgumentParser(); p.add_argument('--dry-run',action='store_true'); p.add_argument('--repository',default='drolevar/agy-import'); p.add_argument('--state-file'); args=p.parse_args()
    request=urllib.request.Request(API,headers={'Accept':'application/vnd.github+json','User-Agent':'agy-import-maintenance'})
    releases=json.load(urllib.request.urlopen(request,timeout=30))
    stable=next((r for r in releases if not r.get('draft') and not r.get('prerelease')),None)
    if not stable: print('no stable upstream release'); return 0
    asset=next((a for a in stable['assets'] if a['name']=='agy_cli_linux_x64.tar.gz'),None)
    if not asset: print('latest stable release lacks linux x64 asset'); return 1
    digest=asset.get('digest','').removeprefix('sha256:')
    if not digest:
        digest_hash=hashlib.sha256()
        with urllib.request.urlopen(urllib.request.Request(asset['browser_download_url'],headers={'User-Agent':'agy-import-maintenance'}),timeout=120) as response:
            while True:
                chunk=response.read(1<<20)
                if not chunk: break
                digest_hash.update(chunk)
        digest=digest_hash.hexdigest()
    if not digest:
        print('latest stable release asset has no usable digest'); return 1
    identity={'tag':stable['tag_name'],'version':stable['tag_name'].lstrip('v'),'asset_name':asset['name'],'asset_digest':digest,'asset_url':asset['browser_download_url'],'published_at':stable['published_at']}
    fingerprint=identity['tag']+':'+identity['asset_digest']
    token=os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    use_remote=bool(token) and not args.state_file
    blob_sha=None
    if args.state_file:
        state=load_local(args.state_file)
    elif use_remote:
        if not args.dry_run:
            ensure_state_branch(args.repository)
        state,blob_sha=remote_state(args.repository)
    else:
        state=dict(EMPTY)
    state['observed'][fingerprint]=identity

    profiles=json.loads(Path('compatibility/certified-builds.json').read_text())
    certified=any(b.get('version')==identity['version'] and b.get('archive_sha256')==digest for b in profiles.get('builds',[]))
    if certified:
        state['certified'][fingerprint]=identity
        if use_remote and not args.dry_run: save_remote(args.repository,state,blob_sha,'Observe certified AGY release')
        print(json.dumps({'action':'none','reason':'already certified','release':identity})); return 0

    attempts=state['attempted'].get(fingerprint,{}).get('count',0)
    task=state['tasks'].get(fingerprint,{})
    if has_uncertain_reservation(task):
        resolution,changed=resolve_uncertain_reservation(args.repository,state,fingerprint,dry_run=args.dry_run)
        if changed and use_remote and not args.dry_run:
            save_remote(args.repository,state,blob_sha,'Resolve uncertain maintenance dispatch')
            if resolution=='active':
                state,blob_sha=remote_state(args.repository)
                task=state['tasks'].get(fingerprint,{})
        outcome=task.get('terminal_outcome')
        print(json.dumps({'action':'blocked' if resolution=='blocked' else 'none','reason':'dispatch uncertainty '+resolution,'fingerprint':fingerprint,'resolution':resolution,'outcome':outcome}))
        if resolution!='active':
            return 2 if resolution=='blocked' else 0
    if fingerprint in state.get('blocked',{}):
        print(json.dumps({'action':'blocked','reason':state['blocked'][fingerprint].get('reason','previously blocked'),'fingerprint':fingerprint,'attempts':attempts})); return 2
    pr=open_pr_for_fingerprint(args.repository,fingerprint) if use_remote else None
    if pr:
        task['pr_number']=pr['number']
        if not has_active_reservation(task):
            task['status']='in_progress'
        state['tasks'][fingerprint]=task
        if use_remote and not args.dry_run: save_remote(args.repository,state,blob_sha,'Record active maintenance PR')
        print(json.dumps({'action':'none','reason':'active maintenance PR exists','pr':pr['number'],'fingerprint':fingerprint})); return 0
    if has_active_reservation(task):
        print(json.dumps({'action':'none','reason':'active maintenance reservation exists','fingerprint':fingerprint,'status':task.get('status')})); return 0
    if attempts>=3:
        state['blocked'][fingerprint]={'reason':'retry budget exhausted','attempts':attempts,'release':identity}
        issue=upsert_blocked_issue(args.repository,fingerprint,identity,attempts,args.dry_run) if use_remote else 'no-token'
        if use_remote and not args.dry_run: save_remote(args.repository,state,blob_sha,'Block exhausted AGY maintenance')
        print(json.dumps({'action':'blocked','reason':'retry budget exhausted','attempts':attempts,'issue':issue,'release':identity})); return 2

    result={'action':'dispatch','release':identity,'fingerprint':fingerprint,'attempt':attempts+1,'dry_run':args.dry_run}
    print(json.dumps(result,indent=2))
    if args.dry_run: return 0
    if not use_remote: print('GH token is required for live dispatch/state persistence',file=sys.stderr); return 1
    # Reserve the retry before dispatching so crashes cannot restart an exhausted paid loop.
    reservation_id=f"initial-{fingerprint}-{attempts+1}-{uuid.uuid4().hex[:12]}"
    state['attempted'][fingerprint]={'count':attempts+1,'last_release':identity,'last_attempt':attempts+1}
    state['tasks'][fingerprint]={'status':'reserved','attempt':attempts+1,'release':identity,'reservation_id':reservation_id}
    save_remote(args.repository,state,blob_sha,f"Reserve AGY maintenance attempt {attempts+1}")
    cp=gh(['workflow','run','agy-maintenance.lock.yml','--repo',args.repository,'--ref','main','-f',f"release_tag={identity['tag']}",'-f',f"release_digest={digest}",'-f',f"attempt={attempts+1}",'-f',f"fingerprint={fingerprint}",'-f',f"reservation_id={reservation_id}"],check=False)
    print(cp.stdout,end=''); print(cp.stderr,end='',file=sys.stderr)
    if cp.returncode:
        reconcile_dispatch_result(args.repository,fingerprint,reservation_id,cp)
    return cp.returncode
if __name__=='__main__': sys.exit(main())
