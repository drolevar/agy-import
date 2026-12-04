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
    def run_case(self, *, pr=None, reviews=None, followups=(), response=None, policy_code=0,
                 expected_head=None, allow_deferred=True, actionable=False, generated_tree=None):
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
                mock.patch('maintenance_repair.actionable_review', return_value=(actionable, 'controlled review finding')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if expected_head is None:
                code = automerge.main()
            else:
                code = automerge.merge_candidate('drolevar/agy-import', '7', '/tmp/policy', BASE,
                                                expected_head=expected_head, allow_deferred=allow_deferred, generated_tree=generated_tree)
        return code, out.getvalue(), gh, policy

    def test_no_review_exemption_only_for_exact_generated_tree_and_passing_checks(self):
        for actual, checks, reviews, allowed in (
            ('1'*40, CHECKS, [], True),
            ('2'*40, CHECKS, [], False),
            ('2'*40, CHECKS, [APPROVAL], False),
            ('1'*40, CHECKS[:1], [], False),
            ('1'*40, [CHECKS[0], dict(CHECKS[1], conclusion='NEUTRAL')], [], False),
            ('1'*40, CHECKS, [dict(APPROVAL, state='CHANGES_REQUESTED')], False),
        ):
            with self.subTest(actual=actual, checks=checks, reviews=reviews):
                with mock.patch.object(automerge.subprocess, 'check_output', return_value=actual):
                    _, _, gh, _ = self.run_case(pr=eligible_pr(statusCheckRollup=checks), reviews=reviews,
                                                expected_head=HEAD, generated_tree='1'*40)
                if allowed:
                    self.assert_guarded_mutation(gh, 'mergePullRequest')
                else:
                    self.assertFalse(self.mutations(gh))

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

    def test_pending_check_with_unknown_order_or_requested_status_blocks_merge(self):
        for extra in ({'name':'test','status':'QUEUED'},
                      {'name':'optional workflow','status':'REQUESTED'}):
            with self.subTest(extra=extra):
                pr=eligible_pr(statusCheckRollup=CHECKS+[extra])
                pr['statusCheckRollup'][1]={**CHECKS[1],'startedAt':'2026-12-03T12:00:00Z'}
                _, _, gh, _=self.run_case(pr=pr)
                self.assertEqual(self.mutations(gh),[])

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

    def test_changed_head_invalidates_heartbeat_merge_candidate(self):
        code, out, gh, policy = self.run_case(pr=eligible_pr(headRefOid=OTHER_HEAD), expected_head=HEAD)
        self.assertEqual(code, 0)
        self.assertEqual(outcome(out)['outcome'], 'head_changed')
        self.assertEqual(self.mutations(gh), [])
        policy.assert_not_called()

    def test_changed_base_invalidates_heartbeat_merge_candidate(self):
        code, out, gh, policy = self.run_case(pr=eligible_pr(baseRefOid=OTHER_HEAD), expected_head=HEAD)
        self.assertEqual(code, 0)
        self.assertEqual(outcome(out)['outcome'], 'base_changed')
        self.assertEqual(self.mutations(gh), [])
        policy.assert_not_called()

    def test_later_approval_supersedes_same_reviewer_changes_request(self):
        reviews = [{**APPROVAL, 'id': 1, 'state': 'CHANGES_REQUESTED',
                    'submitted_at': '2026-12-03T10:00:00Z'},
                   {**APPROVAL, 'id': 2, 'submitted_at': '2026-12-03T10:10:00Z'}]
        code, out, gh, _ = self.run_case(reviews=reviews, expected_head=HEAD)
        self.assertEqual(code, 0)
        self.assert_guarded_mutation(gh, 'mergePullRequest')
        self.assertEqual(outcome(out)['outcome'], 'merged_by_controller')

    def test_later_actionable_commented_review_blocks_existing_approval(self):
        reviews = [{**APPROVAL, 'id': 1, 'submitted_at': '2026-12-03T10:00:00Z'},
                   {**APPROVAL, 'id': 2, 'state': 'COMMENTED',
                    'submitted_at': '2026-12-03T10:10:00Z'}]
        code, out, gh, _ = self.run_case(reviews=reviews, expected_head=HEAD, actionable=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.mutations(gh), [])
        self.assertTrue(json.loads(out)['actionable_review'])
        self.assertFalse(json.loads(out)['copilot_current_approval'])

    def test_heartbeat_never_enables_deferred_merge(self):
        for state in ('BLOCKED', 'BEHIND', 'UNSTABLE'):
            with self.subTest(state=state):
                code, out, gh, _ = self.run_case(pr=eligible_pr(mergeStateStatus=state),
                                               expected_head=HEAD, allow_deferred=False)
                self.assertEqual(code, 0)
                self.assertEqual(self.mutations(gh), [])
                self.assertEqual(outcome(out)['outcome'], 'not_ready')


class HeartbeatWorkflowRehearsal(unittest.TestCase):
    WORKFLOWS = ('check-agy-release.yml', 'maintenance-automerge.yml',
                 'maintenance-repair.yml', 'maintenance-reconcile.yml')

    def shell(self, filename):
        workflow = (ROOT / '.github/workflows' / filename).read_text()
        lines = workflow.splitlines()
        index = next(i for i, line in enumerate(lines) if line.strip() == 'run: |')
        indent = len(lines[index]) - len(lines[index].lstrip())
        body = []
        for line in lines[index + 1:]:
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                break
            body.append(line)
        return workflow, textwrap.dedent('\n'.join(body))

    def run_wrapper(self, *, filename='maintenance-automerge.yml', token='synthetic-fixture-token',
                    dry_run='', deployed=True, controller_exit=0):
        workflow, script = self.shell(filename)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            trusted = directory / 'trusted-main'
            trusted.mkdir()
            scripts = trusted / 'scripts'
            scripts.mkdir()
            trace = directory / 'controller.json'
            pr_executed = directory / 'pr-executed'
            untrusted = directory / 'untrusted-pr' / 'scripts'
            untrusted.mkdir(parents=True)
            (untrusted / 'maintenance_pipeline.py').write_text(
                'from pathlib import Path\nPath(' + repr(str(pr_executed)) + ').write_text("executed")\n')
            if deployed:
                (scripts / 'maintenance_pipeline.py').write_text(textwrap.dedent("""\
                    import json, os, pathlib, sys
                    pathlib.Path(os.environ['CONTROLLER_TRACE']).write_text(json.dumps({
                        'args': sys.argv[1:], 'cwd': os.getcwd(),
                        'enabled': os.environ['MAINTENANCE_ENABLED'],
                        'repo': os.environ['GH_REPO']}))
                    sys.exit(int(os.environ['CONTROLLER_EXIT']))
                    """))
            bin_dir = directory / 'bin'
            bin_dir.mkdir()
            calls = directory / 'unexpected-transport'
            for command in ('gh', 'git'):
                executable = bin_dir / command
                executable.write_text('#!/bin/sh\nprintf "%s\n" "$*" >> "$UNEXPECTED_TRANSPORT"\nexit 99\n')
                executable.chmod(0o755)
            env = {'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
                   'GH_REPO': 'drolevar/agy-import', 'GH_TOKEN': token,
                   'MAINTENANCE_ENABLED': 'true', 'AUTO_RELEASE_ENABLED': 'true',
                   'REQUESTED_DRY_RUN': dry_run, 'CONTROLLER_TRACE': str(trace),
                   'CONTROLLER_EXIT': str(controller_exit),
                   'PR_HEAD': str(untrusted.parent), 'GITHUB_HEAD_REF': str(untrusted.parent),
                   'UNEXPECTED_TRANSPORT': str(calls), 'PYTHONDONTWRITEBYTECODE': '1'}
            result = subprocess.run(['bash', '-c', script], cwd=trusted, env=env,
                                    capture_output=True, text=True, timeout=10)
            observed = json.loads(trace.read_text()) if trace.exists() else None
            if observed:
                self.assertEqual(observed['cwd'], str(trusted))
            self.assertFalse(pr_executed.exists(), 'PR-provided controller was executed')
            self.assertFalse(calls.exists(), 'wrapper performed an unexpected Git/GitHub operation')
        return result, observed, workflow

    def test_every_wakeup_uses_the_same_trusted_controller_wrapper(self):
        bodies = []
        for filename in self.WORKFLOWS:
            with self.subTest(workflow=filename):
                workflow, body = self.shell(filename)
                bodies.append(body)
                self.assertIn('ref: main', workflow)
                self.assertIn('fetch-depth: 0', workflow)
                self.assertIn('group: agy-maintenance-controller', workflow)
                result, observed, _ = self.run_wrapper(filename=filename)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(observed['args'], [])
                self.assertEqual(observed['repo'], 'drolevar/agy-import')
        self.assertTrue(all(body == bodies[0] for body in bodies))

    def test_requested_dry_run_reaches_the_trusted_controller(self):
        result, observed, _ = self.run_wrapper(dry_run='true')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(observed['args'], ['--dry-run'])

    def test_missing_token_stops_before_controller_execution(self):
        result, observed, _ = self.run_wrapper(token='')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNone(observed)
        self.assertIn('no maintenance mutations', result.stdout)

    def test_missing_trusted_controller_does_not_fall_back_to_pr_code(self):
        result, observed, _ = self.run_wrapper(deployed=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNone(observed)
        self.assertIn('not deployed on main yet', result.stdout)

    def test_controller_failure_is_not_reported_as_wrapper_success(self):
        result, observed, _ = self.run_wrapper(controller_exit=42)
        self.assertEqual(result.returncode, 42)
        self.assertIsNotNone(observed)


if __name__ == '__main__':
    unittest.main()
