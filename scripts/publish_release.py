#!/usr/bin/env python3
"""Retry-safe GitHub release publication for helper maintenance releases."""
import argparse, hashlib, json, os, subprocess, sys, tempfile
from pathlib import Path

def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''): h.update(chunk)
    return h.hexdigest()

def run(args, check=True, mutation=False, dry_run=False):
    if mutation and dry_run:
        return subprocess.CompletedProcess(args,0,'DRY-RUN: '+ ' '.join(args)+'\n','')
    cp=subprocess.run(args,capture_output=True,text=True)
    if check and cp.returncode:
        raise RuntimeError(f"command failed: {' '.join(args)}\n{cp.stderr}")
    return cp

def gh_json(args, missing_ok=False, dry_run=False):
    cp=run(['gh',*args],check=not missing_ok,dry_run=dry_run)
    if cp.returncode and missing_ok: return None
    try: return json.loads(cp.stdout)
    except Exception as e: raise RuntimeError(f'invalid gh JSON for {args}: {e}\n{cp.stdout}\n{cp.stderr}')

def peeled_tag(repo, tag):
    ref=gh_json(['api',f'repos/{repo}/git/refs/tags/{tag}'],missing_ok=True)
    if not ref: return None
    obj=ref.get('object',{})
    if obj.get('type')=='commit': return obj.get('sha')
    if obj.get('type')=='tag':
        annotated=gh_json(['api',f'repos/{repo}/git/tags/{obj.get("sha")}'])
        return annotated.get('object',{}).get('sha')
    raise RuntimeError(f'unexpected tag object for {tag}: {obj}')

def is_ancestor(ancestor, descendant):
    cp=subprocess.run(['git','merge-base','--is-ancestor',ancestor,descendant],capture_output=True)
    return cp.returncode==0

def expected_assets(asset_dir, commit, tag):
    root=Path(asset_dir)
    assets=[]
    archives=[]
    for path in sorted(root.iterdir()):
        if path.is_file() and (path.name.endswith('.tar.gz') or path.name in {'SHA256SUMS','compatibility-manifest.json'}):
            assets.append(path)
        if path.is_file() and path.name.endswith('.tar.gz'):
            archives.append(path)
    if not assets or not archives: raise RuntimeError('no release assets were built')
    sums_path=root/'SHA256SUMS'
    if not sums_path.exists(): raise RuntimeError('SHA256SUMS is missing')
    sums={}
    for line in sums_path.read_text().splitlines():
        parts=line.split()
        if len(parts)>=2: sums[parts[-1]]=parts[0]
    for archive in archives:
        if sums.get(archive.name)!=sha256(archive):
            raise RuntimeError(f'archive {archive.name} does not match SHA256SUMS')
    manifest_path=root/'compatibility-manifest.json'
    if not manifest_path.exists(): raise RuntimeError('compatibility manifest is missing')
    manifest=json.loads(manifest_path.read_text())
    if manifest.get('commit_sha')!=commit:
        raise RuntimeError(f'compatibility manifest commit {manifest.get("commit_sha")} does not match artifact commit {commit}')
    if tag.startswith('helper/v') and manifest.get('helper_version') and manifest.get('helper_version')!=tag.removeprefix('helper/v'):
        raise RuntimeError('compatibility manifest helper version does not match release tag')
    return assets


def manifest_targetset(manifest):
    targets=[]
    for build in manifest.get('certified_agy_builds',[]):
        targets.append((build.get('release_tag') or build.get('version'),build.get('archive_sha256'),build.get('os'),build.get('arch'),build.get('effective_binary_sha256')))
    return sorted(targets)

def attached_release_manifest(args):
    with tempfile.TemporaryDirectory() as tmp:
        cp=run(['gh','release','download',args.tag,'--repo',args.repo,'--pattern','compatibility-manifest.json','--dir',tmp,'--clobber'],check=True,dry_run=False)
        path=Path(tmp)/'compatibility-manifest.json'
        if not path.exists(): raise RuntimeError('published release does not contain compatibility-manifest.json')
        return json.loads(path.read_text())

def record_publication_state(args, publication_commit=None, manifest=None):
    if args.dry_run or os.environ.get('RECORD_MAINTENANCE_STATE')!='true':
        return
    import check_agy_release as statestore
    if manifest is None:
        manifest_path=Path(args.assets_dir)/'compatibility-manifest.json'
        manifest=json.loads(manifest_path.read_text())
    statestore.ensure_state_branch(args.repo)
    state,blob=statestore.remote_state(args.repo)
    for build in manifest.get('certified_agy_builds',[]):
        version=build.get('release_tag') or build.get('version')
        digest=build.get('archive_sha256')
        if not version or not digest: continue
        fingerprint=f'{version}:{digest}'
        state['published'][fingerprint]={'helper_version':manifest.get('helper_version'),'helper_tag':args.tag,'commit_sha':publication_commit or args.commit,'agy_build':build}
    statestore.save_remote(args.repo,state,blob,f'Record publication {args.tag}')

