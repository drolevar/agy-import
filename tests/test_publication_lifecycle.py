import copy
import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import check_agy_release as store
import publication_lifecycle as lifecycle

REPO = 'drolevar/agy-import'
COMMIT = 'a' * 40
WORKFLOW_HEAD = 'b' * 40
VERSION = '0.1.2'
FINGERPRINT = '1.5.21:' + 'c' * 64
BUILD = {'release_tag': '1.5.21', 'version': '1.5.21', 'archive_sha256': 'c' * 64}


def cp(value=None, code=0, error=''):
    return subprocess.CompletedProcess([], code, '' if value is None else json.dumps(value), error)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.state = copy.deepcopy(store.EMPTY)
        self.state['pipeline'] = {'active_fingerprint': FINGERPRINT, 'publications': {}}
        self.revision = 0
        self.saves = []
        self.dispatches = []
        self.runs = {}
        self.jobs = {}
        self.artifacts = {}
        self.zip_bytes = {}
        self.release = None
        self.accept_dispatch = True
        self.dispatch_code = 0
        self.conflict = False
        self.manifest = {'schema_version': 2, 'helper_version': VERSION, 'commit_sha': COMMIT,
                         'certified_agy_builds': [copy.deepcopy(BUILD)],
                         'provenance': {'run_id': 101, 'run_attempt': 1}}
        patches = [
            mock.patch.object(store, 'remote_state', side_effect=self.load),
            mock.patch.object(store, 'save_remote', side_effect=self.save),
            mock.patch.object(lifecycle, 'gh', side_effect=self.gh),
            mock.patch.object(lifecycle.publish_release, 'release_info', side_effect=lambda *a, **kw: self.release),
            mock.patch.object(lifecycle.publish_release, 'verify_published_release', side_effect=self.verify),
            mock.patch.object(lifecycle, 'fetch_zip', side_effect=self.fetch),
            mock.patch.object(lifecycle.release_bundle, 'validate_bundle', side_effect=self.validate_bundle),
        ]
        self.mocks = [patch.start() for patch in patches]
        for patch in patches:
            self.addCleanup(patch.stop)

    def load(self, repo):
        self.assertEqual(repo, REPO)
        return copy.deepcopy(self.state), str(self.revision)

    def save(self, repo, state, blob, message):
        self.assertEqual(repo, REPO)
        if self.conflict or blob != str(self.revision):
            raise store.StateConflict('simulated concurrent update')
        self.state = copy.deepcopy(state)
        self.revision += 1
        self.saves.append(message)
        return str(self.revision)

    def record(self):
        return self.state['pipeline']['publications'][COMMIT]

    def workflow_run(self, run_id, reservation, **changes):
        result = {'id': run_id, 'path': lifecycle.WORKFLOW, 'event': 'workflow_dispatch',
                  'head_branch': 'main', 'head_sha': WORKFLOW_HEAD,
                  'repository': {'full_name': REPO}, 'head_repository': {'full_name': REPO},
                  'display_title': lifecycle.RUN_PREFIX + reservation,
                  'status': 'queued', 'conclusion': None, 'run_attempt': 1,
                  'html_url': f'https://github.com/{REPO}/actions/runs/{run_id}'}
        result.update(changes)
        return result

    def gh(self, args, check=True):
        if args[:2] == ['workflow', 'run']:
            self.assertEqual(args[2], 'release.yml')
            self.assertIn('commit_sha=' + COMMIT, args)
            record = self.record()
            reservation = record['reservation_id']
            self.assertIn('reservation_id=' + reservation, args)
            self.assertEqual(record['attempts'], len(self.dispatches) + 1)
            self.assertEqual(record['status'], 'reserved', 'dispatch must follow durable reservation')
            self.dispatches.append(copy.deepcopy(args))
            if self.accept_dispatch:
                number = 100 + len(self.dispatches)
                self.runs[number] = self.workflow_run(number, reservation)
            return cp(code=self.dispatch_code, error='response lost' if self.dispatch_code else '')
        self.assertEqual(args[0], 'api')
        suffix = args[1].removeprefix(f'repos/{REPO}/')
        path = suffix.split('?')[0]
        if path == 'actions/workflows/release.yml/runs':
            return cp({'workflow_runs': list(self.runs.values())})
        parts = path.split('/')
        if parts[:2] == ['actions', 'runs']:
            run_id = int(parts[2])
            if len(parts) == 3:
                return cp(self.runs[run_id]) if run_id in self.runs else cp(code=1, error='HTTP 404')
            if parts[3] == 'jobs':
                return cp({'jobs': self.jobs.get(run_id, [])})
            if parts[3] == 'artifacts':
                return cp({'artifacts': [a for a in self.artifacts.values()
                                         if a['workflow_run']['id'] == run_id]})
        if parts[:2] == ['actions', 'artifacts']:
            artifact = self.artifacts.get(int(parts[2]))
            return cp(artifact) if artifact else cp(code=1, error='HTTP 404')
        self.fail('unexpected GitHub command: ' + repr(args))

    def verify(self, repo, tag, expected_commit=None, expected_fingerprint=None, **kwargs):
        self.assertEqual((repo, tag, expected_commit, expected_fingerprint),
                         (REPO, 'helper/v' + VERSION, COMMIT, FINGERPRINT))
        self.assertIs(self.release, kwargs['release'])
        existing = self.state['pipeline']['publications'].get(COMMIT, {})
        self.assertEqual(kwargs.get('expected_asset_hashes'), existing.get('bundle', {}).get('asset_sha256'))
        return COMMIT, copy.deepcopy(self.manifest)

    def fetch(self, repo, artifact_id, destination):
        self.assertEqual(repo, REPO)
        Path(destination).write_bytes(self.zip_bytes[artifact_id])

    def validate_bundle(self, directory, commit, tag, repository=None, run_id=None):
        self.assertEqual((commit, tag, repository, run_id), (COMMIT, 'helper/v' + VERSION, REPO, 101))
        return list(Path(directory).iterdir()), copy.deepcopy(self.manifest)

    def tick(self, dry_run=False):
        return lifecycle.advance(REPO, FINGERPRINT, COMMIT, VERSION, dry_run=dry_run)

    def certified_artifact(self, *, run_id=101, attempt=1, job_conclusion='success'):
        self.jobs[run_id] = [{'id': 900, 'name': 'certify', 'status': 'completed',
                              'conclusion': job_conclusion, 'run_attempt': attempt}]
        self.manifest['provenance'] = {'run_id': run_id, 'run_attempt': attempt}
        names = [lifecycle.release_bundle.archive_name(VERSION), 'compatibility-manifest.json',
                 'certification-evidence.json', 'SHA256SUMS']
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for name in names:
                archive.writestr(name, ('frozen bytes for ' + name).encode())
        raw = data.getvalue()
        self.zip_bytes[201] = raw
        self.artifacts[201] = {'id': 201, 'name': 'release-bundle-' + COMMIT, 'expired': False,
                               'size_in_bytes': len(raw), 'digest': 'sha256:' + hashlib.sha256(raw).hexdigest(),
                               'workflow_run': {'id': run_id}}
        return self.artifacts[201]

    def test_reserve_before_dispatch_and_dry_run_has_no_remote_effects(self):
        before = copy.deepcopy(self.state)
        self.assertEqual(self.tick(dry_run=True)['status'], 'would_dispatch')
        self.assertEqual(self.state, before)
        self.assertEqual(self.dispatches, [])
        self.assertEqual(self.saves, [])
        self.assertEqual(self.tick()['status'], 'dispatched')
        self.assertEqual(self.record()['attempts'], 1)
        self.assertEqual(len(self.dispatches), 1)

    def test_slot_mismatch_cannot_dispatch_or_mutate(self):
        self.state['pipeline']['active_fingerprint'] = 'another'
        self.assertEqual(self.tick()['status'], 'not_active')
        self.assertEqual(self.saves, [])
        self.assertEqual(self.dispatches, [])

    def test_state_conflict_prevents_dispatch(self):
        self.conflict = True
        with self.assertRaises(store.StateConflict):
            self.tick()
        self.assertEqual(self.dispatches, [])
        self.assertEqual(self.state['pipeline']['publications'], {})

    def test_lost_dispatch_response_finds_exact_reservation_despite_different_workflow_sha(self):
        self.dispatch_code = 1
        first = self.tick()
        self.assertEqual(first['status'], 'dispatch_uncertain')
        self.assertNotEqual(self.runs[101]['head_sha'], COMMIT)
        second = self.tick()
        self.assertEqual(second['status'], 'running')
        self.assertEqual(self.record()['reservation_id'], first['reservation_id'])
        self.assertEqual(self.record()['attempts'], 1)
        self.assertEqual(len(self.dispatches), 1)

    def test_invisible_run_is_retained_then_blocked_and_can_later_reconcile(self):
        self.accept_dispatch = False
        first = self.tick()
        for expected in ('dispatch_uncertain', 'dispatch_uncertain', 'blocked'):
            self.assertEqual(self.tick()['status'], expected)
        self.assertEqual(len(self.dispatches), 1)
        self.runs[101] = self.workflow_run(101, first['reservation_id'])
        self.assertEqual(self.tick()['status'], 'running')
        self.assertEqual(self.record()['attempts'], 1)
        self.assertEqual(len(self.dispatches), 1)

    def test_duplicate_matching_runs_block_without_new_allocation(self):
        first = self.tick()
        self.runs[102] = self.workflow_run(102, first['reservation_id'])
        self.assertEqual(self.tick()['status'], 'blocked')
        self.assertEqual(len(self.dispatches), 1)

    def test_three_non_ai_publication_reservations_are_a_hard_bound(self):
        for attempt in range(1, 4):
            self.assertEqual(self.tick()['status'], 'dispatched')
            run_id = 100 + attempt
            self.runs[run_id].update(status='completed', conclusion='failure')
            self.jobs[run_id] = [{'id': run_id, 'name': 'certify', 'status': 'completed',
                                  'conclusion': 'failure', 'run_attempt': 1}]
        self.assertEqual(self.tick()['status'], 'blocked')
        self.assertEqual(self.record()['attempts'], 3)
        self.assertEqual(len(self.dispatches), 3)
        self.assertEqual(self.state['attempted'], {}, 'publication must not consume AI attempts')

    def test_verified_publication_overrides_stale_failure_but_does_not_clear_slot(self):
        self.tick()
        self.certified_artifact()
        lifecycle.pin(REPO, COMMIT, self.record()['reservation_id'], 101)
        self.record()['status'] = 'blocked'
        self.release = {'isDraft': False, 'assets': []}
        self.assertEqual(self.tick()['status'], 'published')
        self.assertEqual(self.record()['published_commit'], COMMIT)
        self.assertEqual(self.state['published'][FINGERPRINT]['commit_sha'], COMMIT)
        self.assertEqual(self.state['pipeline']['active_fingerprint'], FINGERPRINT)
        self.assertEqual(len(self.dispatches), 1)

    def test_published_verification_is_bound_to_all_frozen_asset_hashes(self):
        self.tick()
        self.certified_artifact()
        lifecycle.pin(REPO, COMMIT, self.record()['reservation_id'], 101)
        hashes = self.record()['bundle']['asset_sha256']
        self.assertEqual(set(hashes), {lifecycle.release_bundle.archive_name(VERSION),
                                      'compatibility-manifest.json', 'certification-evidence.json', 'SHA256SUMS'})
        self.release = {'isDraft': False}
        self.assertEqual(self.tick()['status'], 'published')

    def test_dry_run_of_completed_failed_publication_preserves_bundle_and_budget(self):
        self.tick()
        self.certified_artifact()
        lifecycle.pin(REPO, COMMIT, self.record()['reservation_id'], 101)
        self.runs[101].update(status='completed', conclusion='failure')
        self.release = {'isDraft': True}
        before, saves = copy.deepcopy(self.state), len(self.saves)
        self.assertEqual(self.tick(dry_run=True)['status'], 'would_dispatch')
        self.assertEqual(self.state, before)
        self.assertEqual(len(self.saves), saves)
        self.assertEqual(len(self.dispatches), 1)

    def test_failed_remote_release_verification_cannot_mark_completion(self):
        self.tick()
        self.certified_artifact()
        lifecycle.pin(REPO, COMMIT, self.record()['reservation_id'], 101)
        self.release = {'isDraft': False}
        before = copy.deepcopy(self.state)
        with mock.patch.object(lifecycle.publish_release, 'verify_published_release',
                               side_effect=RuntimeError('asset digest mismatch')):
            with self.assertRaisesRegex(RuntimeError, 'asset digest mismatch'):
                self.tick()
        self.assertEqual(self.state, before)
        self.assertNotIn(FINGERPRINT, self.state['published'])

    def test_published_without_frozen_provenance_does_not_advance(self):
        self.release = {'isDraft': False}
        result = self.tick()
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('frozen', result['reason'])
        self.assertEqual(self.dispatches, [])
        self.assertNotIn(FINGERPRINT, self.state['published'])

    def test_failed_publish_recovers_successful_certification_bundle_and_reuses_bytes(self):
        first = self.tick()
        self.runs[101].update(status='completed', conclusion='failure')
        self.certified_artifact()
        self.release = {'isDraft': True}
        self.assertEqual(self.tick()['status'], 'dispatched')
        original = copy.deepcopy(self.record()['bundle'])
        self.assertEqual(original['run_id'], 101)
        self.assertEqual(self.record()['attempts'], 2)
        self.assertNotEqual(first['reservation_id'], self.record()['reservation_id'])
        prepared = lifecycle.prepare(REPO, COMMIT, self.record()['reservation_id'], 102)
        self.assertEqual(prepared['bundle_available'], 'true')
        self.assertEqual(lifecycle.pin(REPO, COMMIT, self.record()['reservation_id'], 102), original)
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'assets'
            lifecycle.download(REPO, COMMIT, target)
            actual = {p.name: p.read_bytes() for p in target.iterdir()}
            with zipfile.ZipFile(io.BytesIO(self.zip_bytes[201])) as archive:
                expected = {name: archive.read(name) for name in archive.namelist()}
            self.assertEqual(actual, expected)
            lifecycle.download(REPO, COMMIT, target)
            self.assertEqual({p.name: p.read_bytes() for p in target.iterdir()}, expected)
        self.assertEqual(self.record()['bundle'], original)

    def test_expired_bundle_after_partial_draft_blocks_without_recertifying(self):
        self.tick()
        self.certified_artifact()
        lifecycle.pin(REPO, COMMIT, self.record()['reservation_id'], 101)
        self.runs[101].update(status='completed', conclusion='failure')
        self.artifacts[201]['expired'] = True
        self.release = {'isDraft': True}
        result = self.tick()
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('expired', result['reason'])
        self.assertEqual(len(self.dispatches), 1)

    def test_unfinished_draft_without_reservation_cannot_create_replacement_evidence(self):
        self.release = {'isDraft': True}
        self.assertEqual(self.tick()['status'], 'blocked')
        self.assertEqual(self.dispatches, [])
        self.assertEqual(self.record()['attempts'], 0)

    def test_prepare_requires_exact_trusted_run_and_live_reservation(self):
        with self.assertRaisesRegex(ValueError, 'reservation is missing'):
            lifecycle.prepare(REPO, COMMIT, 'invented', 101)
        self.tick()
        reservation = self.record()['reservation_id']
        variants = [{'event': 'pull_request'}, {'path': '.github/workflows/helper.yml'},
                    {'head_branch': 'feature'}, {'head_repository': {'full_name': 'attacker/fork'}},
                    {'display_title': lifecycle.RUN_PREFIX + 'different'}]
        for change in variants:
            with self.subTest(change=change):
                original = copy.deepcopy(self.runs[101])
                self.runs[101].update(change)
                with self.assertRaises(ValueError):
                    lifecycle.prepare(REPO, COMMIT, reservation, 101)
                self.runs[101] = original
        self.assertEqual(lifecycle.prepare(REPO, COMMIT, reservation, 101)['bundle_available'], 'false')

    def test_pin_requires_successful_certification_job_for_original_attempt(self):
        self.tick()
        self.certified_artifact(job_conclusion='failure')
        reservation = self.record()['reservation_id']
        with self.assertRaisesRegex(ValueError, 'successful trusted certification'):
            lifecycle.pin(REPO, COMMIT, reservation, 101)
        self.jobs[101][0].update(conclusion='success', run_attempt=2)
        with self.assertRaisesRegex(ValueError, 'successful trusted certification'):
            lifecycle.pin(REPO, COMMIT, reservation, 101)
        self.assertNotIn('bundle', self.record())

    def test_successful_certification_with_unavailable_artifact_never_rebuilds(self):
        self.tick()
        self.runs[101].update(status='completed', conclusion='failure')
        self.jobs[101] = [{'id': 9, 'name': 'certify', 'status': 'completed',
                          'conclusion': 'success', 'run_attempt': 1}]
        result = self.tick()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(len(self.dispatches), 1)

    def test_pinned_artifact_digest_or_existing_destination_cannot_be_overwritten(self):
        self.tick()
        self.certified_artifact()
        lifecycle.pin(REPO, COMMIT, self.record()['reservation_id'], 101)
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'assets'
            lifecycle.download(REPO, COMMIT, target)
            marker = target / 'SHA256SUMS'
            marker.write_text('locally conflicting bytes')
            with self.assertRaisesRegex(ValueError, 'overwrite existing'):
                lifecycle.download(REPO, COMMIT, target)
            self.assertEqual(marker.read_text(), 'locally conflicting bytes')
            self.artifacts[201]['digest'] = 'sha256:' + '0' * 64
            with self.assertRaisesRegex(ValueError, 'digest changed'):
                lifecycle.download(REPO, COMMIT, Path(temporary) / 'different')


