#!/usr/bin/env python3
"""Guarded auto-merge decision for trusted same-repository maintenance PRs."""
import json, os, subprocess, sys
REQUIRED_CHECKS={'maintenance-gate','test'}
COPILOT='copilot-pull-request-reviewer[bot]'

def gh(args,check=True):
    cp=subprocess.run(['gh',*args],capture_output=True,text=True)
    if check and cp.returncode: raise RuntimeError(cp.stderr or cp.stdout)
    return cp

def check_successes(pr):
    result={}
    for item in pr.get('statusCheckRollup',[]):
        name=item.get('name') or item.get('context') or ''
        conclusion=(item.get('conclusion') or item.get('state') or '').upper()
        if name: result[name]=conclusion
    return result

def main():
    repo=os.environ.get('GH_REPO') or os.environ.get('GITHUB_REPOSITORY')
    number=os.environ.get('PR_NUMBER')
    if not repo or not number: print('repository or PR number missing'); return 0
    fields='id,number,state,isDraft,baseRefName,headRefName,headRefOid,headRepository,headRepositoryOwner,statusCheckRollup'
    pr=json.loads(gh(['pr','view',number,'--repo',repo,'--json',fields]).stdout)
    owner,name=repo.split('/',1)
    reasons=[]
    if pr.get('state')!='OPEN': reasons.append('not open')
    if pr.get('isDraft'): reasons.append('draft')
    if pr.get('baseRefName')!='main': reasons.append('base is not main')
    if not pr.get('headRefName','').startswith('maintenance/agy-'): reasons.append('not a maintenance branch')
    if pr.get('headRepositoryOwner',{}).get('login')!=owner or pr.get('headRepository',{}).get('name')!=name: reasons.append('not same repository')
    if reasons:
        print(json.dumps({'merge':False,'reasons':reasons})); return 0
    head=pr['headRefOid']
    cp=subprocess.run(['python3',os.environ['TRUSTED_POLICY'],os.environ['PR_BASE'],head],capture_output=True,text=True)
    if cp.returncode:
        print('trusted path policy failed:\n'+cp.stdout+cp.stderr); return 0
    reviews=json.loads(gh(['api',f'repos/{repo}/pulls/{number}/reviews','--paginate']).stdout)
    current=[r for r in reviews if r.get('commit_id')==head and r.get('state') in {'APPROVED','CHANGES_REQUESTED'}]
    requested=[r for r in current if r.get('state')=='CHANGES_REQUESTED']
    approved=[r for r in current if r.get('state')=='APPROVED' and r.get('user',{}).get('login')==COPILOT]
    checks=check_successes(pr)
    missing=[]; bad=[]
    for required in REQUIRED_CHECKS:
        matches=[v for k,v in checks.items() if k==required]
        if not matches: missing.append(required)
        elif not any(v in {'SUCCESS','NEUTRAL'} for v in matches): bad.append((required,matches))
    pending=[(k,v) for k,v in checks.items() if v in {'PENDING','QUEUED','IN_PROGRESS','WAITING','EXPECTED',''}]
    decision={'merge':False,'head':head,'copilot_current_approval':bool(approved),'current_changes_requested':len(requested),'missing_required_checks':missing,'bad_required_checks':bad,'pending_checks':pending}
    print(json.dumps(decision,indent=2,sort_keys=True))
    if requested or not approved or missing or bad or pending: return 0
    query='mutation($id:ID!,$sha:GitObjectID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:SQUASH,expectedHeadOid:$sha}){pullRequest{number autoMergeRequest{enabledAt}}}}'
    cp=gh(['api','graphql','-f',f'query={query}','-f',f'id={pr["id"]}','-f',f'sha={head}'],check=False)
    print(cp.stdout,end=''); print(cp.stderr,end='',file=sys.stderr)
    return cp.returncode
if __name__=='__main__': sys.exit(main())
