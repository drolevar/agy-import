# Agent Instructions

## Project snapshot

`agy-import` is a working Linux/amd64 helper that creates a new Antigravity CLI conversation from caller-selected user/assistant text without invoking a model during import.

Current commissioned helper release:

- helper version `0.1.1`
- release tag `helper/v0.1.1`
- archive `agy-import_0.1.1_linux_amd64.tar.gz`
- release commit `1fbc5305b0d93ec7c03ca27f7f791a11f8dbe791`
- certified exact AGY versions: `1.5.18` and `1.5.20`
- supported platform: Linux/amd64 only

The README and implementation plan still contain stale “native importer pending” language. Treat this file, `compatibility/certified-builds.json`, `release/intent.json`, and the commissioned release evidence as the current state until those documents are refreshed.

Native certification uses real AGY binaries against a controlled synthetic localhost provider. It is not evidence about Google-hosted provider behavior.

## Architecture map

| Path | Responsibility |
| --- | --- |
| `cmd/agy-import/` | CLI entry point: `import`, `capabilities`, and `doctor` |
| `internal/protocol/` | strict protocol-v1 parser, semantic digest, limits, and validation |
| `internal/antigravity/` | exact target validation, store inspection, native SQLite/protobuf writer, operation journal, retry reconciliation, transcripts, and summaries |
| `client/` | independent standard-library-only Go client module used by consumers such as `showagent` |
| `integration/clienthelper/` | end-to-end client/helper lifecycle tests against a built helper and exact AGY binary |
| `compatibility/` | exact candidate and certified AGY build identities and evidence metadata |
| `release/` | committed release intent consumed by `release.yml` |
| `scripts/` | certification, evidence validation, release publication, detector, repair, reconciliation, and automerge controllers |
| `tests/` | Python controller/workflow/publication rehearsal tests |
| `.github/workflows/` | trusted CI, maintenance, review, repair, automerge, and release automation |
| `docs/` | protocol, architecture, compatibility, setup, maintenance, and release documentation |

## Implemented importer behavior

The importer:

- accepts protocol v1 JSON with ordered `user`/`assistant` text;
- validates exact AGY executable version and SHA-256 before mutation;
- supports Linux/amd64 only;
- supports exact AGY `1.5.18` and `1.5.20` effective binaries;
- writes native conversation SQLite data, summary metadata, Jetbox projection, and transcript mirrors;
- uses operation ID plus semantic digest journaling for exact retry and interruption recovery;
- returns `already_exists` for a completed exact retry;
- rejects semantic reuse of the same operation ID with `operation_conflict`;
- fails closed with `unsupported_target`, `target_busy`, `write_failed`, or `verification_failed` rather than silently cleaning uncertain state;
- preserves unrelated store contents and later native turns.

The importer does not transfer execution state, pending tools, attachments, permission grants, model internals, or original source timestamps. It imports plain user/assistant text only.

## Build and verification commands

Run commands from the repository root unless noted otherwise.

### Helper and native writer

```bash
test -z "$(gofmt -l cmd internal)"
go vet ./cmd/... ./internal/...
go test -race -shuffle=on -timeout=5m ./cmd/... ./internal/...
```

Build the Linux/amd64 helper:

```bash
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags='-s -w' -o /tmp/agy-import ./cmd/agy-import
```

### Independent Go client

```bash
cd client
test -z "$(gofmt -l .)"
go vet ./...
go test -race -shuffle=on -timeout=3m ./...
go list -m all
```

`go list -m all` should list only the client module itself; the client intentionally has no third-party dependencies.

### Client/helper integration tests

These tests require a built helper and an exact certified AGY binary:

```bash
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags='-s -w' -o /tmp/agy-import ./cmd/agy-import
AGY_IMPORT_TEST_HELPER=/tmp/agy-import AGY_IMPORT_TEST_AGY=/path/to/exact/antigravity bash -c 'cd integration/clienthelper && go test -race -timeout=5m ./...'
```

Always use a temporary explicit store for tests. Do not run tests or ad hoc imports against the real default user store unless the user explicitly asks for that exact operation.

### Python controllers and rehearsals

```bash
python3 -m py_compile scripts/*.py tests/*.py
python3 -m unittest discover -s tests -v
```

