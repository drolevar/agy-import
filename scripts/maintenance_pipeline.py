#!/usr/bin/env python3
"""Trusted heartbeat for the complete, serialized AGY maintenance lifecycle.

All event workflows are wakeups for this controller. No PR code is executed here;
only trusted controllers, Git objects, and GitHub metadata are consumed.
"""
import argparse
import copy
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from candidate_review_evidence import candidate_review_evidence, review_comment
import check_agy_release as state_store
import maintenance_automerge as automerge
import maintenance_repair as repair
import publication_lifecycle as publication
import test_first

UPSTREAM = 'google-antigravity/antigravity-cli'
MIN_VERSION = (1, 5, 21)
ASSET = 'agy_cli_linux_x64.tar.gz'
FINGERPRINT = re.compile(r'^agy-maintenance-fingerprint:(v?\d+\.\d+\.\d+:[0-9a-f]{64})\s*$', re.M)
ALLOWED = ('cmd/agy-import/', 'internal/antigravity/', 'internal/protocol/',
           'compatibility/', 'testdata/', 'docs/release-notes/')
EXACT_ALLOWED = {'go.mod', 'go.sum', 'release/intent.json'}
SHA = re.compile(r'^[0-9a-f]{40}$')


def gh(args, check=True):
    return state_store.gh(args, check=check)


def git(*args, check=True, env=None):
    cp = subprocess.run(['git', *args], capture_output=True, text=True, env=env)
    if check and cp.returncode:
        raise RuntimeError(cp.stderr or cp.stdout or 'git operation failed')
    return cp


def api_pages(endpoint):
    return repair.json_pages(gh(['api', endpoint, '--paginate']).stdout)


def version_tuple(version):
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', version or '')
    if not match:
        raise ValueError('expected an exact stable three-part version')
    return tuple(map(int, match.groups()))


def fingerprint(identity):
    return identity['tag'] + ':' + identity['asset_digest']


def release_identities(releases):
    """Admission starts after commissioning; historical failures are not retried."""
    identities = []
    for release in releases:
        if release.get('draft') or release.get('prerelease'):
            continue
        try:
            version = version_tuple(release.get('tag_name'))
        except ValueError:
            continue
        if version < MIN_VERSION:
            continue
        assets = [a for a in release.get('assets', []) if a.get('name') == ASSET]
        if len(assets) != 1:
            raise ValueError('eligible upstream release lacks one exact linux x64 asset')
        asset = assets[0]
        digest = (asset.get('digest') or '').removeprefix('sha256:')
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('eligible upstream asset lacks a SHA-256 digest')
        tag = release['tag_name']
        expected_url = f'https://github.com/{UPSTREAM}/releases/download/{tag}/{ASSET}'
        if asset.get('browser_download_url') != expected_url:
            raise ValueError('unexpected upstream asset URL')
        identities.append({'tag': tag, 'version': tag.removeprefix('v'),
                           'asset_name': ASSET, 'asset_digest': digest,
                           'asset_url': expected_url, 'published_at': release.get('published_at')})
    return sorted(identities, key=lambda item: (version_tuple(item['version']), fingerprint(item)))


def pr_fingerprint(pr):
    markers = FINGERPRINT.findall(pr.get('body') or '')
    return markers[0] if len(markers) == 1 else None


def eligible_rest_pr(repo, pr):
    return (pr.get('state') == 'open' and not pr.get('draft')
            and (pr.get('base') or {}).get('ref') == 'main'
            and (pr.get('head') or {}).get('ref', '').startswith('maintenance/agy-')
            and ((pr.get('head') or {}).get('repo') or {}).get('full_name') == repo)


def admit(state, identities, prs, repo):
    """Upgrade legacy state without altering attempts, reservations, or blockers."""
    pipeline = state.setdefault('pipeline', {
        'schema_version': 1, 'admission_min_version': '1.5.21',
        'active_fingerprint': None, 'queue': [], 'completed': {}, 'publications': {}})
    if pipeline.get('schema_version') != 1 or pipeline.get('admission_min_version') != '1.5.21':
        raise ValueError('unsupported pipeline state or admission policy')
    for key, kind in (('queue', list), ('completed', dict), ('publications', dict)):
        if not isinstance(pipeline.get(key), kind):
            raise ValueError('invalid pipeline member ' + key)
    by_fingerprint = {fingerprint(item): item for item in identities}
    # Persisted identities survive upstream deletion; they retain the original hash.
    for fp, item in state['observed'].items():
        if version_tuple(item['version']) >= MIN_VERSION:
            by_fingerprint.setdefault(fp, item)
    for fp, item in by_fingerprint.items():
        state['observed'].setdefault(fp, item)
        if fp not in pipeline['completed'] and fp not in pipeline['queue']:
            pipeline['queue'].append(fp)
    mapped = {}
    for pr in prs:
        fp = pr_fingerprint(pr)
        if not fp or fp not in by_fingerprint or not eligible_rest_pr(repo, pr):
            continue
        if fp in mapped:
            raise RuntimeError('multiple open maintenance PRs claim one fingerprint')
        mapped[fp] = pr
        task = state['tasks'].setdefault(fp, {'release': by_fingerprint[fp], 'status': 'in_progress'})
        task.setdefault('release', by_fingerprint[fp])
        previous = task.get('pr_number')
        if previous and previous != pr['number']:
            raise RuntimeError('durable task and open PR disagree')
        task['pr_number'] = pr['number']
    pipeline['queue'].sort(key=lambda fp: (version_tuple(by_fingerprint[fp]['version']), fp))
    active = pipeline.get('active_fingerprint')
    if active and active not in pipeline['queue']:
        raise RuntimeError('active fingerprint is absent from durable queue')
    if not active and pipeline['queue']:
        pipeline['active_fingerprint'] = pipeline['queue'][0]
    return mapped


