# One-time GitHub setup

Bootstrap PRs must be merged first. Do not reuse `MIRROR_TOKEN` and do not modify the PuTTY mirror workflow.

## Secrets

In `drolevar/agy-import`:

- `COPILOT_GITHUB_TOKEN`: fine-grained user PAT with Account permissions > Copilot Requests: Read. Used only for PAT-based Copilot inference.
- `GH_AW_GITHUB_TOKEN`: separate fine-grained PAT owned by `drolevar`, scoped only to `drolevar/agy-import`, with Contents, Pull requests, Issues, and Actions read/write.

In `drolevar/git-mirrors`:

- `GH_AW_GITHUB_TOKEN`: the same separate PAT or an equivalent token scoped only to `drolevar/agy-import`. It is used solely to dispatch `check-agy-release.yml`.

## Variables

In `drolevar/agy-import` initially:

- `MAINTENANCE_ENABLED=false`
- `AUTO_RELEASE_ENABLED=false`

Set them to `true` only after the bootstrap is merged, required cloud checks pass, and the rehearsal evidence has been reviewed.

## Actions, Copilot, and protection prerequisites

1. Allow GitHub Actions in both repositories and permit the pinned actions used by workflows. No self-hosted runner is required.
2. Enable Copilot code review for `agy-import`, including approval-capable reviews if automatic merge is desired. The exact reviewer identity used by the merge guard is `copilot-pull-request-reviewer[bot]`. Keep approval scope consistent with the maintenance allowlist. Disable blanket automatic review requests in effective main rules and personal automatic review on the PR creator account. The controller requests fresh Copilot review after CI for changes outside the exact generated patch.
3. Protect `main` with squash merges and require at least the stable checks `maintenance-gate` and `test` (the helper workflow job). The existing client workflow may remain path-filtered because `maintenance-gate` independently runs client tests.
4. Protect `.github/**`, `scripts/**`, `schema/**`, `examples/**`, `client/**`, instructions, and acceptance policy through CODEOWNERS/rulesets. Routine automation is forbidden from changing those paths.
5. Keep Actions permissions otherwise restrictive. The agent shell does not receive write credentials; writes are confined to safe-output/trusted orchestration jobs.
6. Confirm Copilot billing externally. In addition, the compiled maintenance workflow enforces `max-ai-credits: 250` per run and `max-daily-ai-credits: 500`; changing those values is a trusted workflow change.

## Activation sequence

1. Merge the git-mirrors scheduler PR and the agy-import bootstrap PR after review.
2. Create the secrets and variables above with both switches false.
3. Run `check-agy-release.yml` manually with `dry_run=true`. It must perform zero writes: no state branch creation, dispatch, PR, issue, tag, release, or asset mutation.
4. Confirm `maintenance-state` does not need to be created manually; the first live detector run creates and updates it using `GH_AW_GITHUB_TOKEN` only after maintenance is enabled.
5. Enable branch protection and Copilot review.
6. Set `MAINTENANCE_ENABLED=true` only when live maintenance PRs are acceptable. Verify one controlled live run end-to-end.
7. Set `AUTO_RELEASE_ENABLED=true` only when publication is acceptable. The heartbeat can then reserve publication of an eligible merged maintenance PR with `publish=true` intent. Use `check-agy-release.yml` with `dry_run=false` to reconcile an unfinished release. The controller supplies the exact commit and persisted reservation to `release.yml`; do not create unreserved recovery runs.

## Rollback

Set either variable to false. Because the publication job is job-level gated, a false/unset `AUTO_RELEASE_ENABLED` performs zero tag/release/asset writes. Published tags/releases are immutable history; publish a corrective patch version rather than moving or overwriting them.

## Heartbeat rollout after the initial commissioning

The trusted heartbeat has its own fifteen-minute schedule in `agy-import`.
`git-mirrors` remains an optional additional daily wakeup; no PuTTY or mirror
credential change is required. Review-triggered runs may still be held by GitHub,
but the independently scheduled controller reconciles their current PR evidence.
Do not weaken protections to make an event run execute.

Follow [pipeline-rollout.md](pipeline-rollout.md) for deployment. Restore any
one-time operator review exception after landing infrastructure. Feature PRs
such as migration work do not enter the routine maintenance allowlist.
