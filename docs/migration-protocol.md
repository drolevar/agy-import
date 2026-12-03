# Migration protocol v1

**Status: initial contract for GitHub issue #16. The protocol parser exists; migration execution does not.** This document defines the strict `agy-migration` request/result contract for cloning or moving one top-level conversation between the AGY CLI and Antigravity Desktop stores. It is separate from import protocol v1 and does not change that commissioned contract.

The research evidence behind this contract is in [AGY-CLI-DESKTOP-SESSION-MIGRATION.md](AGY-CLI-DESKTOP-SESSION-MIGRATION.md). Recovery and durability rules are in [migration-recovery.md](migration-recovery.md). Protobuf field actions are in [migration-protobuf-map.md](migration-protobuf-map.md). Certification evidence rules are in [migration-certification.md](migration-certification.md).

## Scope and operating condition

Migration supports explicit `clone` and `move` operations in the directions `cli_to_desktop` and `desktop_to_cli`. The first implementation scope is one top-level conversation. Child subagents and Desktop side questions are not automatically co-migrated.

A move requires native CLI/Desktop writers to remain stopped throughout the operation. Process scans and source fingerprints detect observed interference; they do not establish exclusive access against an uncoordinated native writer. If strong exclusion is required while native applications may start concurrently, an actual exclusion mechanism through retirement is required.

Migration never invokes a model during ordinary operation. Ordinary migration reports `verification.native_resume = not_run`. Native continuation and provider traffic belong only to the isolated certification harness.

## Transport

Run `agy-import migrate --input PATH --json`, or use `--input -` to supply one UTF-8 JSON request on standard input. Standard output contains one JSON response. Standard error contains bounded diagnostics and must not echo conversation contents.

The request parser must:

- bound requests to 1 MiB unless a later protocol version changes the limit;
- reject trailing data;
- reject duplicate object keys at every depth;
- reject invalid Unicode, including unpaired UTF-16 surrogate escapes;
- reject unknown fields rather than ignoring misspellings;
- reject more than 128 nested containers;
- enforce field types before semantic validation.

JSON member names are case-sensitive. Requests are versioned as a whole; adding or changing request fields requires a new request version.

## Request shape

See [the request schema](../schema/migration-request-v1.schema.json), [the example](../examples/migration-request.json), and [the digest fixture](../examples/migration-request-digest.json).

Example:

```json
{
  "version": "agy-migration:request:1",
  "operation": {
    "id": "01JOPERATIONEXAMPLE",
    "mode": "move",
    "direction": "cli_to_desktop",
    "child_references": "refuse",
    "archived_conversations": "refuse",
    "strip_thought_signatures": false
  },
  "source": {
    "conversation_id": "87e5375a-45a4-406a-872d-b383d7e99388"
  },
  "target": {
    "title": "Optional destination display title",
    "project_id": "92bff37b-ebc1-47df-808e-ff79143ca5fb",
    "workspace": "/absolute/optional/workspace/override"
  }
}
```

| Field | Requirement and meaning |
| --- | --- |
| `version` | Required, exactly `agy-migration:request:1` |
| `operation.id` | Required stable caller identity; 1-128 ASCII letters, digits, `.`, `_`, `:`, or `-`, beginning with a letter or digit |
| `operation.mode` | Required, `clone` or `move` |
| `operation.direction` | Required, `cli_to_desktop` or `desktop_to_cli` |
| `operation.child_references` | Optional, `refuse` or `detach`; defaults to `refuse` |
| `operation.archived_conversations` | Optional, `refuse` or `activate`; defaults to `refuse` |
| `operation.strip_thought_signatures` | Optional Boolean; defaults to `false` |
| `source.conversation_id` | Required canonical lowercase UUID text for the top-level conversation to migrate |
| `target` | Optional object containing only `title`, `project_id`, and `workspace` |
| `target.title` | Optional destination display title, at most 4096 bytes |
| `target.project_id` | Optional safe project identifier; 1-128 ASCII letters, digits, `.`, `_`, `:`, or `-`, beginning with a letter or digit |
| `target.workspace` | Optional absolute Linux path used as an explicit workspace override; embedded NUL is invalid |

The target object may be omitted when no override is needed. Within a present target object, `project_id` and `workspace` must be omitted rather than explicitly empty; an explicitly empty string is invalid for either field. Omitted optional strings digest as empty strings. No Unicode normalization, whitespace rewriting, path canonicalization, or JSON escaping is applied to digest tokens.

## Operation identity

`operation.id` is always required on the wire. A client may generate it locally before sending the request, including by deriving it from the request digest, but the helper does not treat the digest itself as an implicit operation ID.

The operation ID identifies the operation, not a source-content revision. Reusing the same operation ID retries or reconciles the original operation. Reusing it with different semantic content is `operation_conflict`. In particular, repeating a clone request after the source gains more turns does not create a newer clone when the same operation ID is reused. A fresh later clone requires a fresh operation ID.

Operation IDs are opaque ledger keys and are not native conversation UUIDs. Filesystem representations of journal entries must encode or hash these keys rather than using them blindly as filenames.

## Mode semantics

### Clone

Clone creates an independent destination copy. It mints a fresh destination cascade ID and trajectory ID. The source conversation DB, annotations, brain directory, summaries, and transcript mirrors remain unchanged.

Clone does not unconditionally detach child references. If active child/subagent/side-question references are present:

- `child_references=refuse` returns `child_references_present` before mutation;
- `child_references=detach` clears or detaches only documented active linkage fields listed in the protobuf map, emits `child_references_detached`, and does not migrate the child conversations.

### Move

