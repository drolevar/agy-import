import copy
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import release_bundle


def bundle_inputs(root, commit='c' * 40, version='0.1.1', agy='1.5.20'):
    """Synthetic executable/evidence for transport tests, not native certification."""
    root = Path(root)
    helper = root / 'helper'
    build = {'version': agy, 'release_tag': agy, 'os': 'linux', 'arch': 'amd64',
             'archive_name': 'agy_cli_linux_x64.tar.gz', 'archive_sha256': 'a' * 64,
             'effective_binary_name': 'antigravity', 'effective_binary_sha256': 'b' * 64,
             'status': 'certified', 'certification_evidence': 'pending'}
    caps = {'helper_version': version, 'certified_targets': [
        {'agy_version': agy, 'os': 'linux', 'arch': 'amd64', 'effective_binary_sha256': 'b' * 64}]}
    helper.write_text('#!/usr/bin/env python3\nprint(' + repr(json.dumps(caps)) + ')\n')
    helper.chmod(0o755)
    compatibility = root / 'compatibility'
    compatibility.mkdir()
    (compatibility / 'candidates.json').write_text(json.dumps({'candidates': [build]}))
    (compatibility / 'certified-builds.json').write_text(json.dumps({'builds': [build]}))
    evidence = root / 'evidence'
    evidence.mkdir()
    result = {'status': 'passed', 'evidence': {
        'helper_sha256': release_bundle.digest(helper.read_bytes()), 'agy_sha256': 'b' * 64,
        'platform': 'linux/amd64', 'harness_revision': commit,
        'run_url': 'https://github.com/drolevar/agy-import/actions/runs/123',
        'checks': {name: 'passed' for name in release_bundle.REQUIRED_CHECKS}}}
    (evidence / f'agy-{agy}.json').write_text(json.dumps(result))
    intent = root / 'intent.json'
    intent.write_text(json.dumps({'helper_version': version, 'publish': True, 'supported_agy_builds': [agy]}))
    harness = root / 'harness.py'
    harness.write_text('# synthetic test harness identity\n')
    return SimpleNamespace(helper=str(helper), compatibility=str(compatibility), evidence_dir=str(evidence),
                           intent=str(intent), commit=commit, repository='drolevar/agy-import', run_id='123',
                           run_attempt='1', assets_dir=str(root / 'dist'), harness=str(harness), license=None)


def rehash_bundle(root):
    root = Path(root)
    files = sorted(path for path in root.iterdir() if path.name != release_bundle.SUMS)
    (root / release_bundle.SUMS).write_text(''.join(
        f'{release_bundle.digest(path.read_bytes())}  {path.name}\n' for path in files))


class ReleaseBundleTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.args = bundle_inputs(self.root)

    def create(self):
        release_bundle.create_bundle(self.args)
        return Path(self.args.assets_dir)

    def validate(self, root=None, **kwargs):
        return release_bundle.validate_bundle(root or self.args.assets_dir, self.args.commit,
                                              'helper/v0.1.1', 'drolevar/agy-import', **kwargs)

    def change_evidence(self, change):
        path = Path(self.args.evidence_dir) / 'agy-1.5.20.json'
        value = json.loads(path.read_text())
        change(value)
        path.write_text(json.dumps(value))

    def test_packaged_helper_is_exact_certified_file_and_provenance_is_generated(self):
        root = self.create()
        files, manifest = self.validate()
        self.assertEqual(len(files), 4)
        self.assertEqual(manifest['helper_sha256'], release_bundle.digest(Path(self.args.helper).read_bytes()))
        self.assertEqual(manifest['provenance']['harness_sha256'], release_bundle.digest(Path(self.args.harness).read_bytes()))
        self.assertEqual(manifest['certified_agy_builds'][0]['certification_evidence'],
                         'https://github.com/drolevar/agy-import/actions/runs/123')
        with tarfile.open(root / manifest['archive_name']) as archive:
            self.assertEqual(archive.extractfile('agy-import').read(), Path(self.args.helper).read_bytes())

    def test_version_cli_rejects_stale_built_helper(self):
        intent = json.loads(Path(self.args.intent).read_text())
        intent['helper_version'] = '0.1.2'
        Path(self.args.intent).write_text(json.dumps(intent))
        result = subprocess.run([sys.executable, str(Path(release_bundle.__file__)), 'version',
                                 '--helper', self.args.helper, '--intent', self.args.intent],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('does not match release intent', result.stderr)
        self.assertFalse(Path(self.args.assets_dir).exists())

    def test_nonpublishing_intent_allows_only_candidate_bundle(self):
        path = Path(self.args.intent)
        intent = json.loads(path.read_text())
        path.write_text(json.dumps({**intent, 'publish': False}))
        with self.assertRaisesRegex(ValueError, 'does not request publication'):
            self.create()
        self.args.candidate = True
        self.create()
        self.assertEqual(len(self.validate()[0]), 4)

    def test_equivalent_creation_is_byte_identical_despite_file_timestamps(self):
        first = self.create()
        before = {p.name: p.read_bytes() for p in first.iterdir()}
        retry_args = copy.copy(self.args)
        retry_args.assets_dir = str(self.root / 'other-dist')
        Path(self.args.helper).touch()
        release_bundle.create_bundle(retry_args)
        self.assertEqual(before, {p.name: p.read_bytes() for p in Path(retry_args.assets_dir).iterdir()})

    def test_retry_reuses_original_run_bytes_without_recertifying(self):
        root = self.create()
        original = {p.name: p.read_bytes() for p in root.iterdir()}
        self.args.run_id = '987'
        self.args.run_attempt = '2'
        Path(self.args.helper).unlink()
        result = release_bundle.create_bundle(self.args)
        self.assertEqual(result['status'], 'reused')
        self.assertEqual(result['manifest']['provenance']['run_id'], 123)
        self.assertEqual(original, {p.name: p.read_bytes() for p in root.iterdir()})

    def test_partial_local_bundle_is_not_rebuilt(self):
        root = Path(self.args.assets_dir)
        root.mkdir()
        (root / release_bundle.MANIFEST).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'schema-2'):
            release_bundle.create_bundle(self.args)
        self.assertEqual([p.name for p in root.iterdir()], [release_bundle.MANIFEST])

    def test_native_evidence_from_different_commit_or_run_refuses(self):
        for field, wrong in [('harness_revision', 'd' * 40), ('run_url', 'https://github.com/drolevar/agy-import/actions/runs/999')]:
            with self.subTest(field=field):
                path = Path(self.args.evidence_dir) / 'agy-1.5.20.json'
                original = path.read_bytes()
                self.change_evidence(lambda result: result['evidence'].__setitem__(field, wrong))
                with self.assertRaisesRegex(ValueError, 'trusted-run native evidence'):
                    release_bundle.create_bundle(self.args)
                path.write_bytes(original)

    def test_native_evidence_with_wrong_helper_or_failed_assertion_refuses(self):
        self.change_evidence(lambda result: result['evidence'].__setitem__('helper_sha256', 'd' * 64))
        with self.assertRaisesRegex(ValueError, 'compatibility evidence inconsistent'):
            release_bundle.create_bundle(self.args)

    def test_rehashed_failed_native_assertion_still_refuses(self):
        root = self.create()
        evidence = json.loads((root / release_bundle.EVIDENCE).read_text())
        record = evidence['builds'][0]
        record['result']['evidence']['checks']['exact_retry'] = 'failed'
        record['result_sha256'] = release_bundle.digest(release_bundle.canonical(record['result']))
        evidence_bytes = release_bundle.canonical(evidence)
        (root / release_bundle.EVIDENCE).write_bytes(evidence_bytes)
        manifest = json.loads((root / release_bundle.MANIFEST).read_text())
        manifest['certification_evidence_sha256'] = release_bundle.digest(evidence_bytes)
        (root / release_bundle.MANIFEST).write_bytes(release_bundle.canonical(manifest))
        rehash_bundle(root)
        with self.assertRaisesRegex(ValueError, 'required checks did not pass'):
            self.validate()

    def test_missing_discovery_is_not_certified_for_release(self):
        self.change_evidence(lambda result: result['evidence']['checks'].pop('discovery'))
        with self.assertRaisesRegex(ValueError, 'trusted-run native evidence'):
            release_bundle.create_bundle(self.args)

    def test_release_intent_must_cover_exact_certified_set(self):
        intent = json.loads(Path(self.args.intent).read_text())
        intent['supported_agy_builds'].append('1.5.21')
        Path(self.args.intent).write_text(json.dumps(intent))
        with self.assertRaisesRegex(ValueError, 'supported builds differ'):
            release_bundle.create_bundle(self.args)

    def test_tampered_manifest_is_covered_by_hashes(self):
        root = self.create()
        manifest = json.loads((root / release_bundle.MANIFEST).read_text())
        manifest['provenance']['run_attempt'] = 2
        (root / release_bundle.MANIFEST).write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'SHA256SUMS'):
            self.validate()

    def test_archive_replacement_with_recomputed_transport_hash_still_refuses(self):
        root = self.create()
        release_bundle.write_archive(root / 'agy-import_0.1.1_linux_amd64.tar.gz', b'uncertified helper')
        rehash_bundle(root)
        with self.assertRaisesRegex(ValueError, 'differs from certified helper'):
            self.validate()

    def test_duplicate_or_incomplete_hash_inventory_refuses(self):
        root = self.create()
        path = root / release_bundle.SUMS
        original = path.read_text()
        path.write_text(original + original.splitlines()[0] + '\n')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.validate()
        path.write_text('\n'.join(original.splitlines()[:-1]) + '\n')
        with self.assertRaisesRegex(ValueError, 'cover every'):
            self.validate()

    def test_original_run_id_is_enforceable_when_restoring_artifact(self):
        self.create()
        with self.assertRaisesRegex(ValueError, 'run ID mismatch'):
            self.validate(run_id=999)


if __name__ == '__main__':
    unittest.main()