def publish(args):
    commit=args.commit
    tagsha=peeled_tag(args.repo,args.tag)
    if tagsha and tagsha != commit and not is_ancestor(tagsha,commit):
        raise RuntimeError(f'tag {args.tag} points at conflicting commit {tagsha}, expected {commit}')
    assets=expected_assets(args.assets_dir,commit,args.tag)
    release=gh_json(['release','view',args.tag,'--repo',args.repo,'--json','tagName,isDraft,targetCommitish,assets'],missing_ok=True)
    if release and not release.get('isDraft'):
        if tagsha==commit or (tagsha and is_ancestor(tagsha,commit)):
            attached=attached_release_manifest(args)
            local=json.loads((Path(args.assets_dir)/'compatibility-manifest.json').read_text())
            if manifest_targetset(attached)!=manifest_targetset(local):
                raise RuntimeError(f'helper version reuse conflict: published release {args.tag} at {tagsha} contains different certified AGY targets; increment the helper version instead of treating this as a no-op')
            record_publication_state(args,tagsha,attached)
            print(json.dumps({'status':'already_published','tag':args.tag,'target':tagsha}))
            return 0
        raise RuntimeError(f'published release {args.tag} has conflicting target {tagsha}')
    if release and release.get('isDraft'):
        if tagsha and tagsha != commit:
            raise RuntimeError(f'unfinished draft tag {args.tag} points at {tagsha}, not artifact commit {commit}; recover using the original commit')
        if not tagsha and release.get('targetCommitish') != commit:
            raise RuntimeError(f'unfinished draft target {release.get("targetCommitish")} does not match artifact commit {commit}; recover using the original commit')
    if not release:
        if tagsha and tagsha != commit:
            raise RuntimeError(f'preexisting tag {args.tag} points at {tagsha}, not requested target {commit}')
        cp=run(['gh','release','create',args.tag,'--repo',args.repo,'--draft','--target',commit,'--title',args.title,'--notes-file',args.notes],check=True,mutation=True,dry_run=args.dry_run)
        print(cp.stdout,end='')
        release={'assets':[],'isDraft':True}
    existing={a.get('name'):a for a in release.get('assets',[])}
    with tempfile.TemporaryDirectory() as tmp:
        for asset in assets:
            name=asset.name
            want=sha256(asset)
            if name in existing:
                cp=run(['gh','release','download',args.tag,'--repo',args.repo,'--pattern',name,'--dir',tmp,'--clobber'],check=True,dry_run=False)
                got=sha256(Path(tmp)/name)
                if got!=want: raise RuntimeError(f'existing draft asset {name} digest {got} conflicts with expected {want}; refusing to overwrite')
                print(f'verified existing asset {name}')
            else:
                cp=run(['gh','release','upload',args.tag,str(asset),'--repo',args.repo],check=True,mutation=True,dry_run=args.dry_run)
                print(cp.stdout,end='')
    refreshed=gh_json(['release','view',args.tag,'--repo',args.repo,'--json','assets'],missing_ok=args.dry_run)
    if refreshed:
        names={a.get('name') for a in refreshed.get('assets',[])}
        missing=[a.name for a in assets if a.name not in names]
        if missing: raise RuntimeError('draft release is incomplete after upload; missing '+','.join(missing))
    cp=run(['gh','release','edit',args.tag,'--repo',args.repo,'--draft=false'],check=True,mutation=True,dry_run=args.dry_run)
    print(cp.stdout,end='')
    record_publication_state(args,commit)
    print(json.dumps({'status':'published' if not args.dry_run else 'dry_run_complete','tag':args.tag,'target':commit,'assets':[a.name for a in assets]}))
    return 0

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--repo',required=True); p.add_argument('--tag',required=True); p.add_argument('--commit',required=True)
    p.add_argument('--assets-dir',required=True); p.add_argument('--notes',required=True); p.add_argument('--title',required=True)
    p.add_argument('--dry-run',action='store_true')
    args=p.parse_args()
    try: return publish(args)
    except Exception as e:
        print('publication failed: '+str(e),file=sys.stderr); return 1
if __name__=='__main__': sys.exit(main())
