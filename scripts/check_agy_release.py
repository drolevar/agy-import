#!/usr/bin/env python3
"""Deterministic upstream-release detector/state machine for maintenance dispatch."""
import argparse, json, os, subprocess, sys, urllib.request
from pathlib import Path

STATE=Path('.github/maintenance/state.json')
API='https://api.github.com/repos/google-antigravity/antigravity-cli/releases'

def load(path, default):
    try: return json.loads(path.read_text())
    except Exception: return default

def save(path, value):
    path.parent.mkdir(parents=True,exist_ok=True); path.write_text(json.dumps(value,indent=2,sort_keys=True)+'\n')

def main():
    p=argparse.ArgumentParser(); p.add_argument('--dry-run',action='store_true'); p.add_argument('--repository',default='drolevar/agy-import'); args=p.parse_args()
    request=urllib.request.Request(API,headers={'Accept':'application/vnd.github+json','User-Agent':'agy-import-maintenance'})
    releases=json.load(urllib.request.urlopen(request,timeout=30))
    stable=next((r for r in releases if not r.get('draft') and not r.get('prerelease')),None)
    if not stable: print('no stable upstream release'); return 0
    asset=next((a for a in stable['assets'] if a['name']=='agy_cli_linux_x64.tar.gz'),None)
    if not asset: print('latest stable release lacks linux x64 asset'); return 1
    identity={'tag':stable['tag_name'],'version':stable['tag_name'].lstrip('v'),'asset_name':asset['name'],'asset_digest':asset.get('digest',''),'asset_url':asset['browser_download_url'],'published_at':stable['published_at']}
    fingerprint=identity['tag']+':'+identity['asset_digest']
    state=load(STATE,{'schema_version':1,'observed':{},'attempted':{},'certified':{},'published':{},'blocked':{}})
    state['observed'][fingerprint]=identity
    save(STATE,state)
    profiles=load(Path('compatibility/certified-builds.json'),{'builds':[]})
    certified=any(b.get('version')==identity['version'] and b.get('archive_sha256')==identity['asset_digest'].removeprefix('sha256:') for b in profiles['builds'])
    if certified:
        state['certified'][fingerprint]=identity; save(STATE,state); print(json.dumps({'action':'none','reason':'already certified','release':identity})); return 0
    attempts=state['attempted'].get(fingerprint,{}).get('count',0)
    if attempts>=3:
        print(json.dumps({'action':'blocked','reason':'retry budget exhausted','attempts':attempts,'release':identity})); return 2
    branch='maintenance/agy-'+identity['version'].replace('.','-')
    token=os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if token:
        cp=subprocess.run(['gh','pr','list','--repo',args.repository,'--state','open','--head',branch,'--json','number'],capture_output=True,text=True,env={**os.environ,'GH_TOKEN':token})
        if cp.returncode==0 and json.loads(cp.stdout or '[]'):
            print(json.dumps({'action':'none','reason':'active maintenance PR exists','branch':branch})); return 0
    result={'action':'dispatch','release':identity,'fingerprint':fingerprint,'attempt':attempts+1,'branch':branch,'dry_run':args.dry_run}
    print(json.dumps(result,indent=2))
    if args.dry_run: return 0
    state['attempted'][fingerprint]={'count':attempts+1,'last_release':identity}; save(STATE,state)
    cp=subprocess.run(['gh','workflow','run','agy-maintenance.lock.yml','--repo',args.repository,'--ref','main','-f',f"release_tag={identity['tag']}",'-f',f"release_digest={identity['asset_digest']}",'-f',f"attempt={attempts+1}"],capture_output=True,text=True)
    print(cp.stdout,end=''); print(cp.stderr,end='',file=sys.stderr)
    return cp.returncode
if __name__=='__main__': sys.exit(main())
