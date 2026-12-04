"""Read-only follow-up for a completed native CI run whose Copilot review may arrive later."""
import os
import time

import maintenance_pipeline as pipeline


def wait_for_approval(repo, expected_head=None, polls=30):
    """Watch one active PR/head. A changed identity ends this observer."""
    state, _ = pipeline.state_store.remote_state(repo)
    fp = state.get('pipeline', {}).get('active_fingerprint')
    number = state.get('tasks', {}).get(fp, {}).get('pr_number')
    if not number:
        return False
    for index in range(polls):
        pr = pipeline.read_pr(repo, number)
        head = pr['headRefOid']
        if pr['state'] != 'OPEN' or not pipeline.eligible_pr(repo, pr, fp):
            return False
        if expected_head is None:
            # Native CI on main can catch up a review that predates deployment.
            expected_head = head
        if head != expected_head:
            return False
        reviews = pipeline.reviews_for(repo, number)
        approved, changes_requested, _, _ = pipeline.automerge.review_decision(repo, number, head, reviews)
        if approved and not changes_requested:
            print(f'Observed independent approval for PR #{number} at {head}.')
            return True
        if index + 1 < polls:
            time.sleep(30)
    print(f'Approval wait expired for PR #{number} at {expected_head}.')
    return False


if __name__ == '__main__':
    ready = wait_for_approval(os.environ['GITHUB_REPOSITORY'], os.environ.get('EXPECTED_PR_HEAD') or None)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        print(f'approved={str(ready).lower()}', file=output)
