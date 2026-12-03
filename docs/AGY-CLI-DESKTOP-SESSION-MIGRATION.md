# Bidirectional Antigravity CLI/Desktop session migration research

> **Status: research reference, not the normative implementation contract.**
> This is a repository-hosted copy of the local migration research document used
> to plan GitHub issue #16. It preserves reverse-engineered observations,
> artifact identities, schemas, pitfalls, and verification ideas. Where this
> document conflicts with the normative migration protocol, recovery, protobuf
> mapping, or certification contracts in this repository, those contract
> documents win.
>
> Sanitization note: user-specific home-directory paths were normalized to
> `/home/user`. Conversation, project, artifact, and evidence identifiers are
> retained as opaque historical identifiers because the analysis depends on
> their exact relationships. No credential values are included.

This technical specification consolidates everything discovered across local reverse-engineering, session migration, and recovery investigations for **Antigravity 2.0 Desktop** (`~/.gemini/antigravity`) and **Antigravity CLI (`agy`)** (`~/.gemini/antigravity-cli`). It is intended as an architectural and implementation reference for tooling that moves or clones conversations in both directions (`CLI → Desktop` and `Desktop → CLI`) safely and without running a live model turn.

---

## 1. Provenance & Tested Versions

Every protocol field, enum constant, database schema, and behavioral rule in this document was established directly from the following four local investigations and design specs:

1. **Desktop Session `70db9359-b66c-4f43-983c-2ceede7fa22d`** (*"Migrating Development Environment to Antigravity"*, `2026-11-16`, archived in `~/.gemini/antigravity/`)
   - Diagnosed why CLI session `6a1d76a0-c9c7-4f1e-92eb-442a6e5924b2` (imported via `session-migrate`, manifest `6a1d76a0-c9c7-4f1e-92eb-442a6e5924b2.json`, leaving `trajectory_metadata_blob` empty) and its `--project 92bff37b-ebc1-47df-808e-ff79143ca5fb`-bound `/fork` `e001e408-38d7-4eb9-9e94-010d3fd11eee` (`6,477` steps, `723`-byte `trajectory_metadata_blob`) remained invisible in Antigravity Desktop (**Google AI Developers thread `#191331`**).
   - Executed an end-to-end verified `CLI → Desktop` native clone producing `0dfa0f4b-424e-48fc-b014-f285d99073fe` (`trajectory_id`: `215b25ba-f827-4e1f-a386-8b6bf07d09e9`, `title: "LOS24 migrated"`, later renamed `"LineageOS 24 development"` and continued past `41,251` steps).

2. **Desktop Session `53da3f4d-7e73-4a87-bff9-80f42075f896`** (*"Export Conversation To Antigravity"*, `2026-11-16`, project `showagent` / `e71ca652-eb27-4e99-afc7-b49be71e1048`)
   - Reverse-engineered `agy` `1.5.9` Go/Cortex symbols and disassembly (`(*TrajectoryChatConverter).TrajectoryToChatMessages`, `GetLastChatStartMetadata`, `TrajectoryToChatMessagesToTokenLimitOrStepIndex`, `(*ServerBackend).localConversationDetail`, `trajectorystore.(*Manager).LoadUnsafe`, `(*AnnotationsManager).GetAnnotations`) and extracted protobuf descriptors (`extract_agy_schema.py`).
   - Established why `showagent` withheld `agy -p` (`stream-json`) import: `agy -p` forces a live model turn, can execute `write_to_file` without approval even under `--mode plan`, workspace `PreToolUse` hooks require mutating `.agents/`, and a tool-less custom `--agent` remains permanently bound on subsequent `--conversation` resumes via `CortexTrajectoryMetadata.static_config`.

3. **CLI Session `141e6e63-b081-416b-87d3-89a20f0fb769` & Recovery Archive `~/.local/share/antigravity-recovery/20261123-195000/KNOWLEDGE.md`** (`2026-11-23`)
   - Tested against **Antigravity Desktop `2.34.0`** (`/opt/Antigravity/resources/bin/language_server`, `/opt/Antigravity/resources/app.asar` SHA-256 `8934adef0622c9271c92eea950a71848764a66f7b10023ccbd82e54b959adb0e`) and **`agy` CLI `1.5.15`**.
   - Mapped shared OS keyring OAuth contention between long-running CLI processes and Desktop (`PID 373580`), ADC vs. OAuth fallback (`enableAdc: true`), `HTTP 400 INVALID_THOUGHT_SIGNATURE` (`Corrupted thought signature`) recovery across `steps` and `gen_metadata`, exact protobuf field numbers from extracted `descriptors.pb`, and isolated `--standalone` `language_server` verification.

4. **Compatibility & Write-Gate Architecture (`schema-compatibility.md`)**
   - Defines strict write-gate preconditions, structural fingerprinting (`table_xinfo`), unknown-field-preserving binary protobuf updates, WAL-safe SQLite backups, quiescence checks (`target_busy`), and multi-file recovery journaling.

> **Scope note:** All details below are validated against the observed builds (`agy` `1.5.9`/`1.5.15`, Desktop `2.34.0`). Upstream updates can alter table columns, protobuf fields, or reconciliation rules, so production tooling should bind writes to verified artifact/schema profiles.

---

## 2. Storage Architecture & Surface Comparison (`~/.gemini/`)

