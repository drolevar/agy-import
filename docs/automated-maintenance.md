# Automated AGY maintenance releases

The pipeline runs in GitHub Actions. Its trusted heartbeat owns a durable queue
from upstream discovery through verified helper publication. `MAINTENANCE_ENABLED`
controls maintenance mutations and `AUTO_RELEASE_ENABLED` separately controls
publication. Code being present, a green controller job, or a successful AI run is
not evidence that the complete release lifecycle has been commissioned.

See the [test-first decision tree](maintenance-release-flow.md) for the two release paths and their AI usage.

## Sequence

1. `check-agy-release.yml` wakes every fifteen minutes (UTC minutes 8, 23, 38,
   and 53), or through manual dispatch. The existing daily `git-mirrors`
   dispatch remains an additional wakeup. Its PuTTY workflow and `MIRROR_TOKEN`
   are independent and unchanged. GitHub schedules can be delayed; the interval
   is a polling policy, not a delivery-time guarantee.
2. Every detector, review, check-completion, agent-completion, and release-completion
   workflow calls trusted `scripts/maintenance_pipeline.py` from `main`. They
   share one short controller concurrency group. Long AI/certification runs do
   not hold that lock. The controller re-reads state after other controllers
   mutate it, and a compare-and-swap conflict aborts the decision for a later
   fresh reconciliation.
3. Discovery admits exact stable upstream identities from AGY **1.5.21 onward**.
   This is the explicit post-commissioning admission floor. All pages are read;
   a newer release cannot make an earlier queued release disappear. Durable
   state remains `.github/maintenance/state.json` on `maintenance-state`.
   Existing tasks, PR numbers, paid-attempt counters, and reservations are
   adopted without resets. Historical 1.5.19 commissioning is not restarted.
4. `pipeline.active_fingerprint` selects one build through **verified publication**.
   Later builds wait in version order. Already accepted or uncertain reservations
   reconcile before discovery, ordinary PR bookkeeping, or another allocation.
   A queued PR never merges or consumes a repair while another fingerprint owns
   the slot. A merged active PR reaches publication recovery before any queued
   branch-refresh work.
5. The trusted controller refreshes adopted PRs across protected infrastructure
   changes with GitHub's expected-head `update-branch` operation. This keeps
   inherited workflow/controller changes outside the agent's incremental patch.
   An uncertain refresh retains its receipt; a protected-path integration
   conflict becomes an explicit blocker rather than spending AI on a forbidden
   patch. Later allowed-path conflicts can use the bounded repair path.
6. A fresh build first receives a read-only native preflight. A pass opens a deterministic release PR. Repeated evidence of an adapter defect reaches the maintenance agent. Inconclusive preflights retry separately and can block without consuming any AI attempts. Initial implementation and repair share **at most three AI attempts per exact
   fingerprint**. The existing Copilot workflow still enforces its per-run and
   daily credit limits. The reservation is saved before dispatch. Stable receipts
   keyed by head and review/check identity survive completion, so repeated
   heartbeat ticks do not create fresh paid attempts. A failed repair without a
   new head blocks explicitly. An ordinary `COMMENTED` review with no current,
   unresolved finding consumes no repair attempt and does not create a re-review
   loop. Superseded reviews and old-head checks are ignored.
   If an automatic review finished before required CI evidence became available,
   one persisted review request may refresh it after CI succeeds; repeated ticks
   cannot request it again for that head.
7. Routine agent changes remain confined to the existing allowlist. The agent
   cannot modify workflows, controllers, policy, the client API, or instructions.
   Trusted metadata checks require the next helper patch version, matching release
   notes/intent, the active exact AGY build, and preservation of already certified
   and published targets. Only failures from the trusted helper, maintenance-gate,
   and client workflows can trigger paid code repair; infrastructure failures are
   reported separately.
