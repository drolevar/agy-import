# Automated AGY maintenance releases

This repository implements a cloud-only maintenance path for exact AGY CLI builds. It is intentionally inactive until the repository variables and secrets documented in `docs/github-setup.md` are created.

## Sequence

1. `drolevar/git-mirrors` runs only `.github/workflows/agy-import-schedule.yml` daily at 04:23 UTC or manually. It dispatches `check-agy-release.yml` in this repository and performs no AI work. The PuTTY workflow and `MIRROR_TOKEN` are independent.
2. `check-agy-release.yml` deterministically reads the latest stable upstream GitHub release, records release identity plus linux-x64 archive fingerprint in `.github/maintenance/state.json`, and distinguishes observed, attempted, certified, published, and blocked states. If a matching exact build is certified, an active `maintenance/agy-*` PR exists, or the durable attempt count is three, it exits without AI work.
3. For an actionable target it dispatches compiled `agy-maintenance.lock.yml` with release tag, digest, and attempt number. The source is `agy-maintenance.md`; both files must be committed together. The Copilot inference job uses `COPILOT_GITHUB_TOKEN` and does not declare `copilot-requests: write`.
4. The agent is read-only. It may mutate only through safe outputs. PR creation uses `GH_AW_GITHUB_TOKEN`, and the deterministic file allowlist is limited to the helper, adapter, fixtures, compatibility metadata, detector/certification scripts, release intent, and release notes. Workflows, client contract files, schemas, instructions, and acceptance policy are forbidden.
5. `maintenance-gate` is the stable required check. It independently verifies the path policy, helper tests, and independent client tests so client workflow path filters cannot create a hanging or vacuous gate. `helper` performs the exact linux/amd64 native certification.
6. Copilot review must be enabled in repository settings. A fresh review is required for each pushed head. Maintainers should enable native squash auto-merge only after the required check and effective Copilot approval are present. This repository does not use ruleset bypass or self-approval.
7. `release.yml` runs on pushes to main. It reads committed `release/intent.json`; documentation-only changes do not publish. Publication is skipped unless `AUTO_RELEASE_ENABLED=true`. The exact pushed SHA is checked out, tested, built, tagged as `helper/vX.Y.Z`, uploaded, and published in the same workflow. A matching published release is success; a matching draft is resumed; a conflicting tag target stops the run.

## Failure and recovery states

- Unsupported digest/version: helper returns `unsupported_target` before writing.
- Write interruption: the operation journal records the semantic digest and generated IDs. Clean non-published attempts can resume; partial ambiguous publication returns `uncertain` rather than claiming success.
- Same operation/request: returns `already_exists` after storage and transcript verification. Same operation with a different semantic digest returns `operation_conflict`.
- Authentication or controlled-provider failure: native certification fails closed and the update remains blocked.
- Three failed/paid attempts: the detector reports the target blocked and daily polling does not restart the paid loop.
- Conflicting published tag/SHA or asset upload failure: release workflow stops rather than moving tags or replacing published assets.

## Evidence boundaries

Unit tests prove strict protocol parsing, semantic digests, protobuf wire construction, database shape, and idempotency behavior. They are synthetic.

Real native evidence uses the exact upstream linux-x64 archive and executable digest with an isolated HOME and deterministic localhost provider in `scripts/native_certification.py`. The helper response still reports `native_resume: not_run` because the helper itself must not claim a downstream native operation.

Current limitation observed locally on 2026-11-29: the production writer created a conversation that AGY 1.5.20 reopened and continued in the same conversation, but the local Linux desktop inherited non-local authentication/routing behavior, so controlled-provider redirection could not be proven locally. The cloud certification harness treats this as failure unless exactly one controlled localhost request is observed. Therefore native certification is not claimed merely from local smoke output.