Move transfers operational ownership. It preserves the original cascade ID and trajectory ID unless exact native evidence for a certified target proves otherwise. The destination is published and verified before source retirement.

After a completed operation, the same cascade ID must never be simultaneously active in both canonical CLI and Desktop conversation stores. Journal-owned intermediate states are recovery states, not supported final states.

Move retires the source conversation DB and annotation into operation-owned recovery storage after verified destination publication. Source brain artifacts are retained at their original paths when preserved history can contain absolute references to them, unless certified native evidence establishes another mechanism that keeps those references working. The operation emits `source_brain_retained` when this retention occurs.

## Child-reference policy

The effective child-reference policy is normalized before validation, journaling, and hashing.

| Value | Behavior |
| --- | --- |
| `refuse` | Default. If the selected top-level conversation has non-empty active child/subagent/side-question references, fail before mutation with `child_references_present`. |
| `detach` | Migrate only the selected top-level conversation. Clear documented active linkage fields, emit `child_references_detached`, and leave child conversations in their original surface. Historical textual mentions and opaque payload bytes are not rewritten. |

Explicit `clone + refuse` is valid and means “clone only if no child references are present.”

## Archived-conversation policy

The reviewed evidence does not establish a portable CLI representation for Desktop archive state. Migration v1 therefore treats archive activation as an explicit migration policy rather than a lossless state round-trip. For this protocol, a Desktop source is archived when its annotation pbtxt has `archived:true` (`ConversationAnnotations` field 4). A missing annotation or a present false/absent field is not archived, though missing or malformed annotation metadata can still fail separate compatibility/visibility validation. The effective policy is normalized before validation, journaling, and hashing.

| Value | Behavior |
| --- | --- |
| `refuse` | Default. An archived Desktop source fails before mutation with `archived_conversation`. |
| `activate` | Permits migration of an archived Desktop source and makes the destination visible/unarchived. Emits `archive_state_activated`. |

CLI→Desktop migration normally creates visible/unarchived Desktop annotation metadata because the reviewed evidence does not establish an archived CLI source state. This is not a claim that archive state round-trips losslessly.

## Thought-signature escape hatch

`strip_thought_signatures` defaults to `false` and must never be enabled implicitly for a normal same-account migration.

When enabled, populated signature fields are **replaced** with the exact sentinel bytes/string `skip_thought_signature_validator` only at the documented paths in [migration-protobuf-map.md](migration-protobuf-map.md). The action is not field deletion and is not writing an empty value. When `gen_metadata.data` changes, `gen_metadata.size` is updated consistently. All other payload bytes are preserved according to the raw-byte patching contract.

The result emits `thought_signatures_stripped` when replacement occurs and may emit `thought_signatures_detected` when signatures remain present in a default migration.

## Request digest

The helper independently computes the semantic request digest. The digest excludes `operation.id` and store locations. Store-scoped journals use the digest to detect conflicting reuse of an operation ID.

Hash a fixed sequence of UTF-8 tokens. For each token, append its UTF-8 byte length in unsigned base-10 ASCII with no leading zeros, a colon, then the token bytes. Concatenate the framed tokens and calculate SHA-256. Empty string encodes as `0:`.

Token order:

1. Literal `agy-migration:request:1`.
2. Direction.
3. Mode.
4. Source conversation ID.
5. Target title, or empty string.
6. Target project ID, or empty string.
7. Target workspace, or empty string.
8. Effective child-reference policy.
9. Effective archived-conversation policy.
10. `operation.strip_thought_signatures` as `1` or `0`.

Defaulted policy fields digest as their effective values, not as absent values. A different explicit override, mode, direction, or effective policy changes the digest.

## Result shape

See [the result schema](../schema/migration-result-v1.schema.json). Every response uses version `agy-migration:result:1` and includes a status, operation ID when one was syntactically available, warnings, and a machine-readable verification object. When no syntactically valid operation ID is available, `operation_id` is the empty string rather than omitting the field.

Statuses:

| Status | Meaning |
| --- | --- |
| `cloned` | Clone persisted and verified |
| `moved` | Move persisted, source retirement completed as required, and final verification passed |
| `already_exists` | A previously completed exactly matching operation was verified and returned |
| `planned` | Dry-run inspection completed without target writes |
| `error` | Structured failure with explicit persistence outcome |

Initial error codes:

- `invalid_request`
- `unsupported_version`
- `unsupported_target`
- `unsupported_schema`
- `not_found`
- `destination_conflict`
- `operation_conflict`
- `child_references_present`
- `archived_conversation`
- `target_busy`
- `verification_failed`
- `write_failed`
- `outcome_uncertain`

Initial warning codes:

- `child_references_detached`
- `archive_state_activated`
- `source_brain_retained`
- `thought_signatures_stripped`
- `thought_signatures_detected`
- `cli_reindex_required`
- `desktop_restart_required`
- `project_id_fallback`
- `transcript_mirror_incomplete`

Consumers must tolerate additive response fields and unknown warning codes. Errors include stable `code`, human-readable `message`, and persistence `outcome` (`not_started`, `committed`, or `uncertain`). Credentials, message bodies, and unrelated store contents do not belong in diagnostics.

## Verification boundary

Ordinary migration verification includes storage, metadata, annotation, artifact, duplicate-ID, and unrelated-data preservation checks. It does not start a native model turn.

The initial verification fields are `storage`, `metadata`, `artifacts`, and `native_resume`. The first three use `passed`, `failed`, or `not_run` according to what the invocation actually checked. `verification.native_resume` is always `not_run` in ordinary migration. Native CLI continuation, Desktop metadata reconciliation, and controlled-provider traffic are certification-only behavior governed by [migration-certification.md](migration-certification.md).
