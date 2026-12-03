#!/usr/bin/env python3
"""Retry-safe GitHub release publication for helper maintenance releases."""
import argparse, hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path
from urllib.parse import quote

import release_bundle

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
    cp=run(['gh',*args],check=False,dry_run=dry_run)
    if cp.returncode:
        # Authentication, network, and rate-limit failures are not absence.
        if missing_ok and re.search(r'\bHTTP 404\b',cp.stderr): return None
        raise RuntimeError(f"GitHub read failed: {' '.join(args)}\n{cp.stderr}")
    try: return json.loads(cp.stdout)
    except Exception as e: raise RuntimeError(f'invalid gh JSON for {args}: {e}\n{cp.stdout}\n{cp.stderr}')

def peeled_tag(repo, tag):
    ref=gh_json(['api',f'repos/{repo}/git/refs/tags/{tag}'],missing_ok=True)
    if not ref: return None
    obj=ref.get('object',{})
    for _ in range(10):
        if obj.get('type')=='commit': return obj.get('sha')
        if obj.get('type')!='tag': break
        annotated=gh_json(['api',f'repos/{repo}/git/tags/{obj.get("sha")}'])
        obj=annotated.get('object',{})
    raise RuntimeError(f'unexpected tag object for {tag}: {obj}')

def is_ancestor(ancestor, descendant):
    cp=subprocess.run(['git','merge-base','--is-ancestor',ancestor,descendant],capture_output=True)
    return cp.returncode==0

def expected_assets(asset_dir, commit, tag, repository=None):
    try:
        assets,_=release_bundle.validate_bundle(asset_dir,commit,tag,repository)
        return assets
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise RuntimeError(f'invalid release bundle: {error}') from error


def release_info(repo,tag,missing_ok=False):
    result=gh_json(['api',f'repos/{repo}/releases/tags/{quote(tag,safe="")}'],missing_ok=True)
    if result is None:
        # The REST tag endpoint only finds published releases. Look up a draft
        # by its pending tag, as gh release does, then get its asset inventory.
        owner,name=repo.split('/',1)
        query=('query($owner:String!,$name:String!,$tag:String!){repository(owner:$owner,name:$name)'
               '{release(tagName:$tag){databaseId}}}')
        payload=gh_json(['api','graphql','-f',f'query={query}','-f',f'owner={owner}',
                         '-f',f'name={name}','-f',f'tag={tag}'])
        repository=(payload.get('data') or {}).get('repository')
        if payload.get('errors') or not isinstance(repository,dict) or 'release' not in repository:
            raise RuntimeError('could not verify pending release tag')
        candidate=repository['release']
        if candidate is None:
            if missing_ok: return None
            raise RuntimeError(f'release {tag} not found')
        release_id=candidate.get('databaseId')
        if type(release_id) is not int or release_id<1:
            raise RuntimeError('pending release has no valid database ID')
        result=gh_json(['api',f'repos/{repo}/releases/{release_id}'])
        if result.get('id')!=release_id or result.get('tag_name')!=tag:
            raise RuntimeError('pending release ID or tag mismatch')
    # Normalize API and existing controller-test shapes in one place.
    return {**result,'isDraft':result.get('isDraft',result.get('draft')),
            'targetCommitish':result.get('targetCommitish',result.get('target_commitish'))}


def download_asset(repo,tag,name,directory):
    run(['gh','release','download',tag,'--repo',repo,'--pattern',name,'--dir',str(directory),'--clobber'])
    path=Path(directory)/name
    if not path.is_file(): raise RuntimeError(f'release is missing asset {name}')
    return path


