# Migration certification and release evidence contract

**Status: initial contract for GitHub issue #16. Migration certification is not implemented.** This document defines the evidence required before the helper may advertise or release bidirectional migration support. Controlled-provider certification is evidence about exact local native binaries and storage behavior only; it is not evidence about Google-hosted provider behavior.

## Certification boundary

Ordinary migration never invokes a model and reports `verification.native_resume = not_run`. Native continuation, reconciliation, and provider traffic occur only inside the isolated certification harness.

Certification must prove both directions and both modes where support is claimed:

- `cli_to_desktop` clone;
- `cli_to_desktop` move;
- `desktop_to_cli` clone;
- `desktop_to_cli` move.

A release may certify a narrower matrix only if capabilities and release metadata advertise exactly that narrower support. Missing evidence must prevent a broader claim.

## Candidate certification route

The first Desktop target cannot be present in the production target list before evidence exists. Certification therefore uses two phases:

1. **Candidate phase** — run migrations with an explicit candidate mode against isolated stores only.
2. **Production phase** — after exact candidate evidence is reviewed and the target identity is admitted, rerun the required tests with the final production helper and candidate mode disabled.

Candidate mode must:

- require explicit isolated Gemini home and store roots;
- refuse canonical user stores;
- record that evidence is candidate evidence;
- never relax production target validation outside the isolated certification invocation.

## Pinned artifact identity

Every certified target profile must bind exact artifact identities. For CLI this includes at least:

- AGY CLI version;
- platform and architecture;
- effective AGY executable SHA-256;
- upstream archive name and archive SHA-256 where applicable.

For Desktop this includes at least:

- Desktop version/build identity;
- platform and architecture;
- Electron version;
- effective Desktop executable SHA-256;
- `app.asar` SHA-256;
- `language_server` SHA-256;
- acquisition URL or immutable cache object reference.

The effective Desktop executable digest is required in addition to `app.asar` and `language_server` digests. A target missing any required identity is uncertified.

## CI artifact provisioning

Once a certified Desktop target is advertised, ordinary CI must be able to provision the pinned Desktop artifact set. Before Desktop targets are enabled, the implementation must provide either:

- an official pinned download source with required SHA-256 verification; or
- an operator-controlled immutable artifact cache with required SHA-256 verification.

CI must fail when a certified Desktop target is advertised but its pinned artifacts cannot be provisioned. It must not silently skip migration certification in that configuration.

## Required fixtures

Certification requires both synthetic edge-case fixtures and a sanitized native Desktop-produced fixture.

The native Desktop fixture must:

- be produced by real Desktop artifacts using the controlled provider and synthetic nonsensitive content;
- be sanitized without destroying representative native structure;
- include user input, planner responses, tool calls/tool results, metadata/generator rows, annotation state, and relevant brain artifacts;
- include at least one absolute source-brain reference for move/retention validation;
- have a recorded fixture identity and hash.

Synthetic fixtures remain useful for malformed/noncanonical protobuf encodings, schema variations, interruption injection, and boundary conditions. They do not substitute for representative native Desktop history.

## Required native assertions

CLI destination certification must use a real exact AGY binary in an isolated store and establish at least:

- direct conversation identity/load behavior;
- fresh-process discovery where claimed;
- exact user/assistant and representative tool/history preservation;
- continued native turns persist without deleting migrated content;
- exact retry reconciliation.

Desktop destination certification must perform mandatory native metadata assertions for:

- conversation identity;
- step count;
- project identity;
- title.

These assertions may use the isolated `language_server --standalone` route or another exact native mechanism. Manual UI checks may supplement them, but inability to perform the mandatory native metadata assertions leaves the Desktop target uncertified.

## Migration-specific behavior evidence

The certification matrix must include evidence for:

- interruption after destination publication but before source retirement;
- interruption after source retirement but before completion recording;
- exact retry after completion with original source absent;
- destination collision by unrelated artifact;
- duplicate conversation ID in both stores where one artifact is not journal-owned;
- committed source change between snapshot and retirement;
- concurrent importer lock conflict;
- opposite-direction migration serialization;
- child-reference `refuse` and `detach` behavior;
- archived Desktop `refuse` and `activate` behavior;
- source-brain retention preserving a historical absolute reference;
- unrelated conversations, projects, settings, annotations, brain artifacts, summaries, and transcript mirrors preserved.

A committed source change between snapshot and retirement must never produce a successful move result omitting that change.

## Exact evidence binding

Migration certification evidence must bind:

- helper version;
- helper binary SHA-256;
- platform and architecture;
- migration protocol version;
- protobuf map version;
- AGY CLI version and effective executable SHA-256;
- Desktop version/build identity;
- effective Desktop executable SHA-256;
- Desktop `app.asar` SHA-256;
- Desktop `language_server` SHA-256;
- direction;
- mode;
- fixture identity and hash;
- certification timestamp;
- output artifact paths and hashes.

Evidence must identify whether it is candidate or production evidence. Production release claims require production evidence.

## CI and release enforcement

Both ordinary helper CI and the release path need migration enforcement:

- `.github/workflows/helper.yml` runs migration unit/integration tests and, when pinned artifacts are available, migration certification.
- `.github/workflows/release.yml` builds the exact helper, runs required migration certification, validates evidence, and includes migration support in the published manifest only when evidence matches exactly.
- Compatibility metadata distinguishes import certification from migration certification.
- Missing, stale, mismatched, or candidate-only migration evidence prevents a release from claiming migration support.
- Capabilities, documentation, and release notes must not advertise migration support absent matching evidence.

A release rehearsal must demonstrate both:

1. a passing evidence-bound publication path; and
2. a failing path when migration evidence is missing or mismatched.