8. `maintenance-gate` and helper `test` remain required checks. Helper CI verifies
   the **built runtime version** against release intent, downloads and verifies
   every exact candidate, runs client/helper integration and controlled-provider
   native certification, and validates compatibility evidence. For maintenance
   PRs, the harness, validator, and bundle builder come from trusted `main`.
   After successful helper CI on a same-repository maintenance PR, a read-only
   approval observer watches the active PR head for up to 30 polls, 30 seconds apart.
   Successful helper CI on main can also recover an already-approved active head.
   The observer waits outside the controller lock. An effective approval wakes
   the existing serialized controller, which independently rechecks all guards.
9. Helper CI publishes `native-certification-evidence` and
   `certified-helper-candidate` artifacts. The latter contains the tested helper,
   exact-build manifest, full certification evidence, and checksums. Its provenance
   is generated by CI and correlated with the current PR head/test-merge commit.
   Agent-authored or historical URLs in committed build metadata are not the
   authoritative provenance of the current binary. Committing a new CI URL after
   every run is deliberately unnecessary.
10. For a generated patch the controller verifies the entire regenerated Git tree and current shipping evidence. Other maintenance patches require current-head Copilot approval. Both paths recheck effective review
    decisions, successful required checks, no failed/pending checks, same-repository
    identity, trusted path policy, and the current base. It directly squash-merges
    a clean PR with `expectedHeadOid`. The heartbeat does not arm deferred auto-merge
    that could outlive those decisions. Changed heads/bases are reevaluated later.
11. A merged PR retains the active queue slot. The heartbeat reserves a separate,
    bounded publication run for its exact merge commit and dispatches `release.yml`.
    Release runs use `agy-release-reservation:<reservation>` names, so dispatch
    recovery does not confuse the workflow revision SHA with the release commit.
    Direct unreserved release dispatch and ordinary `main` pushes do not allocate
    another publication independently.
12. The release workflow builds once, certifies **that exact binary**, and uploads
    `release-bundle-<commit>`. A successful `certify` job, exact workflow/run identity,
    immutable artifact ID, original run/attempt, ZIP digest, and four asset hashes
    are pinned in durable state. Publication downloads and verifies that bundle;
    it does not build another helper. If publication fails, recovery skips native
    recertification and reuses the original bytes and provenance.
13. `publish_release.py` verifies tags, draft targets, every existing/uploaded asset,
    and the complete published release. Conflicting bytes are never overwritten.
    A missing or expired frozen artifact blocks recovery rather than silently
    regenerating evidence over an unfinished draft. Publication has at most three
    separate non-AI run reservations; it does not consume or reset the AI budget.
14. Only a non-draft release with the correct peeled tag, exact commit, active build
    membership, complete assets, and matching frozen hashes completes the item.
    The next queued PR then receives the next version and cumulative target set.
    A `published` bookkeeping entry alone is not completion proof. After verifying
   publication the controller immediately rereads the queue once, allowing the
   next reservation to proceed without waiting for a scheduled run.

## Release bundle and recovery

New releases have four assets:

- `agy-import_<version>_linux_amd64.tar.gz`: the exact native-certified helper;
- `compatibility-manifest.json`: schema-2 identities and trusted provenance;
- `certification-evidence.json`: the exact native evidence covered by the manifest;
- `SHA256SUMS`: hashes for every other asset.

Historical schema-1 releases can be verified as already-published history. They
cannot be used as new/draft release bundles. In particular, helper/v0.1.1 remains
immutable history; infrastructure or migration documentation merges do not
republish it.

For ordinary recovery, dispatch `check-agy-release.yml` with `dry_run=false` after
inspecting the reported failure. Do not manufacture a release reservation, reset
attempt counters, or manually overwrite state. The heartbeat associates accepted
runs and reuses any frozen artifact before allocating another permitted run.

`--dry-run` performs read-only discovery/metadata checks and may fetch local Git
objects. It does not create state branches, save remote state, request reviews,
update branches, dispatch workflows, create issues, merge, or publish.

See [pipeline-rollout.md](pipeline-rollout.md) for the finite deployment and live
acceptance procedure. Passing synthetic transport tests is not a substitute for
that credentialed cloud evidence.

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
