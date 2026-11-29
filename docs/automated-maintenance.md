# Automated AGY maintenance releases

This repository implements a cloud-only maintenance path for exact AGY CLI builds. It remains inactive until the operator creates the documented secrets/variables and enables the switches. `MAINTENANCE_ENABLED` and `AUTO_RELEASE_ENABLED` must initially be false.

## Sequence

1. `drolevar/git-mirrors` runs only `.github/workflows/agy-import-schedule.yml` daily at 04:23 UTC or manually. It dispatches `check-agy-release.yml` in this repository. It performs no AI work; the PuTTY workflow and `MIRROR_TOKEN` are unchanged and independent.
2. `check-agy-release.yml` reads the latest stable upstream release and linux-x64 archive digest. Durable state is `.github/maintenance/state.json` on the separate `maintenance-state` branch, not in the agent-editable tree. Observed, attempted, certified, published, task, and blocked state are distinct. State is schema-validated and fails closed.
3. Before a live dispatch, the detector reserves the attempt atomically in durable state. A crash therefore cannot restart an exhausted paid loop. At most three implementation plus repair attempts are allowed for one exact release fingerprint. An active PR is deduplicated by the exact marker `agy-maintenance-fingerprint:<tag>:<digest>` in its body rather than by a generated branch name. Exhaustion creates or reuses one blocked issue.
4. A live run dispatches compiled `agy-maintenance.lock.yml` with exact tag, digest, attempt, and fingerprint. The Copilot inference job uses `COPILOT_GITHUB_TOKEN` and does not declare `copilot-requests: write`. The compiled workflow has `max-ai-credits: 250` per run and `max-daily-ai-credits: 500`; changes to those caps are trusted workflow changes, not routine agent output.
5. The agent is read-only except for safe outputs. PR writes use `GH_AW_GITHUB_TOKEN`. Routine output is limited to helper/adapter/protocol implementation, compatibility metadata, fixtures, Go module files, release intent, and release notes. Workflows, scripts/controllers/policy, client API/schema/examples, and instructions are forbidden.
6. `maintenance-review-request` requests Copilot review for same-repository maintenance PRs on open/reopen/synchronize. `maintenance-repair` reacts to current actionable review/check failures, reserves one of the same three attempts, and dispatches the same fingerprint with the existing PR number and expected head. Reservations are keyed by fingerprint/current PR head/trigger identity: duplicate check or review events for the same head are coalesced, superseded events are ignored, and a genuinely new failing head can reserve the next attempt. It does not create unlimited duplicate work. Reservations carry unique identities; `maintenance-reconcile` handles workflow completion, failure, cancellation, and no-output outcomes so failed work is terminal rather than permanently active. Initial implementation failures may consume later bounded attempts on subsequent detector runs; repair failure without a new head records an explicit blocked outcome. Known dispatch failure is reconciled before another attempt is allocated.
7. `maintenance-gate` is the stable required check. Ordinary/bootstrap PRs receive normal test validation without the automated-maintenance path restriction. For `maintenance/agy-*` PRs, the path policy is executed from trusted `origin/main` when available. The gate always reruns helper and independent client tests, so client workflow path filters cannot make the gate vacuous.
8. `helper` downloads every entry in `compatibility/candidates.json`, verifies archive and effective binary digests, runs the independent-client/built-helper integration test, and runs controlled-provider native certification. For maintenance PRs, the certification harness and compatibility-evidence validator are taken from trusted `origin/main` when available. The validator requires nonempty candidate coverage and binds every certified record to an exact candidate, the built helper capabilities, and passing evidence with matching helper/AGY/platform identity; a maintenance PR fingerprint is additionally required when present. Sanitized evidence is uploaded as an artifact.
9. `maintenance-automerge` reevaluates both workflow completion and review submission. It requires an open non-draft same-repository maintenance PR targeting main, trusted path policy, an exact current-head approval from `copilot-pull-request-reviewer[bot]`, no current-head changes-requested review, successful `maintenance-gate` and `test` checks, no pending checks, and then enables squash auto-merge with the exact head OID as a guard. Stale approvals do not count.
10. `release.yml` reads committed `release/intent.json`. `publish=false` skips certification/publication. The publication job itself is gated by repository, intent, and `AUTO_RELEASE_ENABLED == 'true'`; an unset/false variable means no tag, release, or asset mutation. Certification of the exact release commit is a required job prerequisite. Publication is bound to the exact intent commit, not moving main.
11. `scripts/publish_release.py` verifies peeled remote tag targets, treats an already published matching/ancestor target as a no-op, resumes matching drafts, verifies existing draft assets by digest, uploads only missing assets, refuses conflicts, publishes only after all expected assets exist, and never moves a published tag or overwrites published assets. Manual dispatch accepts an exact commit SHA for recovery.

## Native certification evidence

`scripts/native_certification.py` is controlled-provider evidence, not a vendor-cloud test. It:

- creates `settings.json` with `modelProvider: gemini` before import;
- starts the deterministic localhost provider and records project files before import;
- uses the same sanitized environment for helper and native subprocesses;
- routes non-local HTTP/HTTPS through a deny/recording proxy while excluding localhost;
- requires zero provider requests and zero project changes during import;
- parses structured provider `contents` and requires exact imported user/assistant text, roles, ordering, follow-up, and the prior controlled assistant reply after reopening;
- seeds an unrelated valid conversation plus settings/Jetbox sentinels before the tested import, requires the tested import to preserve them exactly, and verifies core unrelated database/transcript contents afterward. The phase-attributed native matrix established that AGY stores the complete native summary protobuf as the Jetbox value; the helper now writes that projection with exact trajectory/tracked-workspace identity. The fabricated unknown-field sentinel is reported separately, while required Jetbox evidence is the native conversation/workspace projection;
- requires deterministic reply persistence in the original conversation, reopening in a new process, fresh showagent discovery, and stable exact retry after continuation.

A local run on 2026-11-29 passed all these checks for AGY 1.5.20 linux-x64; see `docs/evidence/native-certification-local-2026-11-29.json`. It is real native execution against a synthetic localhost provider. It is not cloud CI evidence and not proof of Google-hosted provider behavior. The cloud `helper` workflow passed in run `46279407421` before promotion in `compatibility/certified-builds.json`.

## Candidate and certified state

`compatibility/candidates.json` describes exact observed candidate archive/binary digests. `compatibility/certified-builds.json` may contain an exact target only after evidence exists. AGY 1.5.20 linux-x64 was promoted after controlled-provider cloud evidence passed in run `46279407421`; future candidates may be promoted only by a maintenance PR whose exact cloud/native evidence passes the consistency validator. Helper `capabilities` similarly exposes candidates separately from certified targets; cross-compilation or a digest match alone is not certification.

## Failure and recovery states

- Unsupported digest/store generation: helper returns `unsupported_target` before mutation.
- Busy store: helper returns `target_busy` when its best-effort native-process check detects a writer. The importer flock coordinates only importers, and `/proc` snapshots cannot close the race with an AGY process that starts later; reliable use requires the documented quiescent operating condition rather than a claim of proven native exclusivity.
- Corrupt journal: helper preserves evidence and fails explicitly with uncertain outcome; only a true absent journal permits allocation.
- Interrupted publication: journal phases and artifact reconciliation distinguish clean unpublished attempts from partial publication; uncertain partial state fails closed.
- Exact retry after native continuation: returns `already_exists`, preserves the original identity, and does not duplicate or delete later native turns.
- Import itself never invokes a model and must not modify project files.
- Authentication, controlled-provider, budget, or review failure blocks the update with evidence; no success/release claim is made.