### Critical Clarification: Antigravity 2.0 Desktop vs. Legacy IDE
Unlike the standalone Antigravity IDE (VS Code fork, which uses encrypted protobuf storage), **Antigravity 2.0 Desktop** (Electron + `/opt/Antigravity/resources/bin/language_server`, root `~/.gemini/antigravity`) and **AGY CLI** (`agy`, single Go binary bundling Jetski/Cortex, root `~/.gemini/antigravity-cli`) use the **exact same unencrypted SQLite DDL and `exa.cortex_pb` / `exa.jetski_cortex_pb` / `gemini_coder` protobuf schemas**.

```mermaid
flowchart LR
    subgraph CFG["Shared User Config (~/.gemini/config/)"]
        PROJ["projects/<project_id>.json\n(Desktop UUIDs + default-cli-project.json)"]
    end

    subgraph CLI["AGY CLI Store (~/.gemini/antigravity-cli/)"]
        C_DB["conversations/<cascade_id>.db\n(trajectory_meta.source = 17)"]
        C_ANN["annotations/<cascade_id>.pbtxt"]
        C_BRN["brain/<cascade_id>/"]
        C_SUM["conversation_summaries.db\n(FTS5 + summaries)"]
        C_LOC["presence/<cascade_id>.lock"]
    end

    subgraph DESK["Antigravity 2.0 Desktop Store (~/.gemini/antigravity/)"]
        D_DB["conversations/<cascade_id>.db\n(trajectory_meta.source = 1)"]
        D_ANN["annotations/<cascade_id>.pbtxt"]
        D_BRN["brain/<cascade_id>/"]
        D_SUM["conversation_summaries.db\n(FTS5 + summaries)"]
        D_LOC["presence/<cascade_id>.lock"]
    end

    PROJ -. "project_id ref" .-> C_DB
    PROJ -. "project_id ref" .-> D_DB
    C_DB -. "Desktop LS scans on startup\n(hidden by Wma(source=17) filter)" .-> D_SUM
    D_DB -. "Startup reconcile_summaries.go" .-> D_SUM
    C_DB -. "Startup/resume index" .-> C_SUM
```

### Side-by-Side Storage Layout

| Component | Antigravity 2.0 Desktop | AGY CLI (`agy`) | Notes & Invariants |
| --- | --- | --- | --- |
| **App Data Root (`app_data_dir`)** | `~/.gemini/antigravity` (`"antigravity"`) | `~/.gemini/antigravity-cli` (`"antigravity-cli"`) | Passed via `--app_data_dir` and recorded in `conversation_summaries.app_data_dir`. |
| **Authoritative Conversation DB** | `conversations/<cascade_id>.db` (`0600`) | `conversations/<cascade_id>.db` (`0600`) | SQLite WAL mode while active (`-wal`, `-shm` sidecars). Contains all steps and metadata. |
| **Annotations File** | `annotations/<cascade_id>.pbtxt` (`0644`) | `annotations/<cascade_id>.pbtxt` (`0644`) | Single-line protobuf text-format `exa.jetski_cortex_pb.ConversationAnnotations`. |
| **Brain / Artifacts / Logs** | `brain/<cascade_id>/` (`0755`) | `brain/<cascade_id>/` (`0755`) | Contains `scratch/`, `.user_uploaded/`, artifacts, `.system_generated/steps/<N>/output.txt`, `.system_generated/logs/transcript.jsonl` & `transcript_full.jsonl`. |
| **Active Lock Files** | `presence/<cascade_id>.lock` (`0` B) | `presence/<cascade_id>.lock` (`0` B) | Presence/active lock indicator (`0`-byte file). |
| **Summary & Search Index** | `conversation_summaries.db` (WAL) + `agyhub_summaries_proto.pb` | `conversation_summaries.db` (WAL) + `agyhub_summaries_proto.pb` + `jetbox_summaries_proto.pb` | Shared index (`conversation_summaries`, `conversations_fts*`, `conversation_parents`, `search_schema_version`). |
| **Installation Identity** | `installation_id` (UUIDv4) | `installation_id` (distinct UUIDv4) | Separate per surface (`b036f111-...` vs `b08aafae-...` on this machine). |
| **Project Registry (Shared)** | `~/.gemini/config/projects/<uuid>.json` | `~/.gemini/config/projects/<uuid>.json` or `default-cli-project.json` | Shared across both surfaces. CLI falls back to `default-cli-project` when no Desktop project is bound. |
| **Runtime Logs & App State** | `~/.config/Antigravity/logs/language_server.log`, `~/.config/Antigravity/app_storage.json` | `~/.gemini/antigravity-cli/cli.log`, `~/.gemini/antigravity-cli/log/cli-*.log` | Desktop also maintains `antigravity_state.pbtxt`; CLI maintains `antigravity_state.pbtxt`, `jetski_state.pbtxt`, `history.jsonl`, `session-migrate/`. |

### Crucial Resume Invariant (`steps` vs. `transcript*.jsonl`)
`brain/<cascade_id>/.system_generated/logs/transcript.jsonl` and `transcript_full.jsonl` are **write-only display/audit mirrors**. Disassembly of `agy` (`(*TrajectoryChatConverter).TrajectoryToChatMessages` → `GetLastChatStartMetadata` + `TrajectoryToChatMessagesToTokenLimitOrStepIndex`) confirms that on session resume, Cortex reconstructs LLM context exclusively from `conversations/<cascade_id>.db` (`steps` table), never from `transcript*.jsonl`.

