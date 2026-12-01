import contextlib
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import maintenance_automerge as automerge

HEAD = 'a' * 40
BASE = 'b' * 40
MERGE = 'c' * 40
OTHER_HEAD = 'd' * 40
COPILOT = 'copilot-pull-request-reviewer[bot]'
APPROVAL = {'commit_id': HEAD, 'state': 'APPROVED', 'user': {'login': COPILOT}}
CHECKS = [
    {'name': 'maintenance-gate', 'conclusion': 'SUCCESS'},
    {'name': 'test', 'conclusion': 'SUCCESS'},
]


def cp(stdout='', code=0, stderr=''):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def eligible_pr(**changes):
    pr = {
        'id': 'PR_id', 'number': 7, 'state': 'OPEN', 'isDraft': False,
        'baseRefName': 'main', 'baseRefOid': BASE,
        'headRefName': 'maintenance/agy-1-5-20', 'headRefOid': HEAD,
        'headRepository': {'name': 'agy-import'},
        'headRepositoryOwner': {'login': 'drolevar'},
        'statusCheckRollup': copy.deepcopy(CHECKS),
        'mergeStateStatus': 'CLEAN', 'mergeable': 'MERGEABLE',
        'mergedAt': None, 'mergeCommit': None,
    }
    pr.update(changes)
    return pr


def merged_pr(**changes):
    pr = eligible_pr(state='MERGED', mergedAt='2026-12-01T10:00:00Z',
                     mergeCommit={'oid': MERGE})
    pr.update(changes)
    return pr


def merge_response(**changes):
    result = {
        'number': 7, 'merged': True, 'mergedAt': '2026-12-01T10:00:00Z',
        'headRefOid': HEAD, 'mergeCommit': {'oid': MERGE},
    }
    result.update(changes)
    return cp(json.dumps({'data': {'mergePullRequest': {'pullRequest': result}}}))


def outcome(output):
    decoder = json.JSONDecoder()
    found = []
    for offset, char in enumerate(output):
        if char != '{':
            continue
        try:
            value, _ = decoder.raw_decode(output[offset:])
        except ValueError:
            continue
        if isinstance(value, dict) and 'outcome' in value:
            found.append(value)
    if not found:
        raise AssertionError(f'No structured outcome in output: {output}')
    return found[-1]