def read_pr(repo, number):
    fields = automerge.PR_FIELDS + ',body'
    return json.loads(gh(['pr', 'view', str(number), '--repo', repo, '--json', fields]).stdout)


def eligible_pr(repo, pr, fp):
    owner, name = repo.split('/', 1)
    return (not pr.get('isDraft') and pr.get('baseRefName') == 'main'
            and pr.get('headRefName', '').startswith('maintenance/agy-')
            and (pr.get('headRepositoryOwner') or {}).get('login') == owner
            and (pr.get('headRepository') or {}).get('name') == name
            and pr_fingerprint(pr) == fp)


def git_json(ref, path):
    if not SHA.fullmatch(ref):
        raise ValueError('Git content reference is not an exact commit')
    text = git('show', ref + ':' + path).stdout
    if len(text) > 1024 * 1024:
        raise ValueError('maintenance metadata exceeds limit')
    return json.loads(text)


def allowed_path(path):
    return (path in EXACT_ALLOWED or path.startswith(ALLOWED)) and not path.endswith(('/AGENTS.md', '/CLAUDE.md'))


def changed_paths(*refs):
    return [path for path in git('diff', '--name-only', '--no-renames', '-z', *refs, '--').stdout.split('\0') if path]


def git_snapshot(number, expected_head):
    """Fetch full ancestry, then inspect data only. Never checkout/execute the PR."""
    git('fetch', '--no-tags', 'origin', '+refs/heads/main:refs/remotes/origin/main',
        f'+refs/pull/{int(number)}/head:refs/remotes/maintenance/{int(number)}')
    main = git('rev-parse', 'refs/remotes/origin/main').stdout.strip()
    head = git('rev-parse', f'refs/remotes/maintenance/{int(number)}').stdout.strip()
    if head != expected_head:
        return {'head_changed': True}
    changed = changed_paths(main + '...' + head)
    if not changed or any(not allowed_path(path) for path in changed):
        raise RuntimeError('trusted automated-maintenance path policy refused PR')
    protected = [p for p in changed_paths(main, head) if not allowed_path(p)]
    return {'head': head, 'main': main, 'behind': git('merge-base', '--is-ancestor', main, head, check=False).returncode != 0,
            'protected_base_differences': protected,
            'intent': git_json(head, 'release/intent.json'),
            'main_intent': git_json(main, 'release/intent.json'),
            'builds': git_json(head, 'compatibility/certified-builds.json')['builds'],
            'main_builds': git_json(main, 'compatibility/certified-builds.json')['builds']}


def build_identity(build):
    return (build.get('release_tag') or build.get('version'), build.get('archive_sha256'),
            build.get('os'), build.get('arch'), build.get('effective_binary_sha256'))


def metadata_errors(snapshot, fp, state):
    errors = []
    current = version_tuple(snapshot['main_intent']['helper_version'])
    expected = f'{current[0]}.{current[1]}.{current[2] + 1}'
    intent = snapshot['intent']
    if intent.get('publish') is not True or intent.get('helper_version') != expected:
        errors.append('release intent must publish next patch helper version ' + expected)
    if intent.get('notes') != 'docs/release-notes/v' + expected + '.md':
        errors.append('release notes path must match the next helper version')
    actual = {build_identity(b) for b in snapshot['builds']}
    required = {build_identity(b) for b in snapshot['main_builds']}
    required.update(build_identity(item['agy_build']) for item in state['published'].values() if item.get('agy_build'))
    if not required.issubset(actual):
        errors.append('candidate drops an already certified/published exact AGY build')
    if not any((b.get('release_tag') or b.get('version')) + ':' + (b.get('archive_sha256') or '') == fp for b in snapshot['builds']):
        errors.append('candidate does not certify the active fingerprint')
    versions = {b.get('version') for b in snapshot['builds']}
    if set(intent.get('supported_agy_builds', [])) != versions:
        errors.append('release intent target list differs from certified exact builds')
    return errors


def persist(repo, state, blob, message, dry_run):
    if not dry_run:
        state_store.save_remote(repo, state, blob, message)


def prepare_conflict_merge(head, base):
    """Keep both parents and retain candidate versions of allowed conflict files."""
    if any(not allowed_path(path) for path in changed_paths(base + '...' + head)):
        raise RuntimeError('candidate includes a protected path')
    preview = git('merge-tree', '--write-tree', '--name-only', '--no-messages', '-z', head, base, check=False)
    tree, *conflicts = preview.stdout.rstrip('\0').split('\0')
    if preview.returncode != 1 or not SHA.fullmatch(tree) or not conflicts:
        raise RuntimeError('expected a reproducible Git merge conflict')
    if any(not allowed_path(path) for path in conflicts):
        raise RuntimeError('base refresh conflicts on a protected path')
    with tempfile.TemporaryDirectory() as directory:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / 'index'))
        git('read-tree', tree, env=env)
        for path in conflicts:
            entry = git('ls-tree', '-z', head, '--', ':(literal)' + path).stdout.rstrip('\0')
            if not entry:
                git('update-index', '--force-remove', '--', path, env=env)
                continue
            metadata, name = entry.split('\t', 1)
            mode, kind, oid = metadata.split()
            if kind != 'blob' or mode not in {'100644', '100755'} or name != path:
                raise RuntimeError('unsupported conflict artifact: ' + path)
            git('update-index', '--add', '--cacheinfo', f'{mode},{oid},{path}', env=env)
        resolved = git('write-tree', env=env).stdout.strip()
    if any(not allowed_path(path) for path in changed_paths(base, resolved)):
        raise RuntimeError('prepared base refresh would modify a protected path')
    merge = git('-c', 'user.name=agy-import maintenance controller',
                '-c', 'user.email=actions@users.noreply.github.com',
                'commit-tree', resolved, '-p', head, '-p', base,
                '-m', 'Refresh maintenance base for bounded conflict repair').stdout.strip()
    return merge, conflicts


