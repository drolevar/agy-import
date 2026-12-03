# Migration recovery, locking, and durability contract

**Status: initial contract for GitHub issue #16. Migration execution is not implemented.** This document defines the ordering and persistence rules that the migration executor must satisfy before move support is implemented. It supersedes weaker wording in the research reference where they differ.

## Non-negotiable invariants

1. After a completed operation, the same `cascade_id` must never be simultaneously active in both canonical CLI and Desktop `conversations/` stores.
2. The executor must never overwrite, delete, rename, or roll back an artifact it cannot prove is owned by the current journaled operation.
3. Uncertain artifacts are preserved and reported; they are not silently cleaned.
4. A move must not report success when the source changed after the migrated snapshot in a way missing from the destination.
5. Recovery of an existing operation is not a new operation and must not be rejected by new-operation duplicate-ID or source-existence checks.

## Supported quiescence condition

Move requires native CLI/Desktop writers to remain stopped throughout the operation. Process scans, presence files, and fingerprints are interference detectors only. They do not establish exclusive access against an uncoordinated native writer.

The executor must check for native writers:

- before taking the source snapshot;
- before destination publication;
- before source retirement.

If a native writer appears before destination publication, abort before target mutation with `target_busy`. If one appears after publication, preserve the source, destination, and journal, and return `target_busy` or `outcome_uncertain` according to the phase. Never claim a successful move in that state.

If a future implementation must tolerate native applications starting concurrently, it needs an actual exclusion mechanism that remains effective through retirement. Another scan alone is not such a mechanism.

## Lock ordering

Migration uses a coordination lock in the configured Gemini home:

```text
<gemini-home>/.agy-migration.lock
```

It then acquires the existing importer lock for every affected canonical store in lexicographic absolute-path order:

```text
<source-store>/.agy-import.lock
<destination-store>/.agy-import.lock
```

The order is always:

1. migration coordination lock;
2. importer store locks in sorted order.

This serializes opposite-direction migrations and prevents migration/import overlap in helper-owned stores. Existing import operations do not acquire the migration lock, but they do acquire their destination-store importer lock; because they never acquire locks in the reverse order, this ordering avoids a lock cycle.

Dry-run performs read-only inspection and does not create journals or lock files. It may report observed lock/process state but does not reserve anything.

## Operation journal

Every non-dry-run migration has exactly one operation journal scoped to the destination migration state directory. Journal entries include at least:

- protocol version;
- operation ID;
- semantic request digest;
- direction and mode;
- source and destination surface identities;
- source conversation ID;
- destination conversation ID;
- source and destination artifact paths;
- SQLite main database and applicable WAL/SHM sidecar paths, ownership, recovery representation, and per-component retirement state;
- exact native build/target and store-schema compatibility identity validated before mutation;
- operation-owned staging and recovery paths;
- phase;
- source-stability fingerprint;
- transformed/published artifact hashes;
- project entries created by the operation;
- source-brain retention decision;
- created/updated timestamps;
- error or uncertainty details.

Journal updates are atomic and durable. Both the journal file and containing directory are synchronized before the operation may cross the next destructive boundary.

Suggested phases:

```text
validated
snapshot_started
snapshot_completed
destination_staged
destination_published
destination_verified
source_retirement_started
source_retired
completed
```

Clone omits source-retirement phases. Additional phases may be added only when recovery behavior is explicit.

## Recovery-before-preflight ordering

After strict parsing and path resolution, the executor uses this order:

1. Resolve surface roots and canonical artifact paths.
2. Acquire locks in the documented order.
3. Open or create the operation journal.
4. If a journal exists for the operation ID:
   - compare the semantic digest;
   - return `operation_conflict` for a different digest;
   - establish ownership of the journaled artifacts before choosing recovery actions;
   - reconcile owned incomplete state, or verify completed state, before applying new-operation source-existence and duplicate-ID checks.
5. Only when no journal exists, perform new-operation preflight:
   - exact target and schema compatibility;
   - source exists;
   - destination contains no conflicting non-owned artifact;
   - no unsupported duplicate ID exists across stores;
   - child/archive/top-level eligibility;
   - target quiescence.
6. Execute the phase machine.
7. Exact retries resume according to the journal phase.

