#!/usr/bin/env python3
"""Reconcile terminal outcomes for bounded agy-maintenance reservations."""
import json, os, re, sys, datetime
import check_agy_release as statestore

def gh(args,check=True):
    return statestore.gh(args,check=check)

def extract_inputs(log):
    result={}
    for name in ('fingerprint','reservation_id'):
        match=re.search(r'(?:^|\s)'+re.escape(name)+r':\s*([^\s]+)',log,re.MULTILINE)
        if match: result[name]=match.group(1)
    return result

def locate(state,reservation_id,fingerprint=None):
    candidates=[fingerprint] if fingerprint else list(state.get('tasks',{}))
    for fp in candidates:
        task=state.get('tasks',{}).get(fp)
        if not task: continue
        if task.get('reservation_id')==reservation_id: return fp,task,'initial'
        active=task.get('active_repair') or {}
        if active.get('reservation_id')==reservation_id: return fp,task,'repair'
    return None,None,None

def finish(task,kind,outcome,run,conclusion):
    now=datetime.datetime.now(datetime.timezone.utc).isoformat()
    task['terminal_outcome']=outcome
    task['terminal_run_id']=run.get('databaseId')
    task['terminal_run_url']=run.get('url')
    task['terminal_conclusion']=conclusion
    task['terminal_at']=now

def reconcile(repo,run_id,conclusion):
    run=json.loads(gh(['run','view',str(run_id),'--repo',repo,'--json','databaseId,status,conclusion,url']).stdout)
    logcp=gh(['run','view',str(run_id),'--repo',repo,'--log'],check=False)
    inputs=extract_inputs(logcp.stdout+logcp.stderr)
    reservation_id=inputs.get('reservation_id')
    fingerprint=inputs.get('fingerprint')
    if not reservation_id:
        print(json.dumps({'reconciled':False,'reason':'reservation input not found in run log'})); return 0
    statestore.ensure_state_branch(repo)
    state,blob=statestore.remote_state(repo)
    fp,task,kind=locate(state,reservation_id,fingerprint)
    if not task:
        print(json.dumps({'reconciled':False,'reason':'reservation not present in durable state','reservation_id':reservation_id})); return 0
    if task.get('terminal_run_id')==int(run_id):
        print(json.dumps({'reconciled':False,'reason':'duplicate completion delivery','reservation_id':reservation_id})); return 0
    active=task.get('active_repair') if kind=='repair' else None
    conclusion=(conclusion or run.get('conclusion') or '').lower()
    if active:
        pr=json.loads(gh(['pr','view',str(task.get('pr_number')),'--repo',repo,'--json','number,state,headRefOid']).stdout)
        new_head=pr.get('headRefOid')
        head_changed=new_head and new_head!=active.get('head_sha')
        task.pop('active_repair',None)
        if conclusion=='success' and head_changed:
            task['status']='in_progress'; finish(task,kind,'repair_completed_new_head',run,conclusion)
        elif head_changed:
            task['status']='in_progress'; finish(task,kind,'repair_failed_but_head_changed',run,conclusion)
        else:
            task['status']='repair_failed' if conclusion!='success' else 'repair_no_output'
            outcome='repair_failure_no_new_head' if conclusion!='success' else 'repair_success_no_new_head'
            finish(task,kind,outcome,run,conclusion)
            state['blocked'][fp]={'reason':outcome,'attempts':state['attempted'].get(fp,{}).get('count',0),'release':task.get('release'),'run_id':int(run_id),'run_url':run.get('url')}
            statestore.upsert_blocked_issue(repo,fp,task.get('release') or {'tag':fp,'asset_digest':''},state['attempted'].get(fp,{}).get('count',0),False)
    else:
        pr=statestore.open_pr_for_fingerprint(repo,fp)
        if conclusion=='success':
            if pr:
                task['status']='in_progress'; task['pr_number']=pr['number']; finish(task,kind,'agent_completed_pr',run,conclusion)
            else:
                task['status']='no_output'; finish(task,kind,'agent_success_no_pr',run,conclusion)
        else:
            task['status']='failed'; finish(task,kind,'agent_failure_no_pr',run,conclusion)
    state['tasks'][fp]=task
    statestore.save_remote(repo,state,blob,f'Reconcile maintenance reservation {reservation_id}')
    print(json.dumps({'reconciled':True,'fingerprint':fp,'kind':kind,'status':task['status'],'outcome':task['terminal_outcome']}))
    return 0

def main():
    repo=os.environ.get('GH_REPO') or os.environ.get('GITHUB_REPOSITORY')
    run_id=os.environ.get('RUN_ID')
    conclusion=os.environ.get('RUN_CONCLUSION','')
    if not repo or not run_id:
        print('repository or run id missing'); return 0
    try: return reconcile(repo,int(run_id),conclusion)
    except Exception as e:
        print('reservation reconciliation failed closed: '+str(e),file=sys.stderr); return 1
if __name__=='__main__': sys.exit(main())
