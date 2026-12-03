#!/usr/bin/env python3
"""Bounded publication reservations and immutable certification-artifact recovery.

Only the trusted maintenance controller allocates release runs. A release run
must claim its persisted reservation before certifying or publishing. Artifacts
are selected by trusted run identity, pinned by ID and SHA-256, and never rebuilt
after a successful certification bundle has been frozen.
"""

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from urllib.parse import quote
import zipfile

import check_agy_release as statestore
import publish_release
import release_bundle

MAX_ATTEMPTS = 3
MAX_ASSOCIATION_CHECKS = 3
MAX_ARTIFACT_BYTES = 600 * 1024 * 1024
WORKFLOW = '.github/workflows/release.yml'
RUN_PREFIX = 'agy-release-reservation:'
ACTIVE_RUN_STATUSES = {'queued', 'in_progress', 'waiting', 'requested', 'pending'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def gh(args, check=True):
    return statestore.gh(args, check=check)


def api(repo, suffix, missing_ok=False):
    response = gh(['api', f'repos/{repo}/{suffix}'], check=False)
    if response.returncode:
        if missing_ok and re.search(r'\bHTTP 404\b', response.stderr or ''):
            return None
        raise RuntimeError('publication metadata unavailable: ' +
                           (response.stderr or response.stdout or 'GitHub API failed').strip())
    return json.loads(response.stdout)


def pages(repo, suffix, key):
    values = []
    separator = '&' if '?' in suffix else '?'
    for page in range(1, 11):
        result = api(repo, f'{suffix}{separator}per_page=100&page={page}')
        rows = result.get(key)
        require(isinstance(rows, list), f'invalid GitHub {key} response')
        values.extend(rows)
        if len(rows) < 100:
            return values
    raise RuntimeError(f'publication {key} listing exceeded the bounded scan')


def identity(repo, commit, version=None, fingerprint=None):
    require(isinstance(repo, str) and release_bundle.REPOSITORY.fullmatch(repo), 'invalid repository')
    require(isinstance(commit, str) and release_bundle.COMMIT.fullmatch(commit), 'invalid publication commit')
    if version is not None:
        release_bundle.archive_name(version)
    if fingerprint is not None:
        require(isinstance(fingerprint, str) and
                re.fullmatch(r'[^:\s]+:[0-9a-f]{64}', fingerprint), 'invalid release fingerprint')


def load_record(repo, commit, reservation=None):
    state, blob = statestore.remote_state(repo)
    pipeline = state.get('pipeline')
    require(isinstance(pipeline, dict), 'maintenance pipeline has not been initialized')
    publications = pipeline.get('publications')
    require(isinstance(publications, dict), 'publication state is missing')
    record = publications.get(commit)
    require(isinstance(record, dict), 'publication reservation is missing')
    identity(repo, commit, record.get('helper_version'), record.get('fingerprint'))
    require(record.get('commit_sha') == commit, 'publication record commit mismatch')
    require(pipeline.get('active_fingerprint') == record['fingerprint'],
            'publication does not own the active maintenance slot')
    if reservation is not None:
        require(bool(reservation) and record.get('reservation_id') == reservation,
                'publication reservation was superseded or is unknown')
    return state, blob, record


def save(repo, state, blob, message, dry_run=False):
    if not dry_run:
        statestore.save_remote(repo, state, blob, message)


def reservation_entry(record):
    matches = [entry for entry in record.get('reservations', [])
               if entry.get('reservation_id') == record.get('reservation_id')]
    require(len(matches) == 1, 'publication reservation history is inconsistent')
    return matches[0]


def validate_run(repo, run, reservation, run_id=None):
    require(isinstance(run, dict), 'publication run is missing')
    require(type(run.get('id')) is int and run['id'] > 0, 'publication run ID is invalid')
    if run_id is not None:
        require(run['id'] == int(run_id), 'publication run ID mismatch')
    require(run.get('path') == WORKFLOW and run.get('event') == 'workflow_dispatch',
            'publication run is not the trusted release workflow dispatch')
    require(run.get('head_branch') == 'main', 'publication workflow did not run from main')
    require((run.get('repository') or {}).get('full_name') == repo and
            (run.get('head_repository') or {}).get('full_name') == repo,
            'publication run belongs to another repository')
    require(run.get('display_title') == RUN_PREFIX + reservation,
            'publication run reservation title mismatch')
    return run


def recorded_run(repo, record):
    reservation = record['reservation_id']
    if record.get('run_id'):
        run = api(repo, f'actions/runs/{record["run_id"]}', missing_ok=True)
        return validate_run(repo, run, reservation, record['run_id']) if run else None
    # New reservations cannot match older runs. Limit discovery to the UTC
    # reservation date onward instead of walking an ever-growing run history.
    created = reservation_entry(record).get('created_at', '')[:10]
    require(re.fullmatch(r'\d{4}-\d{2}-\d{2}', created), 'publication reservation date is invalid')
    runs = pages(repo, 'actions/workflows/release.yml/runs?event=workflow_dispatch&created=' +
                 quote('>=' + created, safe=''), 'workflow_runs')
    matches = [run for run in runs if run.get('display_title') == RUN_PREFIX + reservation]
    require(len(matches) <= 1, 'multiple publication runs claim the same reservation')
    return validate_run(repo, matches[0], reservation) if matches else None


def artifact_metadata(repo, artifact_id, source_run, commit, expected_digest=None):
    require(type(artifact_id) is int and artifact_id > 0, 'invalid frozen artifact ID')
    artifact = api(repo, f'actions/artifacts/{artifact_id}', missing_ok=True)
    require(artifact is not None, 'frozen release bundle is unavailable; refusing to rebuild')
    require(artifact.get('id') == artifact_id and artifact.get('name') == f'release-bundle-{commit}',
            'frozen release artifact identity mismatch')
    require(artifact.get('expired') is False, 'frozen release bundle expired; refusing to rebuild')
    require((artifact.get('workflow_run') or {}).get('id') == source_run,
            'frozen release artifact run mismatch')
    digest = artifact.get('digest', '')
    require(isinstance(digest, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', digest),
            'frozen release artifact SHA-256 is missing')
    if expected_digest is not None:
        require(digest == expected_digest, 'frozen release artifact digest changed')
    require(type(artifact.get('size_in_bytes')) is int and
            0 < artifact['size_in_bytes'] <= MAX_ARTIFACT_BYTES, 'invalid release artifact size')
    return artifact


def fetch_zip(repo, artifact_id, destination):
    with Path(destination).open('wb') as output:
        response = subprocess.run(['gh', 'api', f'repos/{repo}/actions/artifacts/{artifact_id}/zip'],
                                  stdout=output, stderr=subprocess.PIPE, check=False)
    if response.returncode:
        error = response.stderr.decode('utf-8', errors='replace')
        raise RuntimeError('frozen release artifact download failed: ' + error.strip())


def extract_zip(archive, destination, expected_digest, version):
    archive, destination = Path(archive), Path(destination)
    require(0 < archive.stat().st_size <= MAX_ARTIFACT_BYTES, 'invalid artifact archive size')
    require(publish_release.sha256(archive) == expected_digest.removeprefix('sha256:'),
            'downloaded artifact ZIP digest mismatch')
    expected = {release_bundle.archive_name(version), release_bundle.MANIFEST,
                release_bundle.EVIDENCE, release_bundle.SUMS}
    with zipfile.ZipFile(archive) as zipped:
        entries = zipped.infolist()
        require(len(entries) == 4 and {entry.filename for entry in entries} == expected,
                'artifact must contain exactly the four flat release bundle files')
        require(sum(entry.file_size for entry in entries) <= MAX_ARTIFACT_BYTES,
                'artifact uncompressed size exceeds limit')
        destination.mkdir()
        for entry in entries:
            mode = (entry.external_attr >> 16) & 0o170000
            require(not entry.is_dir() and mode in {0, stat.S_IFREG} and
                    not (entry.flag_bits & 1), 'artifact contains a non-regular or encrypted entry')
            with zipped.open(entry) as source, (destination / entry.filename).open('xb') as output:
                shutil.copyfileobj(source, output)


def verified_download(repo, commit, record, artifact, directory):
    with tempfile.TemporaryDirectory() as temporary:
        archive = Path(temporary) / 'artifact.zip'
        fetch_zip(repo, artifact['id'], archive)
        extract_zip(archive, directory, artifact['digest'], record['helper_version'])
    _, manifest = release_bundle.validate_bundle(
        directory, commit, f'helper/v{record["helper_version"]}', repo,
        (artifact.get('workflow_run') or {})['id'])
    require(any(f'{build.get("release_tag") or build.get("version")}:{build.get("archive_sha256")}' ==
                record['fingerprint'] for build in manifest['certified_agy_builds']),
            'frozen bundle does not contain the active release fingerprint')
    return manifest


def frozen_hashes(commit, record):
    bundle = record.get('bundle')
    require(isinstance(bundle, dict), 'no frozen release bundle has been pinned')
    require(bundle.get('commit_sha') == commit and bundle.get('helper_version') == record['helper_version'],
            'frozen release bundle record identity mismatch')
    expected = {release_bundle.archive_name(record['helper_version']), release_bundle.MANIFEST,
                release_bundle.EVIDENCE, release_bundle.SUMS}
    hashes = bundle.get('asset_sha256')
    require(isinstance(hashes, dict) and set(hashes) == expected and
            all(isinstance(value, str) and release_bundle.SHA256.fullmatch(value) for value in hashes.values()),
            'frozen bundle asset hashes are missing or malformed')
    require(all(type(bundle.get(key)) is int and bundle[key] > 0
                for key in ('artifact_id', 'run_id', 'run_attempt', 'certification_job_id')),
            'frozen artifact or original certification run identity is missing')
    return hashes


def pinned_artifact(repo, commit, record):
    frozen_hashes(commit, record)
    bundle = record['bundle']
    return artifact_metadata(repo, bundle.get('artifact_id'), bundle.get('run_id'),
                             commit, bundle.get('artifact_digest'))


def pin(repo, commit, reservation, run_id, dry_run=False):
    """Freeze a successful certification job's exact artifact, including failed runs."""
    identity(repo, commit)
    state, blob, record = load_record(repo, commit, reservation)
    run = validate_run(repo, api(repo, f'actions/runs/{int(run_id)}'), reservation, run_id)
    require(not record.get('run_id') or record['run_id'] == int(run_id),
            'another run already claimed this publication reservation')
    if record.get('bundle'):
        pinned_artifact(repo, commit, record)
        return record['bundle']
    artifacts = pages(repo, f'actions/runs/{int(run_id)}/artifacts', 'artifacts')
    matches = [item for item in artifacts if item.get('name') == f'release-bundle-{commit}']
    require(len(matches) == 1, 'successful certification bundle is missing or ambiguous')
    artifact = artifact_metadata(repo, matches[0].get('id'), int(run_id), commit)
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary) / 'bundle'
        manifest = verified_download(repo, commit, record, artifact, directory)
        asset_hashes = {file.name: publish_release.sha256(file) for file in directory.iterdir()}
    attempt = manifest['provenance']['run_attempt']
    jobs = pages(repo, f'actions/runs/{int(run_id)}/jobs?filter=all', 'jobs')
    certified = [job for job in jobs if job.get('name') == 'certify' and
                 job.get('status') == 'completed' and job.get('conclusion') == 'success' and
                 job.get('run_attempt') == attempt]
    require(len(certified) == 1, 'artifact has no exact successful trusted certification job')
    bundle = {'artifact_id': artifact['id'], 'artifact_digest': artifact['digest'],
              'artifact_name': artifact['name'], 'run_id': int(run_id), 'run_attempt': attempt,
              'certification_job_id': certified[0]['id'], 'commit_sha': commit,
              'helper_version': record['helper_version'], 'asset_sha256': asset_hashes}
    # Downloads can take time. Re-read before writing; still require the same
    # reservation, and never replace a concurrently pinned artifact.
    state, blob, record = load_record(repo, commit, reservation)
    if record.get('bundle'):
        require(record['bundle'] == bundle, 'another immutable certification bundle is already pinned')
        return record['bundle']
    record['bundle'] = bundle
    record['run_id'] = int(run_id)
    save(repo, state, blob, 'Freeze exact certified release artifact', dry_run)
    return bundle


def prepare(repo, commit, reservation, run_id):
    identity(repo, commit)
    state, blob, record = load_record(repo, commit, reservation)
    validate_run(repo, api(repo, f'actions/runs/{int(run_id)}'), reservation, run_id)
    require(not record.get('run_id') or record['run_id'] == int(run_id),
            'another run already claimed this publication reservation')
    if record.get('bundle'):
        pinned_artifact(repo, commit, record)
    record['run_id'] = int(run_id)
    record['status'] = 'running'
    reservation_entry(record).update({'run_id': int(run_id), 'status': 'running'})
    save(repo, state, blob, 'Claim persisted publication reservation')
    return {'commit': commit, 'version': record['helper_version'], 'reservation_id': reservation,
            'bundle_available': 'true' if record.get('bundle') else 'false'}


def download(repo, commit, assets_dir):
    identity(repo, commit)
    _, _, record = load_record(repo, commit)
    artifact = pinned_artifact(repo, commit, record)
    destination = Path(assets_dir).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / 'bundle'
        manifest = verified_download(repo, commit, record, artifact, staged)
        require(manifest['provenance']['run_attempt'] == record['bundle']['run_attempt'],
                'frozen bundle certification attempt mismatch')
        if destination.exists():
            require(destination.is_dir() and not destination.is_symlink(), 'bundle destination is not a directory')
            if any(destination.iterdir()):
                require({file.name for file in destination.iterdir()} == {file.name for file in staged.iterdir()},
                        'refusing to replace existing different bundle files')
                require(all((destination / file.name).is_file() and
                            not (destination / file.name).is_symlink() and
                            (destination / file.name).read_bytes() == file.read_bytes()
                            for file in staged.iterdir()), 'refusing to overwrite existing release bundle bytes')
                return manifest
            destination.rmdir()
        staged.rename(destination)
    return manifest


def blocked(repo, commit, reason, state, blob, dry_run=False):
    record = state['pipeline']['publications'][commit]
    record['status'] = 'blocked'
    record['blocked_reason'] = reason
    save(repo, state, blob, 'Block unresolved release publication', dry_run)
    return {'status': 'blocked', 'commit': commit, 'reason': reason, 'attempts': record['attempts']}


def advance(repo, fingerprint, commit_sha, helper_version, dry_run=False):
    """Reconcile or allocate one bounded publication run; never release the slot."""
    identity(repo, commit_sha, helper_version, fingerprint)
    state, blob = statestore.remote_state(repo)
    pipeline = state.get('pipeline')
    require(isinstance(pipeline, dict), 'maintenance pipeline has not been initialized')
    if pipeline.get('active_fingerprint') != fingerprint:
        return {'status': 'not_active', 'commit': commit_sha}
    publications = pipeline.setdefault('publications', {})
    require(isinstance(publications, dict), 'invalid publication state')
    record = publications.get(commit_sha)
    if record is not None:
        require(record.get('fingerprint') == fingerprint and record.get('commit_sha') == commit_sha and
                record.get('helper_version') == helper_version, 'publication identity changed')
    tag = f'helper/v{helper_version}'
    release = publish_release.release_info(repo, tag, missing_ok=True)
    if record is None:
        record = {'fingerprint': fingerprint, 'commit_sha': commit_sha, 'helper_version': helper_version,
                  'attempts': 0, 'status': 'new', 'reservations': []}
        publications[commit_sha] = record
    if release and release.get('isDraft') is False:
        try:
            hashes = frozen_hashes(commit_sha, record)
        except ValueError as error:
            return blocked(repo, commit_sha, str(error), state, blob, dry_run)
        actual, manifest = publish_release.verify_published_release(
            repo, tag, expected_commit=commit_sha, expected_fingerprint=fingerprint, release=release,
            expected_asset_hashes=hashes)
        record.update({'status': 'published', 'published_tag': tag, 'published_commit': actual})
        publications[commit_sha] = record
        for build in manifest['certified_agy_builds']:
            fp = f'{build.get("release_tag") or build.get("version")}:{build["archive_sha256"]}'
            state['published'][fp] = {'helper_version': helper_version, 'helper_tag': tag,
                                      'commit_sha': actual, 'agy_build': build}
        save(repo, state, blob, f'Confirm complete publication {tag}', dry_run)
        return {'status': 'published', 'commit': actual, 'tag': tag}
    if record.get('bundle'):
        try:
            pinned_artifact(repo, commit_sha, record)
        except ValueError as error:
            return blocked(repo, commit_sha, str(error), state, blob, dry_run)
    if record.get('reservation_id'):
        try:
            run = recorded_run(repo, record)
        except ValueError as error:
            return blocked(repo, commit_sha, str(error), state, blob, dry_run)
        if run is None:
            record['association_checks'] = record.get('association_checks', 0) + 1
            record['status'] = ('blocked' if record['association_checks'] >= MAX_ASSOCIATION_CHECKS
                                else 'dispatch_uncertain')
            record['blocked_reason'] = 'accepted publication run association is unconfirmed'
            save(repo, state, blob, 'Retain uncertain publication reservation', dry_run)
            return {'status': record['status'], 'commit': commit_sha,
                    'reservation_id': record['reservation_id'], 'attempts': record['attempts']}
        record['run_id'] = run['id']
        record['run_url'] = run.get('html_url')
        record.pop('association_checks', None)
        record.pop('blocked_reason', None)
        reservation_entry(record).update({'run_id': run['id'], 'status': run['status'],
                                           'conclusion': run.get('conclusion')})
        if run.get('status') in ACTIVE_RUN_STATUSES:
            record['status'] = 'running'
            save(repo, state, blob, 'Observe active publication run', dry_run)
            return {'status': 'running', 'commit': commit_sha, 'run_id': run['id']}
        require(run.get('status') == 'completed', 'unknown publication run status')
        if not record.get('bundle'):
            jobs = pages(repo, f'actions/runs/{run["id"]}/jobs?filter=all', 'jobs')
            if any(job.get('name') == 'certify' and job.get('status') == 'completed' and
                   job.get('conclusion') == 'success' for job in jobs):
                # Persist run association before pinning. A successful certify
                # job must have uploaded its bundle; never create replacement
                # provenance if recovery cannot retrieve it.
                save(repo, state, blob, 'Observe completed certification run', dry_run)
                if dry_run:
                    return {'status': 'would_pin_bundle', 'commit': commit_sha, 'run_id': run['id']}
                try:
                    pin(repo, commit_sha, record['reservation_id'], run['id'])
                except ValueError as error:
                    fresh, fresh_blob, fresh_record = load_record(repo, commit_sha, record['reservation_id'])
                    require(not fresh_record.get('bundle') and fresh_record.get('status') != 'published',
                            'publication changed during artifact recovery; reconcile again')
                    return blocked(repo, commit_sha, str(error), fresh, fresh_blob)
                state, blob, record = load_record(repo, commit_sha)
                publications = state['pipeline']['publications']
        record['status'] = 'retry_ready'
    if release and release.get('isDraft') and not record.get('bundle'):
        record['status'] = 'blocked'
        record['blocked_reason'] = 'unfinished draft has no recoverable frozen certification bundle'
        save(repo, state, blob, 'Refuse publication rebuild over unfinished draft', dry_run)
        return {'status': 'blocked', 'commit': commit_sha, 'reason': record['blocked_reason']}
    if record['attempts'] >= MAX_ATTEMPTS:
        record['status'] = 'blocked'
        record['blocked_reason'] = 'publication run budget exhausted'
        save(repo, state, blob, 'Block exhausted publication run budget', dry_run)
        return {'status': 'blocked', 'commit': commit_sha, 'reason': record['blocked_reason'],
                'attempts': record['attempts']}
    attempt = record['attempts'] + 1
    if dry_run:
        return {'status': 'would_dispatch', 'commit': commit_sha, 'attempt': attempt,
                'bundle_available': bool(record.get('bundle'))}
    reservation = f'release-{commit_sha}-{attempt}-{uuid.uuid4().hex[:12]}'
    record.update({'attempts': attempt, 'reservation_id': reservation, 'status': 'reserved'})
    record.pop('run_id', None)
    record.pop('run_url', None)
    record['reservations'].append({'reservation_id': reservation, 'attempt': attempt, 'status': 'reserved',
                                   'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat()})
    save(repo, state, blob, f'Reserve publication attempt {attempt}')
    response = gh(['workflow', 'run', 'release.yml', '--repo', repo, '--ref', 'main',
                   '-f', f'commit_sha={commit_sha}', '-f', f'reservation_id={reservation}'], check=False)
    # A nonzero response can still have dispatched the workflow. Keep the same
    # reservation and look it up on the next heartbeat; never dispatch twice.
    return {'status': 'dispatched' if response.returncode == 0 else 'dispatch_uncertain',
            'commit': commit_sha, 'attempt': attempt, 'reservation_id': reservation}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('prepare', 'pin', 'download'):
        command = commands.add_parser(name)
        command.add_argument('--repo', required=True)
        command.add_argument('--commit', required=True)
        if name == 'download':
            command.add_argument('--assets-dir', required=True)
        else:
            command.add_argument('--reservation', required=True)
            command.add_argument('--run-id', required=True, type=int)
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            result = prepare(args.repo, args.commit, args.reservation, args.run_id)
            if os.environ.get('GITHUB_OUTPUT'):
                with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
                    for key, value in result.items():
                        output.write(f'{key}={value}\n')
        elif args.command == 'pin':
            result = pin(args.repo, args.commit, args.reservation, args.run_id)
        else:
            result = download(args.repo, args.commit, args.assets_dir)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print('publication lifecycle refused: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