### Native certification

Cloud certification is workflow-driven and downloads exact candidate archives. Local manual certification requires a built helper, an exact candidate AGY binary, an isolated output directory, and normally a pinned `showagent` binary:

```bash
python3 scripts/native_certification.py /tmp/agy-import /path/to/exact/antigravity /tmp/native-certification /path/to/showagent
```

Then validate evidence with:

```bash
python3 scripts/validate_compatibility_evidence.py --compatibility compatibility --evidence-dir /path/to/evidence --helper /tmp/agy-import
```

Do not represent localhost-provider certification as Google-hosted provider evidence.

## Agentic workflow changes

`.github/workflows/agy-maintenance.md` is the source for the compiled agentic workflow. After changing it, regenerate and inspect the lock file:

```bash
gh aw compile
```

Run the Python controller/workflow tests afterward. Do not hand-edit `agy-maintenance.lock.yml` except for an explicitly documented security correction that is subsequently preserved by compilation/tests.

## Maintenance automation safety rules

- Do not dispatch live AI maintenance without explicit user authorization.
- Do not reset or increase maintenance attempt counters.
- Do not edit `maintenance-state` manually to manufacture completion, retry eligibility, publication, or recovery state.
- Do not move or delete published tags, overwrite published release assets, or mutate releases to manufacture recovery cases.
- Do not weaken rulesets, branch protection, trusted-path policy, credential boundaries, redaction guards, or AI spending limits to make a check pass.
- Do not use or modify PuTTY mirroring or `MIRROR_TOKEN` for AGY maintenance.
- Never print or commit secret values.

Operational stop controls are repository variables:

- `MAINTENANCE_ENABLED=false` prevents new enabled maintenance dispatch paths;
- `AUTO_RELEASE_ENABLED=false` prevents the publication job from running;
- already-running jobs must be inspected separately because changing variables does not undo in-flight mutations.

## Compatibility expansion rules

A new AGY build is unsupported until all of the following are true:

1. its exact archive and effective binary digests are recorded as candidates;
2. controlled-provider native certification passes for that exact binary;
3. compatibility evidence validates against the built helper and candidate metadata;
4. the exact build is promoted in `compatibility/certified-builds.json` through the normal reviewed path.

A digest match, successful compile, or success on a nearby version is not compatibility evidence.

## Non-interactive shell commands

Always use non-interactive flags with file operations to avoid hanging on confirmation prompts.

```bash
cp -f source dest
mv -f source dest
rm -f file
rm -rf directory
cp -rf source dest
```

Other commands that may prompt:

- `scp` and `ssh`: use `-o BatchMode=yes`
- `apt-get`: use `-y`
- `brew`: use `HOMEBREW_NO_AUTO_UPDATE=1`

<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:46cd31e7 -->
## Beads Issue Tracker

This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

### Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```

### Rules

- Use `bd` for ALL task tracking — do NOT use TodoWrite, TaskCreate, or markdown TODO lists
- Run `bd prime` for detailed command reference and session close protocol
- Use `bd remember` for persistent knowledge — do NOT use MEMORY.md files

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:
   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   bd dolt push
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.
<!-- END BEADS INTEGRATION -->

<!-- BEGIN BEADS CODEX SETUP: generated by bd setup codex -->
## Beads Issue Tracker

Use Beads (`bd`) for durable task tracking in repositories that include it. Use the `beads` skill at `.agents/skills/beads/SKILL.md` (project install) or `~/.agents/skills/beads/SKILL.md` (global install) for Beads workflow guidance, then use the `bd` CLI for issue operations.

### Quick Reference

```bash
bd ready                # Find available work
bd show <id>            # View issue details
bd update <id> --claim  # Claim work
bd close <id>           # Complete work
bd prime                # Refresh Beads context
```

### Rules

- Use `bd` for all task tracking; do not create markdown TODO lists.
- Run `bd prime` when Beads context is missing or stale. Codex 0.129.0+ can load Beads context automatically through native hooks; use `/hooks` to inspect or toggle them.
- Keep persistent project memory in Beads via `bd remember`; do not create ad hoc memory files.

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.
<!-- END BEADS CODEX SETUP -->
