"""Verify a PR's immutable native CI bundle without executing PR code."""
import re
import tempfile
from pathlib import Path

import maintenance_automerge
import publication_lifecycle as artifacts
import release_bundle as bundle


def candidate_review_evidence(repo, fp, pr, snapshot):
    require = artifacts.require
    head = pr['headRefOid']
    check = maintenance_automerge.current_checks(pr).get('test', {})
    url = re.fullmatch(re.escape(f'https://github.com/{repo}/actions/runs/') +
                       r'([1-9]\d*)/job/([1-9]\d*)', check.get('detailsUrl', ''))
    require(url and maintenance_automerge.check_status(check) == 'SUCCESS',
            'current native check has no successful Actions job')
    run_id, job_id = map(int, url.groups())
    run = artifacts.api(repo, f'actions/runs/{run_id}')
    require(run.get('id') == run_id and run.get('event') == 'pull_request'
            and run.get('path') == '.github/workflows/helper.yml'
            and run.get('conclusion') == 'success' and run.get('head_sha') == head
            and (run.get('head_repository') or {}).get('full_name') == repo,
            'native run is not the successful same-repository PR head')
    associations = [p['base']['sha'] for p in run['pull_requests']
                    if p['number'] == pr['number'] and p['head']['sha'] == head
                    and p['base']['ref'] == 'main']
    require(len(associations) == 1, 'native run lacks the exact PR association')
    job = artifacts.api(repo, f'actions/jobs/{job_id}')
    require(job['run_id'] == run_id and job['run_attempt'] == run['run_attempt']
            and job['name'] == 'test' and job['conclusion'] == 'success',
            'native job does not match the successful run attempt')
    candidates = [a for a in artifacts.pages(repo, f'actions/runs/{run_id}/artifacts', 'artifacts')
                  if a['name'] == 'certified-helper-candidate' and not a['expired']]
    require(len(candidates) == 1, 'expected one current certified helper candidate')
    artifact, = candidates
    require(artifact['workflow_run']['id'] == run_id and artifact['workflow_run']['head_sha'] == head
            and 0 < artifact['size_in_bytes'] <= artifacts.MAX_ARTIFACT_BYTES
            and re.fullmatch(r'sha256:[0-9a-f]{64}', artifact['digest']),
            'candidate artifact identity mismatch')
    version = snapshot['intent']['helper_version']
    with tempfile.TemporaryDirectory() as tmp:
        archive, files = Path(tmp)/'candidate.zip', Path(tmp)/'bundle'
        artifacts.fetch_zip(repo, artifact['id'], archive)
        artifacts.extract_zip(archive, files, artifact['digest'], version)
        commit = bundle.read_json(files / bundle.MANIFEST)['commit_sha']
        _, manifest = bundle.validate_bundle(files, commit, f'helper/v{version}', repo, run_id)
    require(manifest['provenance']['run_attempt'] == run['run_attempt'], 'candidate run attempt mismatch')
    parents = artifacts.api(repo, f'git/commits/{commit}')['parents']
    require([parent['sha'] for parent in parents] == [associations[0], head],
            'candidate was not certified on the PR test merge')
    require(any(f"{b['release_tag']}:{b['archive_sha256']}" == fp for b in manifest['certified_agy_builds']),
            'candidate lacks the requested exact native build')
    return {'head': head, 'commit': commit, 'helper_version': version, 'run_id': run_id,
            'run_attempt': run['run_attempt'], 'artifact_id': artifact['id'], 'digest': artifact['digest']}


def review_comment(repo, fp, evidence):
    run = f"https://github.com/{repo}/actions/runs/{evidence['run_id']}"
    return (f"Native certification passed for PR head `{evidence['head']}` on test merge "
            f"`{evidence['commit']}`. The controller verified helper `{evidence['helper_version']}` "
            f"and AGY fingerprint `{fp}` against the controlled-provider evidence in the "
            f"[certified helper candidate]({run}/artifacts/{evidence['artifact_id']}). "
            f"Artifact digest: `{evidence['digest']}`. "
            f"[Certification attempt {evidence['run_attempt']}]({run}/attempts/{evidence['run_attempt']}).")
