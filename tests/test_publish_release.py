import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import publish_release
import release_bundle
from test_release_bundle import bundle_inputs, rehash_bundle


class ReleaseTransport:
    """In-memory GitHub boundary; real bundle/hash/tag policy runs unchanged."""
    def __init__(self, commit='c' * 40, draft=True, assets=None):
        self.commit = commit
        self.draft = draft
        self.exists = True
        self.assets = assets or {}
        self.mutations = []
        self.fail_upload = None

    def json(self, args, missing_ok=False, dry_run=False):
        endpoint = args[1]
        if '/git/refs/tags/' in endpoint:
            return {'object': {'type': 'commit', 'sha': self.commit}} if self.commit else None
        if endpoint == 'graphql':
            if '-f' not in args or not any('release(tagName:' in arg for arg in args):
                raise AssertionError(f'unexpected GraphQL query: {args}')
            draft = {'databaseId': 42, 'isDraft': True} if self.exists and self.draft else None
            return {'data': {'repository': {'release': draft}}}
        if '/releases/tags/' in endpoint or endpoint.endswith('/releases/42'):
            if not self.exists or ('/releases/tags/' in endpoint and self.draft):
                return None
            return {'id': 42, 'tag_name': 'helper/v0.1.1',
                    'draft': self.draft, 'target_commitish': self.commit,
                    'assets': [{'name': name} for name in self.assets]}
        raise AssertionError(f'unexpected GitHub request: {args}')

    def run(self, args, check=True, mutation=False, dry_run=False):
        if mutation and dry_run:
            return subprocess.CompletedProcess(args, 0, '', '')
        action = args[2]
        if mutation:
            self.mutations.append(args)
        if action == 'download':
            name = args[args.index('--pattern') + 1]
            if name not in self.assets:
                raise RuntimeError('missing remote asset')
            (Path(args[args.index('--dir') + 1]) / name).write_bytes(self.assets[name])
        elif action == 'upload':
            path = Path(args[4])
            if path.name == self.fail_upload:
                raise RuntimeError('simulated interrupted upload')
            if path.name in self.assets:
                raise AssertionError('attempted to overwrite remote asset')
            self.assets[path.name] = path.read_bytes()
        elif action == 'create':
            self.exists = True
            self.draft = True
            self.commit = args[args.index('--target') + 1]
        elif action == 'edit':
            self.draft = False
        else:
            raise AssertionError(f'unexpected command: {args}')
        return subprocess.CompletedProcess(args, 0, '', '')


class PublishReleaseTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        inputs = bundle_inputs(self.root)
        release_bundle.create_bundle(inputs)
        self.dist = Path(inputs.assets_dir)
        self.args = SimpleNamespace(repo='drolevar/agy-import', tag='helper/v0.1.1', commit='c' * 40,
                                    assets_dir=str(self.dist), notes='notes.md', title='title', dry_run=False)

    def local_assets(self):
        return {path.name: path.read_bytes() for path in self.dist.iterdir()}

    def publish(self, transport, ancestor=False):
        with mock.patch.object(publish_release, 'gh_json', side_effect=transport.json), \
                mock.patch.object(publish_release, 'run', side_effect=transport.run), \
                mock.patch.object(publish_release, 'is_ancestor', return_value=ancestor), \
                mock.patch.object(publish_release, 'record_publication_state') as record:
            result = publish_release.publish(self.args)
            return result, record.call_args_list

    def remote_bundle(self, commit, agy='1.5.20'):
        directory = self.root / f'remote-{commit[0]}-{agy}'
        directory.mkdir()
        inputs = bundle_inputs(directory, commit=commit, agy=agy)
        release_bundle.create_bundle(inputs)
        return {path.name: path.read_bytes() for path in Path(inputs.assets_dir).iterdir()}

    def test_conflicting_remote_tag_refuses(self):
        remote = ReleaseTransport(commit='d' * 40)
        with self.assertRaisesRegex(RuntimeError, 'conflicting commit'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_published_ancestor_is_verified_noop_recording_actual_ancestor(self):
        remote = ReleaseTransport(commit='a' * 40, draft=False, assets=self.remote_bundle('a' * 40))
        result, recorded = self.publish(remote, ancestor=True)
        self.assertEqual(result, 0)
        self.assertEqual(remote.mutations, [])
        self.assertEqual(recorded[0].args[1], 'a' * 40)
        self.assertEqual(recorded[0].args[2]['commit_sha'], 'a' * 40)

    def test_historical_schema_one_ancestor_still_requires_complete_verified_assets(self):
        original = self.local_assets()
        archive = 'agy-import_0.1.1_linux_amd64.tar.gz'
        manifest = json.loads(original['compatibility-manifest.json'])
        manifest = {'schema_version': 1, 'helper_version': '0.1.1', 'commit_sha': 'a' * 40,
                    'certified_agy_builds': manifest['certified_agy_builds']}
        old_assets = {archive: original[archive], 'compatibility-manifest.json': json.dumps(manifest).encode(),
                      'SHA256SUMS': f'{release_bundle.digest(original[archive])}  {archive}\n'.encode()}
        remote = ReleaseTransport(commit='a' * 40, draft=False, assets=old_assets)
        result, recorded = self.publish(remote, ancestor=True)
        self.assertEqual(result, 0)
        self.assertEqual(recorded[0].args[1], 'a' * 40)
        remote.assets[archive] = b'corruption'
        with self.assertRaisesRegex(RuntimeError, 'SHA256SUMS'):
            self.publish(remote, ancestor=True)
        self.assertEqual(remote.mutations, [])

    def test_published_same_commit_rejects_regenerated_run_provenance(self):
        remote = ReleaseTransport(draft=False, assets=self.local_assets())
        directory = self.root / 'regenerated'
        directory.mkdir()
        inputs = bundle_inputs(directory)
        inputs.run_id = '456'
        evidence_path = Path(inputs.evidence_dir) / 'agy-1.5.20.json'
        evidence = json.loads(evidence_path.read_text())
        evidence['evidence']['run_url'] = 'https://github.com/drolevar/agy-import/actions/runs/456'
        evidence_path.write_text(json.dumps(evidence))
        release_bundle.create_bundle(inputs)
        self.args.assets_dir = inputs.assets_dir
        with self.assertRaisesRegex(RuntimeError, 'original frozen artifact'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_ancestor_with_different_targets_refuses_version_reuse(self):
        remote = ReleaseTransport(commit='a' * 40, draft=False, assets=self.remote_bundle('a' * 40, agy='1.5.21'))
        with self.assertRaisesRegex(RuntimeError, 'version reuse'):
            self.publish(remote, ancestor=True)
        self.assertEqual(remote.mutations, [])

    def test_draft_asset_conflict_refuses_overwrite(self):
        assets = self.local_assets()
        assets['agy-import_0.1.1_linux_amd64.tar.gz'] = b'wrong'
        remote = ReleaseTransport(assets=assets)
        with self.assertRaisesRegex(RuntimeError, 'conflicts'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_draft_at_ancestor_refuses_newer_artifact_commit(self):
        remote = ReleaseTransport(commit='a' * 40)
        with self.assertRaisesRegex(RuntimeError, 'draft'):
            self.publish(remote, ancestor=True)
        self.assertEqual(remote.mutations, [])

    def test_draft_without_materialized_tag_requires_exact_target(self):
        remote = ReleaseTransport(commit=None)
        with self.assertRaisesRegex(RuntimeError, 'target'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_same_commit_partial_upload_recovers_missing_assets_only(self):
        archive = 'agy-import_0.1.1_linux_amd64.tar.gz'
        remote = ReleaseTransport(assets={archive: self.local_assets()[archive]})
        result, recorded = self.publish(remote)
        uploads = [command[4] for command in remote.mutations if command[2] == 'upload']
        self.assertEqual(result, 0)
        self.assertEqual(len(uploads), 3)
        self.assertFalse(any(Path(path).name == archive for path in uploads))
        self.assertFalse(remote.draft)
        self.assertEqual(remote.assets, self.local_assets())
        self.assertEqual(recorded[0].args[1], self.args.commit)

    def test_interruption_then_retry_publishes_original_bundle_once(self):
        remote = ReleaseTransport(commit=None)
        remote.exists = False
        remote.fail_upload = 'compatibility-manifest.json'
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            self.publish(remote)
        partial_names = set(remote.assets)
        self.assertTrue(partial_names)
        remote.fail_upload = None
        remote.mutations.clear()
        self.publish(remote)
        uploaded = {Path(command[4]).name for command in remote.mutations if command[2] == 'upload'}
        self.assertEqual(uploaded, set(self.local_assets()) - partial_names)
        remote.mutations.clear()
        self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_manifest_commit_mismatch_refuses_before_writes(self):
        manifest = json.loads((self.dist / release_bundle.MANIFEST).read_text())
        manifest['commit_sha'] = 'd' * 40
        (self.dist / release_bundle.MANIFEST).write_text(json.dumps(manifest))
        rehash_bundle(self.dist)
        remote = ReleaseTransport()
        with self.assertRaisesRegex(RuntimeError, 'manifest commit'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_published_manifest_must_match_peeled_tag(self):
        remote = ReleaseTransport(draft=False, assets=self.remote_bundle('d' * 40))
        with self.assertRaisesRegex(RuntimeError, 'manifest commit'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_incomplete_published_release_is_not_recorded_as_complete(self):
        assets = self.local_assets()
        assets.pop('certification-evidence.json')
        remote = ReleaseTransport(draft=False, assets=assets)
        with self.assertRaisesRegex(RuntimeError, 'missing or unexpected'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_unexpected_draft_asset_refuses_publication(self):
        remote = ReleaseTransport(assets={'unexpected.txt': b'extra'})
        with self.assertRaisesRegex(RuntimeError, 'unexpected assets'):
            self.publish(remote)
        self.assertEqual(remote.mutations, [])

    def test_published_fingerprint_must_be_present(self):
        remote = ReleaseTransport(draft=False, assets=self.local_assets())
        with mock.patch.object(publish_release, 'gh_json', side_effect=remote.json), \
                mock.patch.object(publish_release, 'run', side_effect=remote.run):
            with self.assertRaisesRegex(RuntimeError, 'requested fingerprint'):
                publish_release.verify_published_release(self.args.repo, self.args.tag,
                                                        expected_fingerprint='1.5.21:' + 'a' * 64)

    def test_published_assets_must_match_pinned_frozen_hashes(self):
        remote = ReleaseTransport(draft=False, assets=self.local_assets())
        hashes = {name: release_bundle.digest(data) for name, data in remote.assets.items()}
        with mock.patch.object(publish_release, 'gh_json', side_effect=remote.json), \
                mock.patch.object(publish_release, 'run', side_effect=remote.run):
            commit, _ = publish_release.verify_published_release(self.args.repo, self.args.tag,
                                                                expected_asset_hashes=hashes)
            self.assertEqual(commit, self.args.commit)
            hashes['compatibility-manifest.json'] = 'f' * 64
            with self.assertRaisesRegex(RuntimeError, 'pinned frozen bundle'):
                publish_release.verify_published_release(self.args.repo, self.args.tag,
                                                        expected_asset_hashes=hashes)

    def test_dry_run_causes_no_release_asset_or_state_mutation(self):
        self.args.dry_run = True
        remote = ReleaseTransport(commit=None)
        remote.exists = False
        result, recorded = self.publish(remote)
        self.assertEqual(result, 0)
        self.assertEqual(remote.mutations, [])
        self.assertEqual(recorded, [])

    def test_disabled_publication_job_is_job_level(self):
        text = (Path(__file__).parents[1] / '.github/workflows/release.yml').read_text()
        self.assertIn("vars.AUTO_RELEASE_ENABLED == 'true'", text)
        publish_section = text.split('  publish:', 1)[1]
        self.assertIn("vars.AUTO_RELEASE_ENABLED == 'true'", publish_section)


class GitHubReadFailureTest(unittest.TestCase):
    def test_only_explicit_404_counts_as_absent(self):
        for message in ('gh: API rate limit exceeded (HTTP 403)', 'connection reset', 'gh: Unauthorized (HTTP 401)'):
            with self.subTest(message=message), mock.patch.object(publish_release, 'run',
                    return_value=subprocess.CompletedProcess([], 1, '', message)):
                with self.assertRaisesRegex(RuntimeError, 'GitHub read failed'):
                    publish_release.gh_json(['api', 'repos/owner/repo/releases/tags/tag'], missing_ok=True)
        with mock.patch.object(publish_release, 'run',
                               return_value=subprocess.CompletedProcess([], 1, '', 'gh: Not Found (HTTP 404)')):
            self.assertIsNone(publish_release.gh_json(['api', 'repos/owner/repo/releases/tags/tag'], missing_ok=True))


if __name__ == '__main__':
    unittest.main()
