#!/usr/bin/env python3
"""Reconcile terminal outcomes for bounded agy-maintenance reservations."""
import copy, json, os, re, sys, datetime
import check_agy_release as statestore

def gh(args,check=True):
    return statestore.gh(args,check=check)

def extract_inputs(log):
    result={}
    for name in ('fingerprint','reservation_id'):
        match=re.search(r'(?:^|\s)'+re.escape(name)+r':\s*([^\s]+)',log,re.MULTILINE)
        if match: result[name]=match.group(1)
    return result

def reservation_id_from_title(title):
    if title and title.startswith(statestore.RESERVATION_RUN_PREFIX):
        reservation=title[len(statestore.RESERVATION_RUN_PREFIX):]
        if reservation: return reservation
    return None

def locate(state,reservation_id,fingerprint=None):
    candidates=[fingerprint] if fingerprint else list(state.get('tasks',{}))
    for fp in candidates:
        task=state.get('tasks',{}).get(fp)
        if not task: continue
        active=task.get('active_repair') or {}
        if active.get('reservation_id')==reservation_id: return fp,task,'repair'
        if task.get('reservation_id')==reservation_id: return fp,task,'initial'
    return None,None,None

def reconcile(repo,run_id,conclusion,dry_run=False):
    run=json.loads(gh(['run','view',str(run_id),'--repo',repo,'--json','databaseId,status,conclusion,url,displayTitle']).stdout)
    reservation_id=reservation_id_from_title(os.environ.get('RUN_DISPLAY_TITLE') or run.get('displayTitle'))
    fingerprint=None
    if not reservation_id:
        # Compatibility fallback for runs created before reservation-bearing run names.
        logcp=gh(['run','view',str(run_id),'--repo',repo,'--log'],check=False)
        inputs=extract_inputs(logcp.stdout+logcp.stderr)
        reservation_id=inputs.get('reservation_id')
        fingerprint=inputs.get('fingerprint')
    if not reservation_id:
        print(json.dumps({'reconciled':False,'reason':'reservation identity not found in run title or legacy log'})); return 0
    if not dry_run: statestore.ensure_state_branch(repo)
    state,blob=statestore.remote_state(repo)
    if dry_run: state=copy.deepcopy(state)
    fp,task,kind=locate(state,reservation_id,fingerprint)
    if not task:
        print(json.dumps({'reconciled':False,'reason':'reservation not present in durable state','reservation_id':reservation_id})); return 0
    if task.get('terminal_run_id')==int(run_id):
        print(json.dumps({'reconciled':False,'reason':'duplicate completion delivery','reservation_id':reservation_id})); return 0
    outcome=statestore.apply_terminal_outcome(repo,state,fp,task,kind,run,conclusion,gh,dry_run=dry_run)
    if not dry_run: statestore.save_remote(repo,state,blob,f'Reconcile maintenance reservation {reservation_id}')
    print(json.dumps({'reconciled':True,'fingerprint':fp,'kind':kind,'status':task['status'],'outcome':task['terminal_outcome']}))
    return 0

def main():
    repo=os.environ.get('GH_REPO') or os.environ.get('GITHUB_REPOSITORY')
    run_id=os.environ.get('RUN_ID')
    conclusion=os.environ.get('RUN_CONCLUSION','')
    if not repo or not run_id:
        print('repository or run id missing'); return 0
    try: return reconcile(repo,int(run_id),conclusion,os.environ.get('DRY_RUN')=='true')
    except Exception as e:
        print('reservation reconciliation failed closed: '+str(e),file=sys.stderr); return 1
if __name__=='__main__': sys.exit(main())