class AutomergeRehearsal(unittest.TestCase):
    def run_case(self, *, pr=None, reviews=None, followups=(), response=None, policy_code=0):
        snapshots = [pr or eligible_pr(), *followups]
        reviews = [copy.deepcopy(APPROVAL)] if reviews is None else reviews
        response = merge_response() if response is None else response

        def fake_gh(args, check=True):
            if args[:2] == ['pr', 'view']:
                self.assertEqual(args[2], '7')
                self.assertEqual(args[args.index('--repo') + 1], 'drolevar/agy-import')
                self.assertTrue(snapshots, 'unexpected extra PR read')
                snapshot = snapshots.pop(0)
                if isinstance(snapshot, Exception):
                    raise snapshot
                return cp(json.dumps(snapshot))
            if args[:2] == ['api', 'repos/drolevar/agy-import/pulls/7/reviews']:
                return cp(json.dumps(reviews))
            if args[:2] == ['api', 'graphql']:
                if isinstance(response, Exception):
                    raise response
                return response
            raise AssertionError(args)

        env = {'GH_REPO': 'drolevar/agy-import', 'PR_NUMBER': '7',
               'TRUSTED_POLICY': '/tmp/policy', 'PR_BASE': BASE}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(automerge, 'gh', side_effect=fake_gh) as gh, \
                mock.patch.object(automerge.subprocess, 'run', return_value=cp(code=policy_code)) as policy, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = automerge.main()
        return code, out.getvalue(), gh, policy

    def mutations(self, gh):
        return [call.args[0] for call in gh.call_args_list
                if call.args[0][:2] == ['api', 'graphql']]

    def reads(self, gh):
        return [call.args[0] for call in gh.call_args_list
                if call.args[0][:2] == ['pr', 'view']]

    def assert_guarded_mutation(self, gh, operation):
        calls = self.mutations(gh)
        self.assertEqual(len(calls), 1)
        args = calls[0]
        query = next(arg.removeprefix('query=') for arg in args if arg.startswith('query='))
        compact = ''.join(query.split())
        self.assertIn(operation + '(', compact)
        self.assertIn('mergeMethod:SQUASH', compact)
        self.assertIn('expectedHeadOid:$sha', compact)
        self.assertIn('sha=' + HEAD, args)
        self.assertIn('id=PR_id', args)
        return compact

    def test_clean_pr_directly_squashes_the_exact_approved_head(self):
        code, out, gh, policy = self.run_case()
        self.assertEqual(code, 0)
        query = self.assert_guarded_mutation(gh, 'mergePullRequest')
        self.assertNotIn('enablePullRequestAutoMerge', query)
        self.assertEqual(len(self.reads(gh)), 1)
        policy.assert_called_once_with(['python3', '/tmp/policy', BASE, HEAD],
                                       capture_output=True, text=True)
        result = outcome(out)
        self.assertEqual(result['outcome'], 'merged_by_controller')
        self.assertTrue(result['merge'])
        self.assertEqual(result['head'], HEAD)
        self.assertEqual(result['merge_commit'], MERGE)

    def test_eligible_deferred_states_keep_sha_guarded_auto_merge(self):
        response = cp(json.dumps({'data': {'enablePullRequestAutoMerge': {
            'pullRequest': {'number': 7, 'autoMergeRequest': {'enabledAt': '2026-12-01T10:00:00Z'}}}}}))
        for state in ('BLOCKED', 'BEHIND', 'UNSTABLE'):
            with self.subTest(state=state):
                code, out, gh, _ = self.run_case(pr=eligible_pr(mergeStateStatus=state), response=response)
                self.assertEqual(code, 0)
                query = self.assert_guarded_mutation(gh, 'enablePullRequestAutoMerge')
                self.assertNotIn('mergePullRequest(', query)
                self.assertEqual(outcome(out)['outcome'], 'deferred')

    def test_unknown_or_conflicting_mergeability_never_mutates(self):
        for state, mergeable in [('CLEAN', 'UNKNOWN'), ('CLEAN', 'CONFLICTING'),
                                 ('UNKNOWN', 'MERGEABLE'), ('DIRTY', 'CONFLICTING')]:
            with self.subTest(state=state, mergeable=mergeable):
                _, _, gh, _ = self.run_case(pr=eligible_pr(mergeStateStatus=state, mergeable=mergeable))
                self.assertEqual(self.mutations(gh), [])

    def test_initial_merged_pr_records_noop_without_policy_or_mutation(self):
        code, out, gh, policy = self.run_case(pr=merged_pr())
        self.assertEqual(code, 0)
        self.assertEqual(self.mutations(gh), [])
        policy.assert_not_called()
        self.assertEqual(len(gh.call_args_list), 1)
        result = outcome(out)
        self.assertEqual(result['outcome'], 'already_merged')
        self.assertFalse(result['merge'])
        self.assertEqual(result['merge_commit'], MERGE)

    def test_closed_unmerged_is_not_a_successful_merge(self):
        code, out, gh, policy = self.run_case(pr=eligible_pr(state='CLOSED'))
        self.assertEqual(code, 0)
        self.assertEqual(self.mutations(gh), [])
        policy.assert_not_called()
        self.assertFalse(json.loads(out)['merge'])
        for success in ('already_merged', 'recovered_merge', 'merged_by_controller'):
            self.assertNotIn(success, out)

    def test_uncertain_direct_response_recovers_once_at_the_attempted_head(self):
        failures = [cp(code=1, stderr='connection lost'),
                    cp(json.dumps({'errors': [{'message': 'response uncertain'}]})), cp('not JSON')]
        for response in failures:
            with self.subTest(response=str(response)):
                code, out, gh, _ = self.run_case(response=response, followups=[merged_pr()])
                self.assertEqual(code, 0)
                self.assert_guarded_mutation(gh, 'mergePullRequest')
                self.assertEqual(len(self.reads(gh)), 2)
                result = outcome(out)
                self.assertEqual(result['outcome'], 'recovered_merge')
                self.assertTrue(result['merge'])
                self.assertEqual(result['head'], HEAD)
                self.assertEqual(result['merge_commit'], MERGE)

    def test_unconfirmed_direct_response_cannot_claim_merge(self):
        for response in [merge_response(merged=False), merge_response(headRefOid=OTHER_HEAD),
                         merge_response(mergeCommit=None), merge_response(mergeCommit={}),
                         cp('{}'), cp(json.dumps({'data': {'mergePullRequest': None}}))]:
            with self.subTest(response=response.stdout):
                code, out, gh, _ = self.run_case(response=response, followups=[eligible_pr()])
                self.assertNotEqual(code, 0)
                self.assert_guarded_mutation(gh, 'mergePullRequest')
                self.assertEqual(len(self.reads(gh)), 2)
                self.assertFalse(outcome(out)['merge'])

    def test_failed_merge_never_retries_or_accepts_an_unconfirmed_or_different_head(self):
        # An open PR can expose a test-merge commit; its presence alone proves nothing.
        followups = [eligible_pr(mergeCommit={'oid': MERGE}),
                     eligible_pr(headRefOid=OTHER_HEAD), eligible_pr(state='CLOSED'),
                     merged_pr(headRefOid=OTHER_HEAD), merged_pr(mergeCommit=None),
                     RuntimeError('confirmation unavailable')]
        for followup in followups:
            with self.subTest(followup=str(followup)):
                code, out, gh, _ = self.run_case(
                    response=cp(code=1, stderr='merge rejected or response lost'), followups=[followup])
                self.assertNotEqual(code, 0)
                self.assert_guarded_mutation(gh, 'mergePullRequest')
                self.assertEqual(len(self.reads(gh)), 2)
                self.assertFalse(outcome(out)['merge'])

    def test_review_guards_protect_direct_and_deferred_operations(self):
        cases = [[], [{**APPROVAL, 'commit_id': OTHER_HEAD}],
                 [{**APPROVAL, 'user': {'login': 'another-reviewer'}}],
                 [APPROVAL, {**APPROVAL, 'state': 'CHANGES_REQUESTED'}]]
        for state in ('CLEAN', 'BLOCKED'):
            for reviews in cases:
                with self.subTest(state=state, reviews=reviews):
                    _, _, gh, _ = self.run_case(pr=eligible_pr(mergeStateStatus=state), reviews=reviews)
                    self.assertEqual(self.mutations(gh), [])

    def test_check_guards_protect_direct_and_deferred_operations(self):
        cases = [CHECKS[:1], [CHECKS[0], {'name': 'test', 'conclusion': 'FAILURE'}],
                 CHECKS + [{'name': 'extra-check', 'status': 'IN_PROGRESS', 'conclusion': None}]]
        for state in ('CLEAN', 'BLOCKED'):
            for checks in cases:
                with self.subTest(state=state, checks=checks):
                    _, _, gh, _ = self.run_case(pr=eligible_pr(mergeStateStatus=state, statusCheckRollup=checks))
                    self.assertEqual(self.mutations(gh), [])

    def test_identity_guards_protect_direct_and_deferred_operations(self):
        cases = [{'isDraft': True}, {'baseRefName': 'other'}, {'headRefName': 'feature/untrusted'},
                 {'headRepositoryOwner': {'login': 'another-owner'}},
                 {'headRepository': {'name': 'another-repository'}}]
        for state in ('CLEAN', 'BLOCKED'):
            for change in cases:
                with self.subTest(state=state, change=change):
                    _, _, gh, policy = self.run_case(pr=eligible_pr(mergeStateStatus=state, **change))
                    self.assertEqual(self.mutations(gh), [])
                    policy.assert_not_called()

    def test_trusted_policy_failure_protects_direct_and_deferred_operations(self):
        for state in ('CLEAN', 'BLOCKED'):
            with self.subTest(state=state):
                _, _, gh, policy = self.run_case(pr=eligible_pr(mergeStateStatus=state), policy_code=1)
                self.assertEqual(self.mutations(gh), [])
                policy.assert_called_once()