def verify_published_release(repo,tag,expected_commit=None,expected_fingerprint=None,release=None,tagsha=None,
                             expected_asset_hashes=None):
    """Return (peeled commit, verified manifest), without writing durable state.

    Schema 1 is accepted only for already-published historical assets. New or
    unfinished releases always require the complete trusted schema-2 bundle.
    """
    tagsha=tagsha or peeled_tag(repo,tag)
    if not tagsha or not re.fullmatch(r'[0-9a-f]{40}',tagsha):
        raise RuntimeError('published release has no materialized commit tag')
    if expected_commit and tagsha!=expected_commit:
        raise RuntimeError(f'published tag {tag} commit {tagsha} differs from expected {expected_commit}')
    release=release if release is not None else release_info(repo,tag)
    if not release or release.get('isDraft') is not False:
        raise RuntimeError('release is not published')
    names=[asset.get('name') for asset in release.get('assets',[])]
    if len(names)!=len(set(names)) or 'compatibility-manifest.json' not in names:
        raise RuntimeError('published release asset inventory is incomplete or duplicated')
    with tempfile.TemporaryDirectory() as tmp:
        manifest=release_bundle.read_json(download_asset(repo,tag,'compatibility-manifest.json',tmp))
        if manifest.get('commit_sha')!=tagsha:
            raise RuntimeError('published manifest commit differs from peeled tag')
        version=manifest.get('helper_version')
        if tag!=f'helper/v{version}': raise RuntimeError('published manifest helper version differs from tag')
        archive=release_bundle.archive_name(version)
        expected={archive,'SHA256SUMS','compatibility-manifest.json'}
        if manifest.get('schema_version')==2: expected.add('certification-evidence.json')
        elif manifest.get('schema_version')!=1: raise RuntimeError('unsupported published manifest schema')
        if set(names)!=expected: raise RuntimeError('published release has missing or unexpected assets')
        for name in sorted(expected-{'compatibility-manifest.json'}):
            download_asset(repo,tag,name,tmp)
        if manifest.get('schema_version')==2:
            _,manifest=release_bundle.validate_bundle(tmp,tagsha,tag,repo)
        else:
            # Grandfather the commissioned format, whose sums covered only the
            # archive. Never use this path to create or finish a draft release.
            sums=(Path(tmp)/'SHA256SUMS').read_text().splitlines()
            if sums!=[f'{sha256(Path(tmp)/archive)}  {archive}']:
                raise RuntimeError('historical published archive does not match SHA256SUMS')
            if not manifest.get('certified_agy_builds'):
                raise RuntimeError('historical published manifest has no certified targets')
        if expected_asset_hashes is not None:
            if set(expected_asset_hashes)!=expected or any(
                    expected_asset_hashes[name]!=sha256(Path(tmp)/name) for name in expected):
                raise RuntimeError('published assets differ from the pinned frozen bundle')
        if expected_fingerprint and not any(
                f'{build.get("release_tag") or build.get("version")}:{build.get("archive_sha256")}'==expected_fingerprint
                for build in manifest.get('certified_agy_builds',[])):
            raise RuntimeError('published manifest does not contain the requested fingerprint')
        return tagsha,manifest


def manifest_targetset(manifest):
    targets=[]
    for build in manifest.get('certified_agy_builds',[]):
        targets.append((build.get('release_tag') or build.get('version'),build.get('archive_sha256'),build.get('os'),build.get('arch'),build.get('effective_binary_sha256')))
    return sorted(targets)

def attached_release_manifest(args):
    return verify_published_release(args.repo,args.tag)[1]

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
    assets=expected_assets(args.assets_dir,commit,args.tag,args.repo)
    release=release_info(args.repo,args.tag,missing_ok=True)
    if release and not release.get('isDraft'):
        if tagsha==commit or (tagsha and is_ancestor(tagsha,commit)):
            _,attached=verify_published_release(args.repo,args.tag,release=release,tagsha=tagsha)
            local=json.loads((Path(args.assets_dir)/'compatibility-manifest.json').read_text())
            if manifest_targetset(attached)!=manifest_targetset(local):
                raise RuntimeError(f'helper version reuse conflict: published release {args.tag} at {tagsha} contains different certified AGY targets; increment the helper version instead of treating this as a no-op')
            if tagsha==commit and attached.get('schema_version')==2 and attached!=local:
                raise RuntimeError('published bundle differs from this retry; restore the original frozen artifact')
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
    expected_names={asset.name for asset in assets}
    if set(existing)-expected_names:
        raise RuntimeError('unfinished draft contains unexpected assets; refusing publication')
    with tempfile.TemporaryDirectory() as tmp:
        verified=set()
        for asset in assets:
            name=asset.name
            want=sha256(asset)
            if name in existing:
                got=sha256(download_asset(args.repo,args.tag,name,tmp))
                if got!=want: raise RuntimeError(f'existing draft asset {name} digest {got} conflicts with expected {want}; refusing to overwrite')
                verified.add(name)
                print(f'verified existing asset {name}')
            else:
                cp=run(['gh','release','upload',args.tag,str(asset),'--repo',args.repo],check=True,mutation=True,dry_run=args.dry_run)
                print(cp.stdout,end='')
        refreshed=release_info(args.repo,args.tag,missing_ok=args.dry_run)
        if refreshed:
            names=[a.get('name') for a in refreshed.get('assets',[])]
            if len(names)!=len(set(names)) or set(names)!=expected_names:
                raise RuntimeError('draft release is incomplete or has unexpected assets after upload')
            # Confirm new uploads too; a listing of names is not integrity proof.
            for asset in assets:
                if asset.name not in verified:
                    got=sha256(download_asset(args.repo,args.tag,asset.name,tmp))
                    if got!=sha256(asset): raise RuntimeError(f'uploaded asset {asset.name} digest mismatch')
        elif not args.dry_run:
            raise RuntimeError('draft release disappeared after upload')
    cp=run(['gh','release','edit',args.tag,'--repo',args.repo,'--draft=false'],check=True,mutation=True,dry_run=args.dry_run)
    print(cp.stdout,end='')
    if not args.dry_run:
        actual,manifest=verify_published_release(args.repo,args.tag,expected_commit=commit)
        record_publication_state(args,actual,manifest)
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