### Shared Project Registry Format (`~/.gemini/config/projects/`)
Desktop projects are stored as `<project_uuid>.json`:
```json
{
  "id": "92bff37b-ebc1-47df-808e-ff79143ca5fb",
  "name": "huawei-blanc-los24",
  "projectResources": {
    "resources": [
      {
        "gitFolder": {
          "folderUri": "file:///home/user/projects/huawei-blanc-los24",
          "defaultBranch": "main"
        }
      }
    ]
  },
  "permissionGrants": {
    "v2Migrated": true
  },
  "settings": {},
  "isWorkspaceOnly": false
}
```
When `agy` runs without a resolved or explicit `--project <uuid>`, it binds to `~/.gemini/config/projects/default-cli-project.json`:
```json
{
  "id": "default-cli-project",
  "name": "CLI Project",
  "projectResources": {}
}
```

---

## 3. Exact SQLite & Protobuf Schemas

### 3.1 Per-Conversation SQLite DDL (`conversations/<cascade_id>.db`)
Both Desktop and CLI per-conversation databases use the exact same 7-table schema:

```sql
CREATE TABLE trajectory_meta (
  trajectory_id text,
  cascade_id text,
  trajectory_type integer,
  source integer,
  PRIMARY KEY (trajectory_id)
);

CREATE TABLE steps (
  idx integer,
  step_type integer NOT NULL DEFAULT 0,
  status integer NOT NULL DEFAULT 0,
  has_subtrajectory numeric NOT NULL DEFAULT false,
  metadata blob,
  error_details blob,
  permissions blob,
  task_details blob,
  render_info blob,
  step_payload blob,
  step_format integer NOT NULL DEFAULT 0,
  PRIMARY KEY (idx)
);
CREATE INDEX idx_steps_status ON steps(status);
CREATE INDEX idx_steps_step_type ON steps(step_type);

CREATE TABLE gen_metadata (
  idx integer,
  data blob,
  size integer NOT NULL DEFAULT 0,
  PRIMARY KEY (idx)
);

CREATE TABLE executor_metadata (
  idx integer,
  data blob,
  PRIMARY KEY (idx)
);

CREATE TABLE parent_references (
  idx integer,
  data blob,
  PRIMARY KEY (idx)
);

CREATE TABLE trajectory_metadata_blob (
  id text DEFAULT "main",
  data blob,
  PRIMARY KEY (id)
);

CREATE TABLE battle_mode_infos (
  idx integer,
  data blob,
  PRIMARY KEY (idx)
);
```

**Key identity rule:** `trajectory_meta.trajectory_id` and `trajectory_meta.cascade_id` (= `conversation_id` = `.db` filename stem) are **two distinct UUIDv4s**. Always query `trajectory_meta` to resolve `trajectory_id ↔ cascade_id`.

### 3.2 Key Protobuf Enums (`exa.cortex_pb`)

Extracted directly from `descriptors.pb` (`/opt/Antigravity/resources/bin/language_server`):

- **`exa.cortex_pb.CortexTrajectorySource`** (`trajectory_meta.source` and `CascadeTrajectorySummary` field `20`):
  - `0` = `CORTEX_TRAJECTORY_SOURCE_UNSPECIFIED`
  - `1` = `CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT` (**Antigravity Desktop native**; serializes in `conversation_summaries.source` as `""`)
  - `12` = `CORTEX_TRAJECTORY_SOURCE_INTERACTIVE_CASCADE`
  - `13` = `CORTEX_TRAJECTORY_SOURCE_REPLAY`
  - `15` = `CORTEX_TRAJECTORY_SOURCE_SDK`
  - `16` = `CORTEX_TRAJECTORY_SOURCE_SUBAGENT` (delegated child subagent conversations)
  - `17` = `CORTEX_TRAJECTORY_SOURCE_CLI` (**AGY CLI native**; serializes in `CascadeTrajectorySummary` field `20` and Desktop `conversation_summaries.source` as `"CORTEX_TRAJECTORY_SOURCE_CLI"`)
  - `18` = `CORTEX_TRAJECTORY_SOURCE_JETBOX`
  - `19` = `CORTEX_TRAJECTORY_SOURCE_AGENT_API`
  - `20` = `CORTEX_TRAJECTORY_SOURCE_CIDER`
  - `21` = `CORTEX_TRAJECTORY_SOURCE_GEMINI_APP`
  - `22` = `CORTEX_TRAJECTORY_SOURCE_VSCODE`
  - `23` = `CORTEX_TRAJECTORY_SOURCE_VISUAL_STUDIO`
  - *(Other non-interactive sources: `2` `EXPLAIN_PROBLEM`, `3` `REFACTOR_FUNCTION`, `4` `EVAL`, `5` `EVAL_TASK`, `6` `ASYNC_PRR`, `7` `ASYNC_CF`, `8` `ASYNC_SL`, `9` `ASYNC_PRD`, `10` `ASYNC_CM`.)*

- **`exa.cortex_pb.CortexTrajectoryType`** (`trajectory_meta.trajectory_type` and `CascadeTrajectorySummary` field `22`):
  - `0` = `CORTEX_TRAJECTORY_TYPE_UNSPECIFIED`
  - `4` = `CORTEX_TRAJECTORY_TYPE_CASCADE` (**standard top-level interactive session in both CLI and Desktop**)
  - `17` = `CORTEX_TRAJECTORY_TYPE_INTERACTIVE_CASCADE`
  - `22` = `CORTEX_TRAJECTORY_TYPE_SIDE_QUESTION` (Desktop inline side-question threads)
  - *(Other types: `1` `USER_MAINLINE`, `2` `USER_GRANULAR`, `3` `SUPERCOMPLETE`, `6` `CHECKPOINT`, `11` `APPLIER`, `12` `TOOL_CALL_PROPOSAL`, `13` `TRAJECTORY_CHOICE`, `14` `LLM_JUDGE`, `16` `BRAIN_UPDATE`, `20` `BROWSER`, `21` `KNOWLEDGE_GENERATION`, `23` `COMMIT_MESSAGE_GENERATION`.)*

