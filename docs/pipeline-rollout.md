# Maintenance heartbeat rollout and PC hand-off

## Scope and starting point

PR #17 merged at `cd9e13043b18681c99843091162a833675eb2b05`. This infrastructure
change is based on that commit and contains no further migration implementation.
Issue #16 remains the migration work tracker.

At the implementation audit, maintenance PR #18 (AGY 1.5.21) and #19 (1.5.22)
were open with one consumed AI attempt each. AGY 1.5.23 was available. Both PRs
proposed helper 0.1.2, while the published helper remained 0.1.1. These are
observations to refresh at deployment, not instructions to overwrite live state.

The change remains a draft until cloud integration is verified. No production
activation, paid lifecycle dispatch, release, or ruleset change is authorized by
this document itself.

## PC coding-agent hand-off

Fetch the infrastructure PR and inspect its diff against current `main`. Use the
existing repository Beads workflow; the implementation environment had no `bd`
binary and made no Beads state or synchronization changes.

Validate the combined code before proposing a merge:

```bash
python3 -m py_compile scripts/*.py tests/*.py
python3 -m unittest discover -s tests -v
test -z "$(gofmt -l cmd internal)"
go vet ./cmd/... ./internal/...
go test -race -shuffle=on -timeout=5m ./cmd/... ./internal/...
(cd client && go vet ./... && go test -race -shuffle=on -timeout=3m ./...)
git diff --check
```

Use isolated stores and the exact certified AGY binaries for native validation.
Review the current-head cloud helper artifact, including the new schema-2
candidate manifest, runtime helper version, test-merge/commit identity, run URL,
native assertions, and checksums. The agentic workflow source and compiled lock
are unchanged by this PR. If an integration correction changes the source,
regenerate the lock with the project's `gh aw compile` toolchain and preserve
the redaction guard; do not hand-edit the lock.

Inspect the trusted Actions integration specifically:

- all maintenance wakeups check out `main` and invoke the same controller;
- the shared controller lock is short and does not encompass child AI/release runs;
- existing paid attempt counters and reservations remain intact;
- required approvals/checks and the routine path policy remain enforced;
- the custom maintenance token can update a maintenance branch, request review,
  dispatch workflows, and update durable state without exposing its value;
- `release.yml` can claim a persisted reservation, identify its own run/job and
  immutable artifact, and publish using the frozen bytes;
- any temporary operator review-policy exception is restored after landing.

Use normal review and the operator's agreed merge route for this infrastructure
PR. Do not use a manual merge of #18/#19 as substitute evidence for the trusted
maintenance controller.

## Finite live acceptance after authorized deployment

Start with `check-agy-release.yml`, `dry_run=true`. It should identify the current
queue and proposed action with zero remote mutations. Confirm observed work and
budgets against GitHub before allowing the live controller to proceed.

After the operator authorizes the credentialed live run, use
`check-agy-release.yml` with `dry_run=false`. Keep the existing intended activation
variables and review protections; no counter reset or credit-cap increase is
part of this rollout. Observe this bounded sequence:

1. Adopt the existing tasks and queue in version order; historical 1.5.19 stays
   untouched and published 1.5.18/1.5.20 are not recreated.
2. Refresh adopted branches across the infrastructure update through the trusted
   server-side operation. A conflicting protected-path refresh must report its
   blocker before spending an AI attempt. For later conflicts limited to routine
   paths, the controller records an expected-head branch update that retains
   both parents and the candidate versions of conflicting files. The new head
   is held for bounded same-PR repair with explicit conflict context and must
   pass fresh checks and review before merging.
3. Let a heartbeat detect an actionable current-head finding even if the original
   review-event workflow was held. Confirm exactly one reserved same-PR repair.
4. Observe the repaired head's CI, trusted candidate artifact, effective Copilot
   approval, and guarded squash merge. Preserve the accepted head and merge SHA.
5. Observe the exact merge commit's certification and frozen release artifact,
   followed by a complete published helper release with the correct runtime
   version and exact AGY target set.
6. Repeat controller reconciliation and verify no duplicate AI allocation,
   merge, tag, or publication. Test an interrupted upload in a controlled
   rehearsal repository if needed; do not delete or corrupt production assets
   to create a recovery case. The recovered run must reuse the original artifact
   ID, all four asset hashes, and original certification run.
7. Observe the next queued build receive the next patch version and preserve all
   previously certified targets. New upstream arrivals remain queued.

Return PR/head/check/review/run/release links and the relevant sanitized state
receipts. Report a blocked or incomplete step as such. The Python tests use
synthetic helper/evidence fixtures and intercepted transports; they do not prove
live Copilot billing, GitHub approval behavior, artifact access, or native cloud
execution.

## Stops and bounded failures

`MAINTENANCE_ENABLED=false` prevents new enabled maintenance paths;
`AUTO_RELEASE_ENABLED=false` prevents new publication jobs. Inspect already
running work separately. A controller state conflict is retried from a fresh
snapshot on a subsequent wakeup. A failed repair, protected-path integration
conflict, missing frozen artifact, or exhausted budget requires investigation;
preserve its reservations and evidence rather than reset the counter.

### Reviews of a certified candidate

Before requesting Copilot review, the controller downloads the successful
same-repository helper job's candidate artifact. It checks the ZIP digest,
manifest, native evidence, run attempt, fingerprint, and the two parents of
the tested PR merge commit. The PR comment links those exact bytes without
changing the certified head. Independent approval still comes from GitHub.

If a review-triggered repair finishes successfully without changing the head,
the block stays in place while the controller requests one evidence-backed
review for that head. A newer effective approval or a new actionable finding
can return the task to normal guarded reconciliation. A repeated carried
finding, uncertain delivery, or missing evidence retains the block and all
consumed attempts. Inspect the recorded evidence review and original blocker
when intervention is required.
