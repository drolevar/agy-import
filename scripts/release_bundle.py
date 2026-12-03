#!/usr/bin/env python3
"""Freeze the exact certified helper and trusted native evidence for publication.

Creation runs in trusted release CI, immediately after native certification. The
publisher only validates and uploads these bytes; a retry must restore the same
immutable Actions artifact rather than create a bundle with a new run identity.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace

import validate_compatibility_evidence as compatibility_validator

MANIFEST = 'compatibility-manifest.json'
EVIDENCE = 'certification-evidence.json'
SUMS = 'SHA256SUMS'
VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
COMMIT = re.compile(r'[0-9a-f]{40}\Z')
REPOSITORY = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z')
REQUIRED_CHECKS = compatibility_validator.REQUIRED_CHECKS | {'discovery'}
IDENTITY_FIELDS = ('version', 'release_tag', 'os', 'arch', 'archive_name',
                   'archive_sha256', 'effective_binary_name', 'effective_binary_sha256')


def canonical(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def read_json(path):
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique_object)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def archive_name(version):
    require(isinstance(version, str) and VERSION.fullmatch(version), 'invalid helper version')
    return f'agy-import_{version}_linux_amd64.tar.gz'


def capability_key(target):
    return (str(target.get('agy_version')), target.get('os'), target.get('arch'),
            target.get('effective_binary_sha256'))


def build_key(build):
    return (build.get('release_tag') or build.get('version'), build.get('os'),
            build.get('arch'), build.get('effective_binary_sha256'))


def validate_version(helper, intent):
    intent = read_json(intent) if isinstance(intent, (str, Path)) else intent
    version = intent.get('helper_version')
    archive_name(version)
    helper = Path(helper).resolve()
    before = digest(helper.read_bytes())
    result = subprocess.run([str(helper), 'capabilities'], capture_output=True, text=True, check=False)
    require(result.returncode == 0, 'helper capabilities command failed')
    capabilities = json.loads(result.stdout, object_pairs_hook=unique_object)
    require(digest(helper.read_bytes()) == before, 'helper changed while reading capabilities')
    require(capabilities.get('helper_version') == version,
            f'built helper version {capabilities.get("helper_version")} does not match release intent {version}')
    return capabilities


def validate_builds(builds, capabilities, intent=None):
    require(isinstance(builds, list) and builds, 'certified build coverage is empty')
    keys = []
    for build in builds:
        require(isinstance(build, dict), 'malformed certified build')
        require(all(isinstance(build.get(name), str) and build[name] for name in IDENTITY_FIELDS),
                'incomplete certified build identity')
        require(build.get('status') == 'certified', 'build is not certified')
        require(build['os'] == 'linux' and build['arch'] == 'amd64', 'unsupported release platform')
        require(SHA256.fullmatch(build['archive_sha256']) and SHA256.fullmatch(build['effective_binary_sha256']),
                'invalid certified build digest')
        keys.append(build_key(build))
    require(len(keys) == len(set(keys)), 'duplicate certified build identity')
    targets = capabilities.get('certified_targets')
    require(isinstance(targets, list) and all(isinstance(t, dict) for t in targets),
            'helper certified targets are missing')
    target_keys = [capability_key(t) for t in targets]
    require(len(target_keys) == len(set(target_keys)) and set(target_keys) == set(keys),
            'helper certified targets differ from the release manifest')
    if intent is not None:
        requested = intent.get('supported_agy_builds')
        require(isinstance(requested, list) and all(isinstance(v, str) for v in requested),
                'release intent supported_agy_builds is malformed')
        require(len(requested) == len(set(requested)) and
                set(requested) == {b['version'] for b in builds},
                'release intent supported builds differ from certified coverage')


def validate_native_result(result, build, helper_sha, provenance):
    require(isinstance(result, dict) and result.get('status') == 'passed', 'native certification did not pass')
    evidence = result.get('evidence', {})
    require(isinstance(evidence, dict), 'native evidence is malformed')
    require(evidence.get('helper_sha256') == helper_sha, 'native evidence helper SHA mismatch')
    require(evidence.get('agy_sha256') == build['effective_binary_sha256'], 'native evidence AGY SHA mismatch')
    require(evidence.get('platform') == f"{build['os']}/{build['arch']}", 'native evidence platform mismatch')
    require(evidence.get('harness_revision') == provenance['commit_sha'], 'native evidence tested commit mismatch')
    require(evidence.get('run_url') == provenance['run_url'], 'native evidence run URL mismatch')
    checks = evidence.get('checks', {})
    require(isinstance(checks, dict), 'native evidence checks are malformed')
    require(all(checks.get(name) == 'passed' for name in REQUIRED_CHECKS), 'native evidence required checks did not pass')


def validate_provenance(provenance, commit, repository=None, run_id=None):
    require(isinstance(provenance, dict), 'trusted provenance is missing')
    require(COMMIT.fullmatch(commit) and provenance.get('commit_sha') == commit,
            'trusted provenance commit mismatch')
    repo = provenance.get('repository', '')
    require(isinstance(repo, str) and REPOSITORY.fullmatch(repo), 'invalid provenance repository')
    if repository is not None:
        require(repo == repository, 'trusted provenance repository mismatch')
    for key in ('run_id', 'run_attempt'):
        require(type(provenance.get(key)) is int and provenance[key] > 0, f'invalid provenance {key}')
    if run_id is not None:
        require(provenance['run_id'] == int(run_id), 'trusted provenance run ID mismatch')
    require(provenance.get('run_url') == f"https://github.com/{repo}/actions/runs/{provenance['run_id']}",
            'invalid provenance run URL')
    require(SHA256.fullmatch(provenance.get('harness_sha256', '')), 'invalid harness SHA')


def validate_bundle(asset_dir, commit, tag, repository=None, run_id=None):
    root = Path(asset_dir)
    manifest = read_json(root / MANIFEST)
    require(manifest.get('schema_version') == 2, 'publication requires a trusted schema-2 release bundle')
    require(manifest.get('commit_sha') == commit, 'compatibility manifest commit mismatch')
    version = manifest.get('helper_version')
    name = archive_name(version)
    require(tag == f'helper/v{version}', 'compatibility manifest helper version does not match release tag')
    require(manifest.get('archive_name') == name, 'manifest archive name mismatch')
    expected = {name, MANIFEST, EVIDENCE, SUMS}
    require({p.name for p in root.iterdir()} == expected, 'release bundle contains missing or unexpected files')
    require(all((root / file).is_file() and not (root / file).is_symlink() for file in expected),
            'release bundle contains non-regular files')
    sums = {}
    for line in (root / SUMS).read_text().splitlines():
        match = re.fullmatch(r'([0-9a-f]{64})  ([A-Za-z0-9_.-]+)', line)
        require(match is not None, 'malformed SHA256SUMS entry')
        value, file = match.groups()
        require(file not in sums, 'duplicate SHA256SUMS entry')
        sums[file] = value
    require(set(sums) == expected - {SUMS}, 'SHA256SUMS must cover every release asset')
    for file, value in sums.items():
        require(digest((root / file).read_bytes()) == value, f'asset {file} does not match SHA256SUMS')
    provenance = manifest.get('provenance')
    validate_provenance(provenance, commit, repository, run_id)
    helper_sha = manifest.get('helper_sha256', '')
    require(SHA256.fullmatch(helper_sha), 'invalid helper SHA')
    capabilities = manifest.get('helper_capabilities', {})
    require(capabilities.get('helper_version') == version, 'manifest helper capabilities version mismatch')
    builds = manifest.get('certified_agy_builds')
    validate_builds(builds, capabilities)
    evidence_bytes = (root / EVIDENCE).read_bytes()
    require(manifest.get('certification_evidence_sha256') == digest(evidence_bytes),
            'native evidence asset SHA mismatch')
    recorded = read_json(root / EVIDENCE)
    require(recorded.get('schema_version') == 1 and recorded.get('provenance') == provenance and
            recorded.get('helper_sha256') == helper_sha, 'native evidence bundle provenance mismatch')
    records = recorded.get('builds')
    require(isinstance(records, list) and len(records) == len(builds), 'native evidence coverage mismatch')
    for build, record in zip(builds, records):
        identity = {field: build[field] for field in IDENTITY_FIELDS}
        require(record.get('identity') == identity, 'native evidence build identity mismatch')
        result = record.get('result')
        require(record.get('result_sha256') == digest(canonical(result)), 'native evidence result SHA mismatch')
        validate_native_result(result, build, helper_sha, provenance)
        require(build.get('certification_evidence') == provenance['run_url'], 'build evidence URL is not trusted provenance')
    with tarfile.open(root / name, 'r:gz') as archive:
        members = archive.getmembers()
        names = [member.name for member in members]
        require(len(names) == len(set(names)) and set(names) in ({'agy-import'}, {'agy-import', 'LICENSE'}),
                'archive contains unexpected or duplicate members')
        require(all(member.isfile() and not member.issym() and not member.islnk() for member in members),
                'archive contains non-regular members')
        helper = archive.getmember('agy-import')
        require(helper.size <= 512 * 1024 * 1024 and helper.mode == 0o755, 'invalid helper archive member')
        require(digest(archive.extractfile(helper).read()) == helper_sha, 'archive helper differs from certified helper')
    return [root / file for file in sorted(expected)], manifest


def write_archive(path, helper_bytes, license_bytes=None):
    # Neither the gzip header nor the tar headers contain a run time or host path.
    with Path(path).open('wb') as output:
        with gzip.GzipFile(filename='', mode='wb', fileobj=output, mtime=0) as zipped:
            with tarfile.open(fileobj=zipped, mode='w', format=tarfile.USTAR_FORMAT) as archive:
                entries = {'agy-import': (helper_bytes, 0o755)}
                if license_bytes is not None:
                    entries['LICENSE'] = (license_bytes, 0o644)
                for name, (data, mode) in sorted(entries.items()):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = mode
                    info.mtime = 0
                    archive.addfile(info, io.BytesIO(data))


def create_bundle(args):
    intent = read_json(args.intent)
    version = intent.get('helper_version')
    name = archive_name(version)
    require(intent.get('publish') is True or
            (getattr(args, 'candidate', False) and intent.get('publish') is False),
            'release intent does not request publication')
    root = Path(args.assets_dir)
    if root.exists():
        # Downloaded retry artifacts are immutable: ignore the retry's new run
        # identity and retain the original validated bytes and provenance.
        _, manifest = validate_bundle(root, args.commit, f'helper/v{version}', args.repository)
        validate_builds(manifest['certified_agy_builds'], manifest['helper_capabilities'], intent)
        return {'status': 'reused', 'manifest': manifest, 'assets_dir': str(root)}
    helper_bytes = Path(args.helper).read_bytes()
    helper_sha = digest(helper_bytes)
    capabilities = validate_version(args.helper, intent)
    require(digest(Path(args.helper).read_bytes()) == helper_sha, 'helper changed before bundling')
    errors = compatibility_validator.validate(SimpleNamespace(
        compatibility=args.compatibility, evidence_dir=args.evidence_dir,
        helper=args.helper, fingerprint=None))
    require(not errors, 'compatibility evidence inconsistent: ' + '; '.join(errors))
    builds = read_json(Path(args.compatibility) / 'certified-builds.json').get('builds')
    validate_builds(builds, capabilities, intent)
    provenance = {'repository': args.repository, 'commit_sha': args.commit,
                  'run_id': int(args.run_id), 'run_attempt': int(args.run_attempt),
                  'run_url': f'https://github.com/{args.repository}/actions/runs/{int(args.run_id)}',
                  'harness_sha256': digest(Path(args.harness).read_bytes())}
    validate_provenance(provenance, args.commit)
    frozen_builds, results = [], []
    for build in sorted(builds, key=compatibility_validator.key):
        identity = {field: build[field] for field in IDENTITY_FIELDS}
        matched = None
        for file in dict.fromkeys(compatibility_validator.evidence_files(args.evidence_dir, build['version'])):
            result = read_json(file)
            try:
                validate_native_result(result, build, helper_sha, provenance)
            except ValueError:
                continue
            matched = result
            break
        require(matched is not None, f'no exact trusted-run native evidence for {build["version"]}')
        results.append({'identity': identity, 'result': matched, 'result_sha256': digest(canonical(matched))})
        frozen_builds.append({**identity, 'status': 'certified',
                              'certification_evidence': provenance['run_url'],
                              'certification_note': 'Exact packaged helper certified with a controlled synthetic localhost provider; not Google-hosted provider evidence.'})
    evidence_bytes = canonical({'schema_version': 1, 'provenance': provenance,
                                'helper_sha256': helper_sha, 'builds': results})
    manifest = {'schema_version': 2, 'helper_version': version, 'commit_sha': args.commit,
                'archive_name': name, 'helper_sha256': helper_sha, 'helper_capabilities': capabilities,
                'certified_agy_builds': frozen_builds, 'provenance': provenance,
                'certification_evidence_sha256': digest(evidence_bytes)}
    root.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f'.{root.name}-', dir=root.parent))
    try:
        license_bytes = Path(args.license).read_bytes() if getattr(args, 'license', None) else None
        write_archive(stage / name, helper_bytes, license_bytes)
        (stage / EVIDENCE).write_bytes(evidence_bytes)
        (stage / MANIFEST).write_bytes(canonical(manifest))
        (stage / SUMS).write_text(''.join(f'{digest((stage / file).read_bytes())}  {file}\n'
                                        for file in sorted((name, MANIFEST, EVIDENCE))))
        validate_bundle(stage, args.commit, f'helper/v{version}', args.repository, args.run_id)
        # Each file and directory is durable before the complete tree is exposed.
        for file in stage.iterdir():
            with file.open('rb') as handle:
                os.fsync(handle.fileno())
        directory = os.open(stage, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        os.rename(stage, root)
        directory = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {'status': 'created', 'manifest': manifest, 'assets_dir': str(root)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    version = commands.add_parser('version')
    version.add_argument('--helper', required=True)
    version.add_argument('--intent', required=True)
    create = commands.add_parser('create')
    for name in ('helper', 'compatibility', 'evidence-dir', 'intent', 'commit', 'repository', 'run-id', 'run-attempt', 'assets-dir'):
        create.add_argument('--' + name, required=True)
    create.add_argument('--harness', default='scripts/native_certification.py')
    create.add_argument('--license')
    create.add_argument('--candidate', action='store_true', help='allow a non-publishing CI candidate')
    validate = commands.add_parser('validate')
    for name in ('assets-dir', 'commit', 'tag'):
        validate.add_argument('--' + name, required=True)
    validate.add_argument('--repository')
    validate.add_argument('--run-id')
    args = parser.parse_args(argv)
    try:
        if args.command == 'version':
            result = {'helper_version': validate_version(args.helper, args.intent)['helper_version']}
        elif args.command == 'create':
            result = create_bundle(args)
        else:
            files, manifest = validate_bundle(args.assets_dir, args.commit, args.tag, args.repository, args.run_id)
            result = {'status': 'valid', 'assets': [file.name for file in files], 'provenance': manifest['provenance']}
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError) as error:
        print(f'release bundle failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