- **`exa.cortex_pb.CascadeRunStatus`**:
  - `0` = `CASCADE_RUN_STATUS_UNSPECIFIED`
  - `1` = `CASCADE_RUN_STATUS_IDLE`
  - `2` = `CASCADE_RUN_STATUS_RUNNING`
  - `3` = `CASCADE_RUN_STATUS_CANCELING`
  - `4` = `CASCADE_RUN_STATUS_BUSY`

### 3.3 `exa.cortex_pb.CortexTrajectoryMetadata` (`trajectory_metadata_blob` `WHERE id='main'`)

| Field # | Name | Protobuf Type | Role in Migration |
| --- | --- | --- | --- |
| `1` | `workspaces` | `repeated .exa.cortex_pb.CortexWorkspaceMetadata` | Workspace folder URI, git root URI, repo slug, remote URL, branch. |
| `2` | `created_at` | `.google.protobuf.Timestamp` | Session creation timestamp. |
| `3` | `initialization_state_id` | `string` | UUIDv4 for initialization state. |
| `4` | `agent_script` | `.exa.cortex_pb.AgentScriptItem` | Optional agent script spec. |
| `5` | `parent_conversation_id` | `string` | Parent UUIDv4 (populated on subagents). |
| `6` | `root_conversation_id` | `string` | **Equals `cascade_id` for top-level sessions.** Must be updated when cloning to a new `cascade_id`. |
| `7` | `workspace_uris` | `repeated string` | e.g. `"file:///home/user/projects/huawei-blanc-los24"`. |
| `8` | `subagent_spec` | `.exa.cortex_pb.SubagentSpec` | Subagent configuration if `source = 16`. |
| `10` | `static_config` | `.exa.cortex_pb.CustomAgentSpec` | Persists `--agent` binding across all future `--conversation` resumes. |
| `11` | `executable_spec` | `.exa.cortex_pb.ExecutableScriptSpec` | Executable spec if set. |
| `12` | `source_metadata` | `.exa.cortex_pb.SourceMetadata` | Source-specific metadata. |
| `15` | `mendel_experiment_ids` | `repeated int32` | Experiment IDs active at creation; preserve verbatim. |
| `16` | `is_battle_mode_fork` | `bool` | Battle mode fork marker. |
| `17` | `nesting_depth` | `int32` | `0` for top-level sessions. |
| `18` | `project_id` | `string` | Desktop project UUID (`~/.gemini/config/projects/<uuid>.json`), `"default-cli-project"`, or `""`. |
| `19` | `environment_id` | `string` | Execution environment ID if set. |
| `20` | `tags` | `repeated string` | Metadata creation tags. |
| `21` | `replacements` | `repeated .exa.cortex_pb.StringReplacement` | String replacements. |
| `22` | `battle_mode_metadata` | `.exa.cortex_pb.BattleModeMetadata` | Battle mode metadata. |
| `23` | `remote_control_details` | `.exa.codeium_common_pb.RemoteControlDetails` | Remote control session details. |
| `24` | `sensitivity_level` | `.exa.cortex_pb.SensitivityLevel` | Sensitivity enum. |

Observed sizes of `trajectory_metadata_blob` in live DBs: `660` bytes (`default-cli-project`, 1 workspace), `723` bytes (project-bound, 1 git workspace), `759`–`780` bytes (with extra workspace/repo fields), or `0` bytes (legacy `session-migrate` conversions).

### 3.4 `exa.jetski_cortex_pb.ConversationAnnotations` (`annotations/<cascade_id>.pbtxt`)

Stored as single-line protobuf text format (`pbtxt`), e.g.:
`title:"LOS24 migrated" last_user_view_time:{seconds:1794829525 nanos:208171584}`

| Field # | Name | Protobuf Type | Notes |
| --- | --- | --- | --- |
| `1` | `title` | `string` | **Must be non-empty for Desktop sidebar/reconciliation.** |
| `3` | `tags` | `repeated string` | User tags. |
| `4` | `archived` | `bool` | `archived:true` hides from default lists (`includeArchived: false`). |
| `5` | `archival_status_timestamp` | `.google.protobuf.Timestamp` | Time archived/unarchived. |
| `6` | `starred` | `bool` | Starred state. |
| `7` | `last_user_view_time` | `.google.protobuf.Timestamp` | Last view timestamp (system Unix seconds + nanos). |
| `8` | `marked_as_unread` | `bool` | Unread badge. |
| `9` | `group_id` | `string` | Legacy group ID. |
| `10` | `group_index` | `int32` | Group ordering. |
| `11` | `group_description` | `string` | Group description. |
| `12` | `pinned` | `bool` | Pinned state. |
| `13` | `cls` | `int64` | Internal field. |
| `14` | `active_profile` | `string` | Active agent profile. |
| `15` | `conversation_group_id` | `string` | Conversation group ID. |
| `16` | `sensitivity_level` | `.exa.cortex_pb.SensitivityLevel` | Sensitivity enum. |
| `17` | `side_question_cascade_ids` | `repeated string` | Desktop-only child side-question UUIDs (`trajectory_type = 22`). |
| `18` | `side_question_titles` | `map<string, string>` | Desktop-only side-question titles. |
| `19` | `permission_preset` | `.exa.codeium_common_pb.AgentPermissionPreset` | Permission preset. |
| `20` | `coordinator` | `.exa.jetski_cortex_pb.CoordinatorSettings` | Coordinator state. |
| `21` | `plan_execute` | `bool` | Plan/execute mode flag (observed in both CLI & Desktop `.pbtxt`). |
| `22` | `cli_settings` | `.exa.codeium_common_pb.CliSettings` | CLI-specific annotation settings. |

