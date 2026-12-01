#!/usr/bin/env python3
"""Guarded auto-merge decision for trusted same-repository maintenance PRs."""
import json, os, subprocess, sys
REQUIRED_CHECKS={'maintenance-gate','test'}
COPILOT='copilot-pull-request-reviewer[bot]'
PR_FIELDS='id,number,state,isDraft,baseRefName,headRefName,headRefOid,headRepository,headRepositoryOwner,statusCheckRollup,mergeStateStatus,mergeable,mergedAt,mergeCommit'
DEFERRED_STATES={'BLOCKED','BEHIND','UNSTABLE'}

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

def read_pr(repo,number):
    return json.loads(gh(['pr','view',number,'--repo',repo,'--json',PR_FIELDS]).stdout)

def report(outcome,pr,merged=False,**details):
    print(json.dumps({'merge':merged,'outcome':outcome,'head':pr.get('headRefOid'),
                      'merge_commit':(pr.get('mergeCommit') or {}).get('oid'),
                      **details},sort_keys=True))

def confirmed_merge(pr,head):
    return bool(pr and (pr.get('merged') is True or pr.get('state')=='MERGED')
                and pr.get('headRefOid')==head
                and (pr.get('mergeCommit') or {}).get('oid'))

def mutation_pr(cp,operation):
    try:
        payload=json.loads(cp.stdout)
    except (TypeError,ValueError):
        return None
    if cp.returncode or not isinstance(payload,dict) or payload.get('errors'):
        return None
    data=payload.get('data') or {}
    result=data.get(operation) if isinstance(data,dict) else None
    return result.get('pullRequest') if isinstance(result,dict) else None

def merge_ready_pr(repo,number,pr,head):
    query='mutation($id:ID!,$sha:GitObjectID!){mergePullRequest(input:{pullRequestId:$id,mergeMethod:SQUASH,expectedHeadOid:$sha}){pullRequest{number merged mergedAt headRefOid mergeCommit{oid}}}}'
    cp=gh(['api','graphql','-f',f'query={query}','-f',f'id={pr["id"]}','-f',f'sha={head}'],check=False)
    print(cp.stdout); print(cp.stderr,end='',file=sys.stderr)
    result=mutation_pr(cp,'mergePullRequest')
    if confirmed_merge(result,head):
        report('merged_by_controller',result,merged=True)
        return 0
    # The mutation may have committed despite a lost response. Never issue a
    # second mutation here or replace the expected head with a newly read SHA.
    try:
        observed=read_pr(repo,number)
    except (RuntimeError,OSError,ValueError) as exc:
        report('uncertain',pr,reason=str(exc))
        return cp.returncode or 1
    if confirmed_merge(observed,head):
        report('recovered_merge',observed,merged=True)
        return 0
    report('refused',observed,expected_head=head,state=observed.get('state'),
           reason='merge was not confirmed at the accepted head')
    return cp.returncode or 1

def enable_deferred_merge(pr,head):
    query='mutation($id:ID!,$sha:GitObjectID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:SQUASH,expectedHeadOid:$sha}){pullRequest{number autoMergeRequest{enabledAt}}}}'
    cp=gh(['api','graphql','-f',f'query={query}','-f',f'id={pr["id"]}','-f',f'sha={head}'],check=False)
    print(cp.stdout); print(cp.stderr,end='',file=sys.stderr)
    result=mutation_pr(cp,'enablePullRequestAutoMerge')
    if result and (result.get('autoMergeRequest') or {}).get('enabledAt'):
        report('deferred',pr)
        return 0
    report('refused',pr,reason='deferred auto-merge was not confirmed')
    return cp.returncode or 1

def main():
    repo=os.environ.get('GH_REPO') or os.environ.get('GITHUB_REPOSITORY')
    number=os.environ.get('PR_NUMBER')
    if not repo or not number: print('repository or PR number missing'); return 0
    pr=read_pr(repo,number)
    if pr.get('state')=='MERGED':
        report('already_merged',pr)
        return 0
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
    state=pr.get('mergeStateStatus')
    if pr.get('mergeable')!='MERGEABLE':
        report('not_ready',pr,mergeable=pr.get('mergeable'),merge_state=state)
        return 0
    if state=='CLEAN':
        return merge_ready_pr(repo,number,pr,head)
    if state in DEFERRED_STATES:
        return enable_deferred_merge(pr,head)
    report('not_ready',pr,mergeable=pr.get('mergeable'),merge_state=state)
    return 0
if __name__=='__main__': sys.exit(main())
