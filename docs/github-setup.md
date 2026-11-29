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

Set them to `true` only after a successful manual dry run and review of the first live maintenance PR.

## Actions and protection prerequisites

1. Allow GitHub Actions in both repositories. Permit the pinned actions used by workflows. No self-hosted runner is required.
2. Enable Copilot code review for `agy-import`; require a new review for new pushes. Do not configure self-approval or ruleset bypass.
3. Protect `main` in `agy-import` with squash merges and required checks including `maintenance-gate`, `helper / test` (or the exact displayed job names after the first run), and the existing client check when its path filter runs. Because `maintenance-gate` reruns the client tests itself, an adapter-only PR cannot pass merely through a skipped path-filtered workflow.
4. Protect `.github/**`, `schema/**`, `examples/**`, `client/**`, instructions, and acceptance policy through CODEOWNERS or rulesets. Routine automation is not allowed to change those paths.
5. Confirm billing/Copilot usage limits externally. The workflow bounds attempts to three per exact release fingerprint; GitHub Actions variables cannot enforce a hard provider-side credit cap.

## Activation sequence

1. Merge the git-mirrors scheduler PR and the agy-import bootstrap PR.
2. Create the secrets and variables above with both switches false.
3. Run `check-agy-release.yml` manually with `dry_run=true`; inspect output. It must not create PRs, issues, tags, releases, or dispatches.
4. Enable Copilot review and branch protection.
5. Set `MAINTENANCE_ENABLED=true` only when live maintenance PRs are acceptable. (The current detector is intentionally conservative; treat this as the operator switch for the dispatch path.)
6. Review the first maintenance PR and cloud evidence manually. Merge it only if the exact native certification passes.
7. Set `AUTO_RELEASE_ENABLED=true` only when publication is acceptable. The next merge containing a changed `release/intent.json` can publish `helper/vX.Y.Z` for the exact pushed SHA.

## Rollback

Set either variable to false. Published tags/releases are immutable release history and must not be moved or overwritten; publish a corrective patch version instead.