class AutomergeWorkflowRehearsal(unittest.TestCase):
    def run_wrapper(self, snapshots):
        workflow = (ROOT / '.github/workflows/maintenance-automerge.yml').read_text()
        script = textwrap.dedent(workflow.split('        run: |\n', 1)[1])
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            bin_dir = directory / 'bin'
            bin_dir.mkdir()
            gh = bin_dir / 'gh'
            gh.write_text(textwrap.dedent('''\
                #!/usr/bin/env python3
                import json, os, pathlib, sys
                args = sys.argv[1:]
                assert args[:2] == ['pr', 'view'], args
                counter = pathlib.Path(os.environ['READ_COUNTER'])
                index = int(counter.read_text()) if counter.exists() else 0
                fixtures = json.loads(os.environ['FIXTURE_PRS'])
                assert index < len(fixtures), 'unexpected extra PR read'
                pr = fixtures[index]
                counter.write_text(str(index + 1))
                if '--jq' not in args:
                    print(json.dumps(pr))
                elif args[args.index('--jq') + 1] == '.state':
                    print(pr['state'])
                else:
                    assert args[args.index('--json') + 1] == 'state,baseRefOid,headRefName', args
                    print('\\t'.join(pr[field] for field in ('state', 'baseRefOid', 'headRefName')))
                '''))
            git = bin_dir / 'git'
            git.write_text(textwrap.dedent('''\
                #!/bin/sh
                printf "%s\\n" "$*" >> "$GIT_CALLS"
                case "$1" in
                  show) echo '# unused trusted policy fixture'; exit 0 ;;
                  fetch) exit 42 ;;
                  *) exit 99 ;;
                esac
                '''))
            gh.chmod(0o755)
            git.chmod(0o755)
            calls = directory / 'git-calls'
            env = {'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
                   'GH_REPO': 'drolevar/agy-import', 'REVIEW_PR_NUMBER': '7',
                   'RUN_JSON': '[]', 'RUNNER_TEMP': temporary,
                   'FIXTURE_PRS': json.dumps(snapshots),
                   'READ_COUNTER': str(directory / 'read-counter'),
                   'GIT_CALLS': str(calls), 'PYTHONDONTWRITEBYTECODE': '1'}
            result = subprocess.run(['bash', '-c', script], cwd=ROOT, env=env,
                                    capture_output=True, text=True, timeout=10)
            git_calls = calls.read_text().splitlines() if calls.exists() else []
        return result, git_calls

    def test_non_open_pr_stops_before_fetching_a_deleted_source_branch(self):
        for pr in (merged_pr(), eligible_pr(state='CLOSED')):
            with self.subTest(state=pr['state']):
                result, git_calls = self.run_wrapper([pr, pr])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(git_calls, [])
                report = outcome(result.stdout) if pr['state'] == 'MERGED' else json.loads(result.stdout)
                self.assertFalse(report['merge'])
                if pr['state'] == 'MERGED':
                    self.assertEqual(report['outcome'], 'already_merged')
                    self.assertEqual(report['merge_commit'], MERGE)
                else:
                    for success in ('already_merged', 'recovered_merge', 'merged_by_controller'):
                        self.assertNotIn(success, result.stdout)

    def test_source_branch_deleted_during_fetch_is_reconciled_only_after_merge(self):
        result, git_calls = self.run_wrapper([eligible_pr(), merged_pr(), merged_pr()])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sum(call.startswith('fetch ') for call in git_calls), 1)
        self.assertEqual(outcome(result.stdout)['outcome'], 'already_merged')
        self.assertEqual(outcome(result.stdout)['merge_commit'], MERGE)

    def test_fetch_failure_while_still_open_remains_a_failure(self):
        result, git_calls = self.run_wrapper([eligible_pr(), eligible_pr()])
        self.assertEqual(result.returncode, 42, result.stdout + result.stderr)
        self.assertEqual(sum(call.startswith('fetch ') for call in git_calls), 1)


if __name__ == '__main__':
    unittest.main()