class ZipExtractionTests(unittest.TestCase):
    def extract(self, members, digest=None):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / 'artifact.zip'
            with zipfile.ZipFile(archive, 'w') as zipped:
                for member, value in members:
                    zipped.writestr(member, value)
            actual = hashlib.sha256(archive.read_bytes()).hexdigest()
            lifecycle.extract_zip(archive, Path(temporary) / 'out', 'sha256:' + (digest or actual), VERSION)

    def good(self):
        return [(lifecycle.release_bundle.archive_name(VERSION), b'archive'),
                ('compatibility-manifest.json', b'{}'), ('certification-evidence.json', b'{}'),
                ('SHA256SUMS', b'hashes')]

    def test_zip_digest_is_checked_before_extraction(self):
        with self.assertRaisesRegex(ValueError, 'ZIP digest mismatch'):
            self.extract(self.good(), digest='0' * 64)

    def test_traversal_extra_entries_duplicate_names_and_symlinks_are_rejected(self):
        bad = [self.good()[:-1] + [('../SHA256SUMS', b'escape')],
               self.good() + [('extra', b'extra')],
               self.good()[:-1] + [('compatibility-manifest.json', b'duplicate')]]
        for members in bad:
            with self.subTest(names=[name for name, _ in members]):
                with self.assertRaisesRegex(ValueError, 'four flat'):
                    self.extract(members)
        link = zipfile.ZipInfo('SHA256SUMS')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaisesRegex(ValueError, 'non-regular'):
            self.extract(self.good()[:-1] + [(link, b'/tmp/target')])


if __name__ == '__main__':
    unittest.main()