A journal match does not exempt recovery from compatibility validation. Before any mutating reconciliation action—including replaying installation, publishing a destination artifact, retiring a source artifact, or completing a partially retired artifact set—the executor must revalidate the exact applicable native build/target and store schema under the write gate in [schema compatibility](schema-compatibility.md). If a native update or store-schema change makes recovery unsupported, preserve the journal and artifacts and stop unless recovery across that exact transition is explicitly certified. This is the migration form of the [recovery after an upgrade](schema-compatibility.md#recovery-after-an-upgrade) policy.

Compatibility revalidation does not turn recovery into fresh-operation preflight. The recovery exceptions remain: operation-owned intermediate duplicate IDs are valid recovery states, and a completed move whose original source is absent remains a valid retry state. When journal evidence already proves completion, exact retry may limit itself to read-only verification of the artifacts and state needed to report the completed result. It must not replay installation or impose fresh-operation checks solely because they would be required for a new operation. Read-only verification does not authorize mutation; if verification instead shows incomplete or inconsistent state, every subsequent mutation requires the compatibility validation above.

This makes the following valid recovery states rather than automatic duplicate-ID errors:

- destination published but source not retired;
- source retired but completion not recorded;
- completed move whose original source is absent.

Required interruption tests:

- interruption after destination publication but before source retirement;
- interruption after source retirement but before completion recording;
- exact retry after completion with the original source absent;
- same operation ID with changed semantic content;
- unrelated duplicate conversation ID in the opposite store;
- unrelated pre-existing destination artifact.

Retries must retain original identity and preserve unrelated data.

## Source-stability fingerprint

SQLite online backup produces a consistent committed snapshot. It does not freeze subsequent source writes or synchronize annotation and brain artifacts. The executor therefore derives the baseline database fingerprint from the exact unmodified SQLite backup selected for transformation. It derives annotation and brain hashes from the exact staged source bytes selected for migration. The executor persists that baseline without replacing it with a later live-source fingerprint, and compares fresh source state against it before destination publication and before source retirement.

The fingerprint covers:

- a deterministic logical dump/hash of the source conversation database's relevant committed tables, including ordered row identities and length-framed blob values;
- schema/user-version/application-ID values where applicable;
- source annotation bytes when present;
- the relevant source brain tree as a recursive digest of sorted relative paths, entry types, permissions where relevant, symlink targets, and file bytes.

Before retirement, the executor takes a fresh committed read/backup or logical scan and compares the database fingerprint. Live annotation and brain artifacts must also match their recorded hashes.

If the fingerprint differs:

- before destination publication: abort without target mutation;
- after destination publication: preserve both source and operation-owned destination artifacts, keep the journal, and return `outcome_uncertain` or verification failure rather than reporting a successful move;
- for clone: the source remains authoritative, so the operation may complete only when the result clearly identifies the snapshot point and emits a source-change warning; clone never retires the source.

A required certification test commits a source change between snapshot and retirement. The operation must not silently report a successful move omitting that change.

## Durable no-replace publication

The existing import helper's file-atomic write pattern is not sufficient for migration moves. Migration uses migration-specific publication primitives:

1. Stage files or directories on the same filesystem as the destination parent.
2. Write and flush file contents.
3. `fsync` every staged file.
4. For directory payloads, `fsync` every staged directory bottom-up, including the staged tree root, before publishing the root.
5. Publish with a no-replace operation:
   - use Linux `renameat2(..., RENAME_NOREPLACE)` where atomic rename is appropriate;
   - a hardlink-plus-unlink pattern is acceptable for regular files when atomic and no-replace;
   - plain `os.Rename` is not sufficient where an unrelated destination may already exist.
6. `fsync` the containing destination directory after publication and before recording durable destination verification.
7. Verify the published artifact from disk rather than trusting staging memory.
8. Record `destination_verified` in the durable journal before any source retirement.

Directory payloads such as brain trees are staged as complete sibling directories and published no-replace. The executor never merges into or replaces an unrelated existing directory.

## Filesystem-aware retirement durability

Explicit store overrides may put source, destination, and recovery storage on different filesystems. Source retirement must not assume a direct rename works. All recovery entries are operation-owned and no-replace. When recovery requires a new directory, create it before use and synchronize its parent directory; when entries are created inside a directory, synchronize that containing directory. These directory-durability steps are part of retirement, not optional cleanup.

A failed synchronization, copy, link, rename, or unlink must leave an incomplete or uncertain journaled state. The operation must not advance to successful durable retirement when any required durability step failed, even if a namespace mutation already occurred.

### Same filesystem: hardlink followed by unlink

For a regular file retired into recovery on the same filesystem:

1. Establish durable recovery data for the file, including synchronizing the source file data before relying on it as recovery content.
2. Create a no-replace hardlink at the operation-owned recovery path.
3. `fsync` the recovery parent directory before unlinking the source.
4. Unlink the source path.
5. `fsync` the source parent directory.
6. Only then record the artifact's retirement as durable in the journal.

### Same filesystem: rename

Rename is a distinct namespace transfer; it is not a copy followed by removal. Use a no-replace rename into the operation-owned recovery path. Before invoking rename, synchronize the payload contents: `fsync` a regular-file payload, or every file and directory bottom-up for a directory payload. After the rename returns, synchronize both affected parent directories—the recovery parent and the original source parent, once if they are the same directory—before recording retirement as durable. If a crash or synchronization failure occurs after the rename but before those directory synchronizations or journal advancement, retry must treat retirement as incomplete or uncertain even though the namespace may already have changed.

### Cross-filesystem copy

When the recovery area is on another filesystem:

1. Copy bytes and required metadata into the no-replace operation-owned recovery path.
2. Verify the copied artifact hash/content against the exact artifact selected for retirement.
3. `fsync` copied files and their containing directories, bottom-up for directory payloads.
4. Only after the recovery copy is durable, remove the source entry.
5. `fsync` the source containing directory after removal.
6. Only then record the artifact's retirement as durable in the journal.

Recovery copies are for rollback and audit, not transparent substitutes at the original path.

## SQLite-aware retirement and retry

A stopped or crashed SQLite writer can leave committed transactions in the WAL that have not been checkpointed into the main database file. Taking a SQLite-aware backup for transformation preserves a logical snapshot, but it does not prove that the original main database file alone is a complete representation.

Before destructive removal of any part of the source database artifact set, the executor must establish a verified recoverable representation of the complete original logical database, including committed WAL contents. Acceptable forms are:

- a verified standalone SQLite recovery snapshot produced through the SQLite backup API or an equivalent SQLite-aware mechanism; or
- a correctly preserved, compatible main-database/WAL set captured and verified as a set under the operation's quiescence and locking contract.

Checkpointing the original database is permitted but is not the only valid solution. The recovery representation must remain unmodified even if a separate staged backup is transformed for destination publication. Whatever form is used, verification must establish that the recovery representation preserves the exact logical source snapshot selected for migration rather than a later live-source revision.

The journal must record the main database and applicable `-wal` and `-shm` sidecar paths, their existence, ownership, hashes or logical verification data where meaningful, recovery representation, and per-component retirement state. WAL may contain committed data and must never be treated as merely rebuildable. SHM is normally a rebuildable shared-memory index, but it is still part of the observed artifact set for ownership and retry accounting. Neither sidecar may be blindly deleted.

Retirement and retry treat the main database and applicable sidecars as one artifact set. After an interruption, the executor reconciles which components remain at canonical paths, which are present in operation-owned recovery, whether a standalone logical snapshot was verified, and which directory synchronizations and journal phases completed. Partial retirement is not durable completion.

A canonical `-wal` left behind after its main database has been retired is not a valid completed state, because the canonical database path may later be reused. Exact retry must first classify such a sidecar using journal ownership. If it is operation-owned, the retry must either preserve a consistent recoverable database/WAL set or complete retirement of that owned sidecar into recovery before reporting durable retirement. If ownership is uncertain or the artifact is unowned, preserve it and report uncertainty or conflict. Before publishing or creating a database at a reused canonical path, the executor must ensure that no stale operation-owned sidecar from an earlier operation remains there.

These rules preserve the source-stability contract. The baseline remains bound to the exact unmodified backup and staged artifact bytes selected for migration, fresh source state is compared against that baseline before destination publication and source retirement, and the SQLite recovery representation must cover that same logical snapshot.

## Future executor acceptance cases

Migration execution is not implemented in this milestone. The later executor milestone must include at least these acceptance tests:

1. **Unsupported upgrade during recovery:** interrupt an operation, upgrade the applicable native build or store schema to an unsupported generation, and retry. Mutating recovery is refused; the journal and artifacts are preserved unless recovery across that exact transition is explicitly certified.
2. **Retirement durability interruptions:** interrupt around recovery-entry creation, directory synchronization, source unlink or rename, and journal advancement. Retry retains a valid recoverable state and never falsely reports durable completion after a failed synchronization.
3. **Committed WAL retirement retry:** use a stopped or crashed writer with committed data still in WAL, interrupt retirement, and retry. The committed data survives in the verified recovery representation, artifact ownership is respected, and no stale operation-owned sidecar remains at a reused canonical path.

## Source brain retention

Historical step payloads can contain absolute paths into the original surface's `brain/<cascade_id>/` tree. Moving those files into recovery preserves bytes but breaks their historical paths.

Therefore, for a move:

- copy brain content needed by the destination to the destination brain tree;
- retire the source DB and annotation after verified publication;
- retain source brain artifacts at their original paths when preserved history can contain absolute references to them, unless certified native evidence establishes another mechanism that keeps those references working;
- emit `source_brain_retained` when this retention occurs;
- include a fixture containing an absolute source-brain reference in certification.

A later implementation may use a symlink or another mechanism only after native evidence demonstrates that historical references continue to resolve and that the mechanism does not violate the duplicate-active-conversation invariant.

## Project-file ownership

Destination project resolution may need to create a project entry when no matching project exists. This is distinct from modifying unrelated project files.

The contract is:

- pre-existing unrelated project files remain byte-identical;
- only operation-owned newly created project entries may be added;
- every created project entry is recorded in the journal;
- recovery may complete or remove only journal-owned entries;
- no unrelated project entry is modified.

Certification must distinguish these cases rather than using an overly broad “no project file mutation” assertion.