def publish_conflict_merge(repo, fp, pr, snapshot, state, blob, dry_run):
    head, base = snapshot['head'], snapshot['main']
    if dry_run:
        return {'status': 'would_refresh_conflict_ancestry', 'fingerprint': fp}
    task = state['tasks'][fp]
    try:
        merge, paths = prepare_conflict_merge(head, base)
    except RuntimeError as error:
        return block(repo, fp, state, blob, str(error), False)
    ref = 'refs/heads/' + pr['headRefName']
    git('check-ref-format', ref)
    task['base_refreshes'][head + ':' + base].update({'status': 'conflict_merge_reserved', 'checks': 0})
    task['conflict_refresh'] = {'head': merge, 'previous_head': head, 'base': base, 'paths': paths}
    persist(repo, state, blob, 'Reserve allowed-path maintenance conflict refresh', False)
    cp = git('-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
             'push', '--no-verify', f'--force-with-lease={ref}:{head}', 'origin', f'{merge}:{ref}',
             check=False, env=dict(os.environ, GIT_TERMINAL_PROMPT='0'))
    return {'status': 'conflict_refresh_requested' if cp.returncode == 0 else 'conflict_refresh_uncertain',
            'fingerprint': fp, 'head': merge, 'previous_head': head, 'paths': paths}


def refresh_branch(repo, fp, pr, snapshot, state, blob, dry_run):
    """One CAS-reserved server-side base update per head/base pair."""
    task = state['tasks'][fp]
    key = snapshot['head'] + ':' + snapshot['main']
    receipts = task.setdefault('base_refreshes', {})
    receipt = receipts.get(key)
    if receipt:
        if receipt['status'] == 'conflict':
            return 'conflict'
        if receipt['status'] == 'rejected':
            return 'blocked'
        if receipt.get('checks', 0) >= 3:
            return 'uncertain'
        receipt['checks'] = receipt.get('checks', 0) + 1
        persist(repo, state, blob, 'Reconcile requested maintenance branch refresh', dry_run)
        return 'waiting'
    if dry_run:
        return 'would_refresh'
    receipts[key] = {'status': 'reserved', 'checks': 0, 'head': snapshot['head'], 'base': snapshot['main']}
    persist(repo, state, blob, 'Reserve maintenance base refresh', False)
    cp = gh(['api', f'repos/{repo}/pulls/{pr["number"]}/update-branch', '-X', 'PUT',
             '-f', 'expected_head_sha=' + snapshot['head']], check=False)
    fresh, fresh_blob = state_store.remote_state(repo)
    entry = fresh['tasks'][fp]['base_refreshes'][key]
    detail = (cp.stderr or '') + (cp.stdout or '')
    if cp.returncode == 0:
        entry['status'] = 'requested'
    elif re.search(r'merge conflict|not mergeable|merge_conflict', detail, re.I):
        entry['status'] = 'conflict'
    elif state_store.definite_dispatch_rejection(cp):
        entry['status'] = 'rejected'
    else:
        entry['status'] = 'uncertain'
    entry['detail'] = detail[-1000:]
    persist(repo, fresh, fresh_blob, 'Record maintenance base refresh response', False)
    return entry['status']


def reviews_for(repo, number):
    return api_pages(f'repos/{repo}/pulls/{number}/reviews?per_page=100')


def review_predates_evidence(pr, review):
    """One fresh review may be needed after an automatic pre-CI review."""
    if not review or review.get('state') != 'COMMENTED' or not review.get('submitted_at'):
        return False
    try:
        submitted = datetime.datetime.fromisoformat(review['submitted_at'].replace('Z', '+00:00'))
        checks = automerge.current_checks(pr)
        completed = [datetime.datetime.fromisoformat(checks[name]['completedAt'].replace('Z', '+00:00'))
                     for name in automerge.REQUIRED_CHECKS]
        return submitted < max(completed)
    except (KeyError, TypeError, ValueError):
        return False