### 3.5 `conversation_summaries.db` & `exa.jetski_cortex_pb.CascadeTrajectorySummary`

Tables in `conversation_summaries.db` (WAL mode):
- `conversation_summaries` (21 columns):
  `conversation_id`, `title`, `preview`, `step_count`, `last_modified_time`, `workspace_uris`, `status`, `source`, `project_id`, `agent_name`, `parent_conversation_id`, `nesting_depth`, `battle_id`, `winning_conversation_id`, `not_fully_idle`, `killed`, `last_user_input_time`, `last_user_input_step_index`, `app_data_dir`, `raw_summary`, `group_id`.
- `conversations_fts` (+ FTS5 shadow tables `conversations_fts_data`, `_idx`, `_content`, `_docsize`, `_config`).
- `conversation_parents` (`conversation_id`, `parent_id`).
- `search_schema_version` (`version`).

`raw_summary` holds serialized `exa.jetski_cortex_pb.CascadeTrajectorySummary`, where field `20` encodes `source` (`CortexTrajectorySource`). Notably, when `trajectory_meta.source == 1` (`CASCADE_CLIENT`), `CascadeTrajectorySummary.source` is omitted/`UNSPECIFIED` and the SQL `source` column is `""`; when `trajectory_meta.source == 17` (`CLI`), Desktop's indexer records `source = "CORTEX_TRAJECTORY_SOURCE_CLI"` and `CascadeTrajectorySummary` field `20 = 0x11` (`17`).

---

## 4. Why CLI and Desktop Cannot See Each Other Out of the Box

Four distinct mechanisms prevent cross-surface visibility (verified against Google AI Developers bug **`#191331`** and local databases):