def check_state(pr):
    checks = automerge.check_successes(pr)
    missing = sorted(automerge.REQUIRED_CHECKS - checks.keys())
    pending = [name for name, value in checks.items() if value in automerge.PENDING_CHECKS]
    failed = [name for name, value in checks.items() if value in {'FAILURE', 'ERROR', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED'}]
    return checks, missing, pending, failed


def failed_run_trigger(pr, failed):
    """Use immutable run identity, not this heartbeat's identity, for deduplication."""
    for item in automerge.current_checks(pr).values():
        name = item.get('name') or item.get('context')
        if name not in failed:
            continue
        url = item.get('detailsUrl') or item.get('targetUrl') or ''
        match = re.search(r'/actions/runs/(\d+)', url)
        if match:
            return int(match.group(1))
    return None


def deliver_evidence_review(repo, number, fp, evidence):
    cp = gh(['api', f'repos/{repo}/issues/{number}/comments', '-X', 'POST',
             '-f', 'body=' + review_comment(repo, fp, evidence)], check=False)
    status = 'comment_uncertain'
    if cp.returncode == 0:
        cp = gh(['api', f'repos/{repo}/pulls/{number}/copilot-code-review', '-X', 'POST'], check=False)
        status = 'requested' if cp.returncode == 0 else 'review_request_uncertain'
    return status


def request_review(repo, fp, pr, snapshot, state, blob, dry_run, supersedes=None):
    head = pr['headRefOid']
    receipts = state['tasks'][fp].setdefault('review_requests', {})
    if head in receipts:
        started = receipts[head].get('requested_at')
        if started:
            age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(started)
            if age.total_seconds() >= 3600:
                return block(repo, fp, state, blob, 'No current-head Copilot review appeared within one hour of its reserved request; inspect review integration before retrying.', dry_run)
        return {'status': 'awaiting_review', 'head': head}
    evidence = candidate_review_evidence(repo, fp, pr, snapshot)
    if dry_run:
        return {'status': 'would_request_review', 'evidence': evidence}
    receipts[head] = {'status': 'reserved', 'requested_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      'evidence': evidence, 'supersedes': supersedes}
    persist(repo, state, blob, 'Reserve one Copilot review request for maintenance head', False)
    status = deliver_evidence_review(repo, pr['number'], fp, evidence)
    fresh, fresh_blob = state_store.remote_state(repo)
    receipt = fresh['tasks'][fp]['review_requests'][head]
    receipt['status'] = status
    persist(repo, fresh, fresh_blob, 'Record Copilot review request outcome', False)
    return {'status': 'awaiting_review', 'head': head, 'request': receipt['status']}


def recover_no_change_review(repo, fp, pr, state, blob, dry_run):
    """A completed same-head repair may need an independent evidence review."""
    task, blocked = state['tasks'][fp], state['blocked'][fp]
    head = pr['headRefOid']
    review_ids = set()
    for trigger in task.get('repair_triggers', {}).values():
        if (trigger.get('head_sha') != head or trigger.get('outcome') != 'repair_success_no_new_head'
                or trigger.get('terminal_run_id') != blocked['run_id']
                or trigger.get('reservation_id') != task['reservation_id']):
            continue
        reason, trigger_id = state_store.normalized_repair_trigger(trigger.get('reason', ''), trigger.get('trigger_id'))
        if reason == 'review' and re.fullmatch(r'[1-9][0-9]*', trigger_id):
            review_ids.add(int(trigger_id))
    if not review_ids:
        return None
    checks = automerge.check_successes(pr)
    if any(checks.get(name) != 'SUCCESS' for name in automerge.REQUIRED_CHECKS):
        return None
    if any(status in automerge.PENDING_CHECKS for status in checks.values()):
        return None
    snapshot = git_snapshot(pr['number'], head)
    # Bind the candidate to its tested head/base. The normal queue refreshes
    # against current main and reapplies all release policy before any merge.
    if snapshot.get('head_changed'):
        return None
    reviews = reviews_for(repo, pr['number'])
    approved, requested, latest, actionable = automerge.review_decision(repo, pr['number'], head, reviews)
    if not latest:
        return None
    receipts = task.setdefault('evidence_reviews', {})
    receipt = receipts.get(head)
    floor = max(max(review_ids), (receipt or {}).get('review_id', 0))
    requested_at = (receipt or {}).get('requested_at', '')

    def newer(review):
        return review['id'] > floor and review.get('submitted_at', '') >= requested_at

    # review_decision folds dismissals and later actionable reviews. A later
    # informational COMMENTED review leaves a genuine effective approval intact.
    fresh_approval = approved and not requested and any(
        r.get('commit_id') == head and (r.get('user') or {}).get('login') == automerge.COPILOT
        and r.get('state') == 'APPROVED' and newer(r) for r in reviews)
    fresh_finding = False
    if newer(latest) and actionable:
        fresh_finding, _ = repair.actionable_review(repo, pr['number'], head, latest['id'], allow_carried=False)
    if fresh_approval or fresh_finding:
        evidence = candidate_review_evidence(repo, fp, pr, snapshot)
        if requested_at and evidence != receipt['evidence']:
            return {'status': 'blocked', 'reason': 'candidate evidence changed after review request'}
        record = receipts.setdefault(head, {'status': 'independent_review', 'evidence': evidence})
        record['reconciled_review_id'] = latest['id']
        record.setdefault('prior_blocks', []).append(state['blocked'].pop(fp))
        persist(repo, state, blob, 'Reconcile newer independent review after no-change repair', dry_run)
        return {'status': 'evidence_review_reconciled', 'head': head}
    if requested_at:
        if (datetime.datetime.now(datetime.timezone.utc) -
                datetime.datetime.fromisoformat(requested_at)) >= datetime.timedelta(hours=1):
            return {'status': 'blocked', 'reason': 'No qualifying evidence review',
                    'head': head, 'request': receipt['status'], 'review_id': latest['id']}
        return {'status': 'awaiting_evidence_review', 'head': head, 'request': receipt['status'],
                'blocking_review_id': latest['id'], 'blocked_reason': blocked['reason']}
    if latest['id'] < max(review_ids) or latest['state'] != 'COMMENTED':
        return None
    evidence = candidate_review_evidence(repo, fp, pr, snapshot)
    if dry_run:
        return {'status': 'would_request_evidence_review', 'evidence': evidence}
    # Reserve both outward effects first. A lost response cannot spend another review.
    receipts.setdefault(head, {}).update({
        'status': 'reserved', 'review_id': latest['id'], 'evidence': evidence,
        'requested_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    })
    persist(repo, state, blob, 'Reserve one independently verified evidence review', False)
    status = deliver_evidence_review(repo, pr['number'], fp, evidence)
    fresh, fresh_blob = state_store.remote_state(repo)
    fresh['tasks'][fp]['evidence_reviews'][head]['status'] = status
    persist(repo, fresh, fresh_blob, 'Record evidence review delivery', False)
    return {'status': 'awaiting_evidence_review', 'head': head, 'request': status}


def guarded_merge(repo, number, snapshot, dry_run):
    if dry_run:
        return 0
    # Obtain the policy from the trusted base, never from the candidate branch.
    policy = git('show', snapshot['main'] + ':.github/maintenance/validate_pr_policy.py').stdout
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'validate_pr_policy.py'
        path.write_text(policy)
        return automerge.merge_candidate(repo, str(number), str(path), snapshot['main'],
                                         expected_head=snapshot['head'], allow_deferred=False,
                                         generated_tree=snapshot.get('generated_tree'))


def complete(repo, fp, result, dry_run):
    state, blob = state_store.remote_state(repo)
    pipeline = state['pipeline']
    if pipeline.get('active_fingerprint') != fp:
        raise RuntimeError('active task changed while verifying publication')
    pipeline['completed'][fp] = result
    pipeline['queue'] = [item for item in pipeline['queue'] if item != fp]
    pipeline['active_fingerprint'] = None
    persist(repo, state, blob, 'Complete verified maintenance publication', dry_run)
    return {'status': 'published', 'fingerprint': fp, 'publication': result}


def block(repo, fp, state, blob, reason, dry_run):
    """Persist actionable infrastructure failure, preserving all paid counters."""
    state['blocked'][fp] = {'reason': reason, 'stage': 'infrastructure',
                            'attempts': state['attempted'].get(fp, {}).get('count', 0),
                            'release': state['observed'].get(fp)}
    persist(repo, state, blob, 'Block maintenance infrastructure failure', dry_run)
    if not dry_run:
        report_block(repo, fp, state['blocked'][fp])
    return {'status': 'blocked', 'fingerprint': fp, 'reason': reason}


def report_block(repo, fp, record):
    marker = 'agy-maintenance-fingerprint:' + fp
    found = json.loads(gh(['issue', 'list', '--repo', repo, '--state', 'open',
                          '--search', marker, '--json', 'number,body']).stdout)
    if any(marker in (issue.get('body') or '') for issue in found):
        return
    body = (marker + '\n\nTrusted maintenance controller stopped before another allocation.\n\n'
            + record.get('reason', 'Unknown integration failure') + '\n\n'
            + 'Consumed AI attempts: ' + str(record.get('attempts', 0))
            + '. Preserve attempt counters, reservations, and any frozen release artifact.\n')
    gh(['issue', 'create', '--repo', repo, '--title', 'AGY maintenance blocked for ' + fp.split(':')[0], '--body', body])


def advance_merged(repo, fp, pr, task, dry_run):
    """A deleted source branch cannot prevent recovery of a durable merged PR."""
    if pr.get('baseRefName') != 'main' or pr_fingerprint(pr) != fp:
        raise RuntimeError('merged maintenance PR identity changed')
    accepted = task.get('merge_intent', {}).get('head')
    if accepted and pr.get('headRefOid') != accepted:
        raise RuntimeError('merged PR head differs from the controller-accepted head')
    commit = (pr.get('mergeCommit') or {}).get('oid')
    if not commit or not SHA.fullmatch(commit):
        raise RuntimeError('merged PR has no exact merge commit')
    intent_record = task.get('merge_intent', {})
    if intent_record.get('generated_tree'):
        merged = publication.api(repo, 'git/commits/' + commit)
        if ([p['sha'] for p in merged['parents']] != [intent_record['base']]
                or merged['tree']['sha'] != intent_record['generated_tree']):
            raise RuntimeError('mechanical squash commit differs from verified base/tree; publication refused')
    data = json.loads(gh(['api', f'repos/{repo}/contents/release/intent.json?ref={commit}']).stdout)
    import base64
    intent = json.loads(base64.b64decode(data['content']))
    if intent.get('publish') is not True:
        raise RuntimeError('merged maintenance intent disables publication')
    if os.environ.get('AUTO_RELEASE_ENABLED') != 'true' and not dry_run:
        return {'status': 'publication_disabled', 'fingerprint': fp, 'commit': commit}
    result = publication.advance(repo, fp, commit, intent['helper_version'], dry_run=dry_run)
    if result.get('status') == 'published':
        return complete(repo, fp, result, dry_run)
    if result.get('status') == 'blocked':
        if not dry_run:
            report_block(repo, fp, {'reason': 'Publication blocked: ' + result.get('reason', 'inspect the durable publication reservation'),
                                    'attempts': task.get('attempt', 0)})
        return {'status': 'publication_blocked', 'fingerprint': fp, 'publication': result}
    return {'status': 'publication_pending', 'fingerprint': fp, 'publication': result}


def tick(repo, dry_run=False):
    if not dry_run:
        state_store.ensure_state_branch(repo)
    state, blob = state_store.remote_state(repo)
    state = copy.deepcopy(state)
    # Accepted/invisible work wins over discovery, PR bookkeeping, and budgets.
    for fp, task in state['tasks'].items():
        if state_store.has_uncertain_reservation(task) or state_store.has_active_reservation(task):
            resolution, changed = state_store.reconcile_reservation(repo, state, fp, dry_run=dry_run)
            if changed:
                persist(repo, state, blob, 'Heartbeat reconciled existing maintenance reservation', dry_run)
            return {'status': 'reservation_' + resolution, 'fingerprint': fp}

    identities = release_identities(api_pages(f'repos/{UPSTREAM}/releases?per_page=100'))
    prs = api_pages(f'repos/{repo}/pulls?state=open&per_page=100')
    before = copy.deepcopy(state)
    mapped = admit(state, identities, prs, repo)
    if state != before:
        persist(repo, state, blob, 'Admit and select serialized maintenance work', dry_run)
        if not dry_run:
            state, blob = state_store.remote_state(repo)
    result = reconcile_queue(repo, state, blob, mapped, dry_run)
    if dry_run:
        pipeline = state['pipeline']
        result['active_fingerprint'] = pipeline.get('active_fingerprint')
        result['proposed_queue'] = [
            {'fingerprint': fp, 'pr_number': state['tasks'].get(fp, {}).get('pr_number'),
             'attempts_consumed': state['attempted'].get(fp, {}).get('count', 0)}
            for fp in pipeline['queue']
        ]
    return result


def propose_generated(repo, fp, base, result, dry_run, previous_head=None):
    try:
        if not previous_head and not dry_run:
            state, blob = state_store.remote_state(repo)
            task = state['tasks'][fp]
            proposal = {'base': base, 'run_id': result['run_id']}
            if task.get('opening_proposal') != proposal:
                if task.get('opening_proposal') or test_first.passing_result(task, base) != result:
                    raise ValueError('generated PR opening differs from its verified preflight')
                task['opening_proposal'] = proposal
                persist(repo, state, blob, 'Reserve generated PR opening at the tested base', False)
        outcome = test_first.create_pr(repo, fp, base, result, dry_run, previous_head=previous_head,
                                       reserved_opening=previous_head is None)
    except ValueError as error:
        outcome = {'status': 'blocked', 'reason': str(error)}
    if outcome['status'] == 'blocked':
        # Receipt verification may already have advanced the durable state blob.
        state, blob = state_store.remote_state(repo)
        return block(repo, fp, state, blob, outcome['reason'], dry_run)
    return outcome


def reconcile_queue(repo, state, blob, mapped, dry_run):
    pipeline = state['pipeline']
    fp = pipeline.get('active_fingerprint')
    if not fp:
        return {'status': 'idle'}
    task = state['tasks'].get(fp, {})
    if fp in state['blocked']:
        blocked = state['blocked'][fp]
        if (blocked.get('reason') == 'repair_success_no_new_head' and blocked.get('run_id')
                and task.get('terminal_kind') == 'repair' and task.get('status') == 'repair_no_output'
                and task.get('terminal_run_id') == blocked['run_id'] and task.get('reservation_id')
                and task.get('pr_number')):
            pr = read_pr(repo, task['pr_number'])
            if pr.get('state') == 'OPEN' and eligible_pr(repo, pr, fp):
                recovery = recover_no_change_review(repo, fp, pr, state, blob, dry_run)
                if recovery:
                    return recovery
        if state['blocked'][fp].get('stage') == 'infrastructure' and not dry_run:
            report_block(repo, fp, state['blocked'][fp])
        return {'status': 'blocked', 'fingerprint': fp, 'reason': state['blocked'][fp].get('reason')}
    number = task.get('pr_number')
    pr = read_pr(repo, number) if number else None
    if pr and pr.get('state') == 'MERGED':
        return advance_merged(repo, fp, pr, task, dry_run)
    if pr and pr.get('state') != 'OPEN':
        return block(repo, fp, state, blob, 'Maintenance PR closed without merge.', dry_run)
    if pr and not eligible_pr(repo, pr, fp):
        return block(repo, fp, state, blob, 'Maintenance PR identity changed.', dry_run)

    # Before the first active PR lands, bring all adopted PRs across protected
    # infrastructure changes using GitHub's trusted branch update. Otherwise a
    # later conflict could force the agent to include forbidden inherited paths.
    for queued_fp in pipeline['queue']:
        if queued_fp in state['blocked']:
            continue
        number = state['tasks'].get(queued_fp, {}).get('pr_number')
        if not number or queued_fp not in mapped:
            continue
        candidate = read_pr(repo, number)
        if candidate.get('state') != 'OPEN' or not eligible_pr(repo, candidate, queued_fp):
            continue
        snapshot = git_snapshot(number, candidate['headRefOid'])
        if snapshot.get('head_changed'):
            return {'status': 'head_changed', 'pr': number}
        if (queued_fp == fp and snapshot['behind'] and candidate['headRefName'] == test_first.branch_name(fp)
                and task.get('probes')):
            # Rebuild an owned mechanical tree on new main before generic updates.
            old_base = git('merge-base', snapshot['main'], snapshot['head']).stdout.strip()
            if test_first.matching_tree(fp, task, candidate, dict(snapshot, main=old_base)):
                base = snapshot['main']
                result = test_first.ensure_probe(repo, state, blob, fp, base, dry_run)
                if result['status'] == 'blocked':
                    return block(repo, fp, state, blob, result['reason'], dry_run)
                if result['status'] == 'passed':
                    return propose_generated(repo, fp, base, result, dry_run, previous_head=snapshot['head'])
                if result['status'] != 'incompatible':
                    return result
                # Follow the normal trusted base update. Only the new head's
                # metadata and shipping checks can trigger a same-PR repair.
                if not dry_run:
                    state, blob = state_store.remote_state(repo)
                    task = state['tasks'][fp]
        if snapshot['behind'] and snapshot['protected_base_differences']:
            outcome = refresh_branch(repo, queued_fp, candidate, snapshot, state, blob, dry_run)
            if outcome in {'conflict', 'blocked', 'rejected', 'uncertain'}:
                if not dry_run:
                    state, blob = state_store.remote_state(repo)
                return block(repo, queued_fp, state, blob,
                             'Trusted base refresh cannot complete (' + outcome + '). Resolve inherited protected-path integration before another AI attempt.', dry_run)
            return {'status': 'infrastructure_refresh_' + outcome, 'fingerprint': queued_fp, 'pr': number}

    number = task.get('pr_number')
    if not number:
        if fp in state['published'] or state_store.is_certified_release(state['observed'][fp]):
            return block(repo, fp, state, blob,
                         'Existing certified/published target has no recorded PR. Recover its exact merge and release provenance before advancing.',
                         dry_run)
        proposal = task.get('opening_proposal')
        if proposal:
            receipt = test_first.passing_result(task, proposal['base'])
            if not receipt or receipt['run_id'] != proposal['run_id'] or receipt['fingerprint'] != fp:
                return block(repo, fp, state, blob, 'Reserved PR opening has no matching native receipt.', dry_run)
            return propose_generated(repo, fp, proposal['base'], receipt, dry_run)
        base = test_first.main_sha(repo)
        outcome = test_first.ensure_probe(repo, state, blob, fp, base, dry_run)
        if outcome['status'] == 'blocked':
            return block(repo, fp, state, blob, outcome['reason'], dry_run)
        if outcome['status'] == 'passed':
            return propose_generated(repo, fp, base, outcome, dry_run)
        if outcome['status'] != 'incompatible':
            return outcome
        # The durable receipt binds two matching semantic failures to this base
        # and exact fingerprint. Dispatch through the original paid allocator.
        if dry_run:
            return {'status': 'would_dispatch_initial', 'fingerprint': fp, 'failure': outcome['failure']}
        if test_first.main_sha(repo) != base:
            return {'status': 'base_changed'}
        context = (f'Existing adapter at {base} failed twice: {outcome["failure"]}. '
                   f'Native evidence: https://github.com/{repo}/actions/runs/{outcome["run_id"]}')
        result = state_store.dispatch_initial(repo, state['observed'][fp], diagnostic_context=context)
        return {'status': 'initial_reconciled', 'fingerprint': fp, 'result': result,
                'preflight_run': outcome['run_id'], 'failure': outcome['failure']}
    snapshot = git_snapshot(number, pr['headRefOid'])
    if snapshot.get('head_changed'):
        return {'status': 'head_changed', 'pr': number}
    if snapshot['behind']:
        outcome = refresh_branch(repo, fp, pr, snapshot, state, blob, dry_run)
        if outcome == 'conflict':
            if not dry_run:
                state, blob = state_store.remote_state(repo)
            return publish_conflict_merge(repo, fp, pr, snapshot, state, blob, dry_run)
        if outcome in {'blocked', 'rejected', 'uncertain'}:
            if not dry_run:
                state, blob = state_store.remote_state(repo)
            return block(repo, fp, state, blob, 'Maintenance base refresh is ' + outcome + '; inspect its persisted receipt.', dry_run)
        return {'status': 'base_refresh_' + outcome, 'fingerprint': fp}
    generated = test_first.matching_tree(fp, task, pr, snapshot)
    errors = metadata_errors(snapshot, fp, state)
    refresh = task.get('conflict_refresh') or {}
    if refresh.get('head') == snapshot['head']:
        errors.insert(0, 'Reconcile previously conflicting paths with main at ' + refresh['base'] +
                      ': ' + ', '.join(refresh['paths']) + '. Preserve both released functionality and the incoming candidate.')
    if errors:
        if generated:
            return block(repo, fp, state, blob, 'Generator metadata violates current release policy: ' + '; '.join(errors), dry_run)
        context = json.dumps({'current_main': snapshot['main'], 'required_repairs': errors,
                              'already_certified_builds': snapshot['main_builds']}, sort_keys=True)
        trigger = 'base-' + snapshot['main']
        result = repair.dispatch_repair(repo, number, 'integration', trigger, pr['headRefOid'],
                                        dry_run=dry_run, diagnostic_context=context)
        return {'status': 'integration_repair', 'fingerprint': fp, 'result': result, 'reasons': errors}
    checks, missing, pending, failed = check_state(pr)
    if pending:
        return {'status': 'awaiting_checks', 'pending': pending, 'fingerprint': fp}
    if failed:
        if generated:
            return block(repo, fp, state, blob,
                         'Generated patch failed shipping CI; inspect failed checks before allocating AI: ' + ', '.join(failed), dry_run)
        run_id = failed_run_trigger(pr, failed)
        if not run_id:
            return {'status': 'blocked', 'reason': 'failed check lacks trusted Actions run identity', 'checks': failed}
        run = json.loads(gh(['api', f'repos/{repo}/actions/runs/{run_id}']).stdout)
        associated = any(p.get('number') == number and (p.get('head') or {}).get('sha') == pr['headRefOid'] for p in run.get('pull_requests', []))
        if not associated and run.get('head_sha') != pr['headRefOid']:
            return {'status': 'awaiting_current_checks', 'fingerprint': fp}
        if run.get('path') not in {'.github/workflows/helper.yml', '.github/workflows/maintenance-gate.yml', '.github/workflows/client.yml'}:
            return {'status': 'ci_infrastructure_attention', 'run_id': run_id, 'reason': 'non-code workflow failure'}
        if run.get('conclusion') != 'failure':
            return {'status': 'ci_infrastructure_attention', 'run_id': run_id, 'conclusion': run.get('conclusion')}
        trigger = f'run-{run_id}-attempt-{run.get("run_attempt", 1)}'
        result = repair.dispatch_repair(repo, number, 'check-failure', trigger, pr['headRefOid'], dry_run=dry_run)
        return {'status': 'check_repair', 'fingerprint': fp, 'result': result}
    if missing:
        return {'status': 'awaiting_checks', 'missing': missing, 'fingerprint': fp}
    if generated:
        if any(checks.get(name) != 'SUCCESS' for name in automerge.REQUIRED_CHECKS):
            return {'status': 'awaiting_checks', 'fingerprint': fp}
        evidence = candidate_review_evidence(repo, fp, pr, snapshot)
        parents = publication.api(repo, 'git/commits/' + evidence['commit'])['parents']
        if [p['sha'] for p in parents] != [snapshot['main'], snapshot['head']]:
            return {'status': 'awaiting_current_checks', 'fingerprint': fp}
        snapshot['generated_tree'] = generated
        task['merge_intent'] = {'head':snapshot['head'], 'base':snapshot['main'],
                                'generated_tree':generated, 'candidate_evidence':evidence}
        persist(repo, state, blob, 'Record verified mechanical tree and exact native evidence', dry_run)
        result = guarded_merge(repo, number, snapshot, dry_run)
        return {'status':'would_merge_generated' if dry_run else 'generated_merge_reconciled',
                'fingerprint':fp, 'accepted_head':snapshot['head'], 'tree':generated, 'result':result}
    reviews = reviews_for(repo, number)
    current = [r for r in reviews if r.get('commit_id') == pr['headRefOid'] and r.get('user', {}).get('login') == automerge.COPILOT]
    if not current:
        return request_review(repo, fp, pr, snapshot, state, blob, dry_run)
    approved, requested, latest, actionable = automerge.review_decision(repo, number, pr['headRefOid'], reviews)
    if actionable:
        result = repair.dispatch_repair(repo, number, 'review', 'review-' + str(latest['id']),
                                        pr['headRefOid'], dry_run=dry_run)
        return {'status': 'review_repair', 'fingerprint': fp, 'result': result}
    if not approved or requested:
        prior_request = task.get('review_requests', {}).get(snapshot['head'], {})
        if not requested and latest and latest['state'] == 'COMMENTED' and (
                prior_request.get('supersedes') == latest['id']
                or (not prior_request and 'certified-helper-candidate' in (latest.get('body') or ''))):
            return request_review(repo, fp, pr, snapshot, state, blob, dry_run, supersedes=latest['id'])
        if not requested and review_predates_evidence(pr, latest):
            return request_review(repo, fp, pr, snapshot, state, blob, dry_run)
        return {'status': 'awaiting_approval', 'fingerprint': fp, 'head': pr['headRefOid']}
    state['tasks'][fp]['merge_intent'] = {'head': snapshot['head'], 'base': snapshot['main']}
    persist(repo, state, blob, 'Record exact reviewed maintenance merge intent', dry_run)
    result = guarded_merge(repo, number, snapshot, dry_run)
    return {'status': 'would_merge' if dry_run else 'merge_reconciled', 'fingerprint': fp,
            'accepted_head': pr['headRefOid'], 'result': result}


def run_tick(repo, dry_run):
    result = tick(repo, dry_run=dry_run)
    # These durable transitions have an immediately eligible successor but
    # create no PR/check event of their own. Re-read state under the same lock.
    if not dry_run and result['status'] in {'published', 'evidence_review_reconciled', 'preflight_inconclusive'}:
        result['next'] = tick(repo, dry_run=False)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', default=os.environ.get('GH_REPO') or os.environ.get('GITHUB_REPOSITORY') or 'drolevar/agy-import')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    dry_run = args.dry_run or os.environ.get('MAINTENANCE_ENABLED') != 'true'
    try:
        result = run_tick(args.repository, dry_run=dry_run)
        print(json.dumps({'dry_run': dry_run, **result}, sort_keys=True, indent=2))
        return 0
    except state_store.StateConflict as exc:
        print(json.dumps({'status': 'state_changed_retry_next_tick', 'reason': str(exc)}))
        return 0
    except (RuntimeError, ValueError, KeyError, OSError) as exc:
        print('maintenance heartbeat failed closed: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