1. **Separate `conversations/` Directories & CLI `app_data_dir` Filtering**
   - `agy` CLI stores and opens `.db` files strictly under `~/.gemini/antigravity-cli/conversations/` (`trajectorystore.(*Manager).LoadUnsafe`).
   - Even when `~/.gemini/antigravity-cli/conversation_summaries.db` contains rows with `app_data_dir = 'antigravity'` (observed for `70db9359`, `53da3f4d`, and `0dfa0f4b`, all with `raw_summary = NULL` in CLI's index), `agy`'s `/resume` picker and `ConversationService/ListConversations` omit them from active CLI listings, and `agy --conversation <desktop_id>` fails to find a DB in `~/.gemini/antigravity-cli/conversations/`.

2. **Desktop's `Wma(source)` Filter in Electron `main.js` (Bug `#191331`)**
   - Antigravity Desktop's `language_server` actually scans `~/.gemini/antigravity-cli/conversations/*.db` into `~/.gemini/antigravity/conversation_summaries.db` (making CLI sessions searchable via Desktop `Ctrl+K` global search and `@conversation:` FTS5 lookups).
   - **However**, CLI DBs have `trajectory_meta.source = 17` (`CORTEX_TRAJECTORY_SOURCE_CLI`), and Desktop Electron's `Wma(source)` filter in `main.js` drops `source = 17` into hidden `externalSummaries`, preventing them from appearing in the Desktop sidebar or `/history` view.

3. **Project Binding Mismatch (`project_id` & `workspaces`)**
   - Starting `agy` normally without `--project <uuid>` binds the session to `project_id = "default-cli-project"` (and external importers like `session-migrate` left `trajectory_metadata_blob` at `0` bytes, producing `project_id = ""`, `workspace_uris = ""`).
   - Desktop's project sidebar filters conversations by the active Desktop project UUID (`~/.gemini/config/projects/<uuid>.json`). Even launching `agy --project <desktop_uuid>` and running `/fork <desktop_uuid>` only populates `trajectory_metadata_blob` — `agy` still writes the DB to `~/.gemini/antigravity-cli/conversations/` with `source = 17`, so Desktop still hides it.

4. **Startup-Only Reconciliation, Empty-Title Drops, & LS Shutdown Wipe**
   - A running Desktop `language_server` runs `reconcile_summaries.go` **only on startup**; it does **not** hot-index `.db` files dropped into `~/.gemini/antigravity/conversations/` while running.
   - `reconcile_summaries.go` drops trajectories whose `annotations/<id>.pbtxt` lacks a non-empty `title`.
   - On Desktop `language_server` shutdown, flushing in-memory summaries overwrites `conversation_summaries.db`, wiping unmapped CLI summary rows (`#191331`).
   - Separately, `archived: true` in `annotations/<id>.pbtxt` hides sessions from default sidebar lists and `ListConversations` (`includeArchived: false`).

---

## 5. Bidirectional Migration Design (`CLI ↔ Desktop`)

### 5.1 Critical Design Choice: **Clone Mode** vs. **True Move Mode**

> **NEVER keep the same `cascade_id` in both `~/.gemini/antigravity/conversations/` and `~/.gemini/antigravity-cli/conversations/` simultaneously.**
>
> Desktop's `language_server` scans **both** directories into a single `conversation_summaries` table keyed by `PRIMARY KEY (conversation_id)`. Keeping `<id>.db` in both directories creates a primary-key collision where the `source = 17` CLI copy or shutdown flush can clobber or hide the `source = 1` Desktop row.

A bidirectional tool must therefore expose two explicit modes:

| Mode | Identity (`cascade_id`, `trajectory_id`) | Source Store After Operation | Use Case |
| --- | --- | --- | --- |
| **Clone / Copy** | Mint fresh lowercase UUIDv4s (`new_cascade_id`, `new_trajectory_id`), rewrite `trajectory_meta` + `CortexTrajectoryMetadata.root_conversation_id` (field `6`), clear `parent_references`. | Original `<src_id>.db` stays untouched in source `conversations/`. | Safe snapshot/branch to continue independently on the other surface. |
| **True Move** | Preserve existing `cascade_id` and `trajectory_id` (keeps `agy --conversation <id>`, `conversation://<id>` links, and `brain/<id>` references stable). | Source `<src_id>.db*` is **moved out** of `<src_root>/conversations/` into an external rollback journal after target verification passes. | Relocating the active canonical thread between CLI and Desktop without ID drift or PK collisions. |

### 5.2 Direction A: `AGY CLI → Antigravity Desktop` (Verified End-to-End)

1. **Pre-Flight & Quiescence Check**
   - Verify no `agy` process is actively running a turn (`CASCADE_RUN_STATUS_RUNNING`) or holding open write handles on `~/.gemini/antigravity-cli/conversations/<src_id>.db*` or `presence/<src_id>.lock`.
   - For **Clone**, SQLite's online backup API (`file:...?mode=ro`) can snapshot an idle WAL DB safely without stopping `agy`; for **True Move**, refuse (`target_busy`) if `agy` still holds the session open.

2. **Resolve Desktop `project_id` & `workspaces`**
   - Parse `CortexTrajectoryMetadata` from `trajectory_metadata_blob WHERE id='main'`.
   - Extract `workspace_uris` (field `7`) / `workspaces` (field `1`), or accept an explicit workspace override.
   - Scan `~/.gemini/config/projects/*.json` (excluding `default-cli-project.json`) for a `projectResources.resources[].gitFolder.folderUri` matching the normalized workspace URI (`file:///...`, stripping trailing `/` differences).
   - If `project_id` (field `18`) is `""` or `"default-cli-project"`, set it to the matched Desktop `<uuid>` (or register a new `<uuid>.json` project entry if the workspace has never been opened in Desktop).
   - If `trajectory_metadata_blob` is `0` bytes (e.g., legacy `session-migrate` output), construct a minimal valid `CortexTrajectoryMetadata` containing `workspaces` (`1`), `created_at` (`2`), `initialization_state_id` (`3`), `root_conversation_id` (`6`), `workspace_uris` (`7`), and `project_id` (`18`).

3. **Prepare Desktop `brain/` and `annotations/` BEFORE Placing `.db`**
   - Create `~/.gemini/antigravity/brain/<dst_id>/` (`0755`) with `scratch/` and `.user_uploaded/` (`0755`), copying artifacts, `scratch/`, `.user_uploaded/`, and `.system_generated/` from `~/.gemini/antigravity-cli/brain/<src_id>/`.
   - Read source `~/.gemini/antigravity-cli/annotations/<src_id>.pbtxt` (if present):
     - Ensure **`title` is non-empty** (fall back to `conversation_summaries.title`, `preview`, or a deterministic fallback title — never write an empty `title`).
     - Ensure `archived: false` unless explicitly preserving archival.
     - Preserve `plan_execute`, `starred`, `pinned`, `tags`, `marked_as_unread`; update `last_user_view_time:{seconds:<unix_s> nanos:<ns>}`; drop CLI-only `cli_settings` if desired.
   - Write `~/.gemini/antigravity/annotations/<dst_id>.pbtxt` (`0644`) **before** publishing the `.db`.

4. **Stage & Transform SQLite DB**
   - Open source DB read-only via `file:...?mode=ro` (never `immutable=1`) and copy via SQLite's online backup API (`src.backup(dst)`) into a staging path **outside** `conversations/` on the same filesystem (e.g., `~/.gemini/antigravity/.tmp-<dst_id>.db`), preventing directory watchers from reading a partial file.
   - Update `trajectory_meta`: set `trajectory_type = 4`, **`source = 1`** (`CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT`), and (`new_trajectory_id`, `new_cascade_id`) in Clone mode.
   - Update `trajectory_metadata_blob` (`WHERE id='main'`) using **unknown-field-preserving binary protobuf mutation**:
     - Set field `18` (`project_id`) to the Desktop `<uuid>`.
     - Set field `6` (`root_conversation_id`) to `<dst_id>`.
     - Preserve `mendel_experiment_ids` (`15`), `created_at` (`2`), `source_metadata` (`12`), and all unknown fields.
   - In Clone mode (or if parent is absent in Desktop), `DELETE FROM parent_references`.
   - Commit, run `PRAGMA journal_mode=DELETE` (removing `-wal`/`-shm`), verify `PRAGMA integrity_check == 'ok'`, close, remove any `.tmp-*-wal`/`-shm`/`-journal`, `chmod 0600`, and atomically `os.replace` into `~/.gemini/antigravity/conversations/<dst_id>.db`.

5. **Post-Publish & Desktop Reload**
   - **Do NOT write directly to `~/.gemini/antigravity/conversation_summaries.db`** while Desktop is running (Desktop's in-memory state will overwrite it on shutdown).
   - In **True Move** mode: move `~/.gemini/antigravity-cli/conversations/<src_id>.db*` (and clean `presence/<src_id>.lock` / source `annotations/<src_id>.pbtxt`) into the operation's backup/journal directory.
   - Restart Antigravity Desktop completely (close all windows and tray icon so `language_server` restarts). On startup, `reconcile_summaries.go` scans `~/.gemini/antigravity/conversations/<dst_id>.db` + `annotations/<dst_id>.pbtxt`, sees `source = 1` and a non-empty `title`, populates `conversation_summaries.db` + `conversations_fts`, and surfaces the session in the Desktop project sidebar (persisting across future restarts/shutdowns).

### 5.3 Direction B: `Antigravity Desktop → AGY CLI`

1. **Pre-Flight & Quiescence Check**
   - Ensure the Desktop session is idle (`CASCADE_RUN_STATUS_IDLE`).
   - While Desktop `language_server` is running, active DBs stay in WAL mode (`.db-wal`, `.db-shm`). For **Clone**, `file:...?mode=ro` + SQLite online `backup()` safely captures committed WAL frames. For **True Move**, require Desktop quiescence (stop Antigravity Desktop or ensure LS has released the DB) so `language_server` does not hold open file descriptors or resurrect stale state into `conversation_summaries.db` on shutdown.

2. **Prepare CLI `brain/` and `annotations/`**
   - Copy `~/.gemini/antigravity/brain/<src_id>/` → `~/.gemini/antigravity-cli/brain/<dst_id>/` (`0755`, ensuring `scratch/` and `.user_uploaded/` exist).
   - Transform `~/.gemini/antigravity/annotations/<src_id>.pbtxt` → `~/.gemini/antigravity-cli/annotations/<dst_id>.pbtxt` (`0644`):
     - Ensure `archived: false` unless archival is intended (archived threads such as `70db9359` are hidden from default CLI listings).
     - Strip Desktop-only `side_question_cascade_ids` (field `17`) and `side_question_titles` (field `18`) unless those child `trajectory_type = 22` DBs are also migrated.
     - Preserve `title`, `plan_execute`, `starred`, `pinned`, `tags`, `last_user_view_time`.

3. **Stage & Transform SQLite DB**
   - Online backup from Desktop `<src_id>.db` into `~/.gemini/antigravity-cli/.tmp-<dst_id>.db`.
   - Update `trajectory_meta`: set `trajectory_type = 4`, **`source = 17`** (`CORTEX_TRAJECTORY_SOURCE_CLI`), and (`new_trajectory_id`, `new_cascade_id`) in Clone mode.
   - Update `trajectory_metadata_blob` (`WHERE id='main'`) preserving unknown fields:
     - Set field `6` (`root_conversation_id`) to `<dst_id>`.
     - **`project_id` handling (`18`):** `agy` CLI natively accepts **both** `"default-cli-project"` and Desktop project UUIDs (verified live: CLI sessions `7dc65024` and `15d22df8` run with `project_id = "92bff37b-ebc1-47df-808e-ff79143ca5fb"` and appear in `ConversationService/ListConversations`). Preserving the Desktop `project_id` UUID enables lossless `Desktop → CLI → Desktop` round-tripping; only fall back to `"default-cli-project"` when no Desktop project matches.
   - Clear `parent_references` in Clone mode.
   - Set `PRAGMA journal_mode=DELETE`, verify `PRAGMA integrity_check == 'ok'`, `chmod 0600`, and atomically `os.replace` to `~/.gemini/antigravity-cli/conversations/<dst_id>.db`.

4. **CLI Discovery & Resumption Behavior**
   - **Direct resume (`agy --conversation <dst_id>`)**: Proven via `(*ServerBackend).localConversationDetail` → `trajectorystore.(*Manager).LoadUnsafe` and `session-migrate` (`6a1d76a0`): `agy --conversation <dst_id>` opens `~/.gemini/antigravity-cli/conversations/<dst_id>.db` directly even if `conversation_summaries.db` has no row yet.
   - **Interactive `/resume` & `ConversationService/ListConversations`**: Populated from `~/.gemini/antigravity-cli/conversation_summaries.db` (`app_data_dir = 'antigravity-cli'`). Verify in isolated profile tests whether launching a fresh `agy` process reconciles newly added CLI `.db` files on startup automatically or requires opening once / triggering reconciliation via `ConversationService`.

---

## 6. Subtle Pitfalls, Edge Cases & Operational Safeguards

### 6.1 Hardcoded `brain/<old_id>/` Paths Inside Historical Steps
Previous `run_command` truncation notices (`.system_generated/steps/<N>/output.txt`) and `file://` artifact links stored inside `steps.step_payload` contain literal `~/.gemini/antigravity/brain/<src_id>/...` or `~/.gemini/antigravity-cli/brain/<src_id>/...` paths.
- **Do NOT blindly string-replace paths inside `steps.step_payload`**: rewriting strings inside serialized step protobufs alters lengths and risks corrupting metadata/history.
- **Safe handling:** Always copy `brain/<src_id>/` to `<target_root>/brain/<dst_id>/` for new turns; in **True Move** mode, optionally leave a symlink `<source_root>/brain/<src_id> → <target_root>/brain/<dst_id>` (or retain read-only historical `.system_generated` files at `<source_root>/brain/<src_id>`) so clicking or reading historical step-output paths from earlier turns continues to resolve.

### 6.2 Subagents (`source = 16`) & Desktop Side-Questions (`trajectory_type = 22`)
- Delegated subagents have `trajectory_meta.source = 16` (`CORTEX_TRAJECTORY_SOURCE_SUBAGENT`), `CortexTrajectoryMetadata.parent_conversation_id` set, and entries in `conversation_parents` inside `conversation_summaries.db`.
- Desktop side-questions are stored as separate `.db` files with `trajectory_type = 22` referenced by `side_question_cascade_ids` / `side_question_titles` in the parent's `.pbtxt`.
- **Policy:** In **Clone** mode, omit child trajectories and clear `parent_references` / `side_question_*` so the clone never references missing DBs. In **True Move** mode, explicitly decide whether to co-migrate child `<child_id>.db` + `brain/<child_id>/` alongside the parent or detach them cleanly.

### 6.3 Unknown Protobuf Fields & `gen_metadata.size`
- Never round-trip protobuf blobs through JSON or regenerate messages from a partial struct definition: `CortexTrajectoryMetadata` (`mendel_experiment_ids`, `source_metadata`, future tags) and `.gemini_coder.Step` contain fields that vary across Antigravity builds.
- Use wire-level tag editing or up-to-date `descriptors.pb` preserving unknown fields (`UnknownFields`).
- Whenever `gen_metadata.data` is modified, update `gen_metadata.size` to match the new byte length of `data`.

### 6.4 Shared Keyring Auth Contention & `INVALID_THOUGHT_SIGNATURE` (`HTTP 400`)
- Desktop and `agy` CLI share the **same OS keyring OAuth credential slot** (`141e6e63`). A long-running `agy` process refreshes OAuth every 60 minutes and can silently overwrite Desktop's auth (or vice versa) when one surface uses consumer Google OAuth and the other uses GCP/ADC (`enableAdc: true`).
- Resuming a session created under one account/billing context under a different account can fail with `HTTP 400 INVALID_THOUGHT_SIGNATURE` (`Corrupted thought signature`).
- **Recovery escape hatch (optional `--strip-thought-signatures` flag ONLY — never enable by default on normal same-account moves):**
  Replace populated reasoning-signature bytes with `b"skip_thought_signature_validator"` across:
  1. `.exa.cortex_pb.CortexStepPlannerResponse.thinking_signature` (field `14`) in `steps.step_payload`
  2. `.exa.codeium_common_pb.ChatToolCall.thinking_signature` (field `7`) and `thought_signature` (field `6`) in **both** `steps.step_payload` **and** `steps.metadata`
  3. `.exa.chat_pb.ChatMessagePrompt.thinking_signature` (field `20`) in `steps.step_payload` and `gen_metadata.data` (updating `gen_metadata.size`)

### 6.5 Live Alternative Without Moving Files (`/remote-control`)
If a CLI session is **currently running** and the user only wants to inspect or drive it from a graphical interface temporarily without interrupting the terminal process or touching `.db` stores:
- Run `/remote-control on` inside the active `agy` prompt (or `agy remote-control start` in another shell) to connect the live CLI process to the Antigravity web UI (`https://antigravity.google.com`).

### 6.6 Write-Gate Checklist & Isolated Native Verification Harness
Following `schema-compatibility.md`, certify any new build or adapter before enabling writes against live `~/.gemini/`:

1. **Pre-Write Compatibility Gate**
   - Pin exact tested binary digests (`/opt/Antigravity/resources/bin/language_server`, `/opt/Antigravity/resources/app.asar`, and the effective `agy` binary) and inspect destination schema via `PRAGMA table_xinfo(...)` (not `schema_version`). Refuse unknown layouts with `unsupported_target`.
   - Maintain a multi-file operation journal (`not_started` / `committed` / `uncertain`) and SQLite online backups (`src.backup(dst)`) so interrupted moves can recover without clobbering newer conversation turns.
2. **Isolated Desktop Engine Test (`language_server --standalone`)**
   - Stage a synthetic or migrated profile in a temp directory (`--gemini_dir <tmp>` + `--app_data_dir antigravity`), start `/opt/Antigravity/resources/bin/language_server --standalone --gemini_dir <tmp> --app_data_dir antigravity` with `ANTIGRAVITY_SERVER_CSRF_TOKEN` set, and query loopback HTTP (`/exa.language_server_pb.LanguageServerService/` with header `x-codeium-csrf-token`):
     - `GetAuthStatus`
     - `GetConversationMetadata` (verify `cascade_id`, `step_count`, `project_id`, `title`)
     - Optional continuation test via `SendUserCascadeMessage` with `cascadeConfig.plannerConfig.toolConfig.forceDisableToolCalling = true` (omit `--headless` when testing authenticated continuation, as `--headless` switches token storage and causes `MODEL_PLACEHOLDER_M535`).
3. **Isolated CLI Engine Test (`agy`)**
   - Run `agy` in an isolated `HOME` / `--gemini_dir` pointing to the staged `antigravity-cli/` store and verify both `agy --conversation <id>` loading and `ConversationService/ListConversations` + `GetConversation` (`includeArchived: false` and `true`).