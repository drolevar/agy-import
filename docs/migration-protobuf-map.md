# Migration protobuf field-path map v0

**Status: initial reviewed contract draft for GitHub issue #16; not yet certified transformation evidence.** This document is the versioned schema-guided map required before transformation code. It is derived from the repository-hosted research reference and the extracted protobuf descriptors available to the investigation. Transformation implementation must not exceed this map. Paths marked uncertain or unsupported are refusal cases until native fixture evidence justifies a precise rule.

Map versioning: this is `migration-protobuf-map/v0`. Any semantic change to a transformation or preservation rule requires a new map version, migration-protocol compatibility review, and fresh certification evidence.

## Evidence boundary for v0

This section records the bounded evidence assessment for the current draft. The repository-hosted research reference reports reverse-engineered symbols and extracted protobuf descriptors from the investigated AGY/Desktop builds, observed live database contents, and one narrated end-to-end CLI-to-Desktop clone experiment. That research supplies the field names, numbers, and migration hypotheses used here. However, this repository milestone does not commit the machine-checkable descriptor set, representative native protobuf fixture blobs, or before/after native fixture hashes needed to validate every mapped transformation independently.

| Evidence class | v0 status |
| --- | --- |
| `CortexTrajectoryMetadata`, annotations, enums, and documented field numbers | Supported by the research narrative and reported extracted descriptors; not independently reproducible from a descriptor artifact committed in this repository. |
| Basic clone identity changes to conversation, trajectory, project, and workspace metadata | Consistent with the narrated CLI-to-Desktop experiment; not yet validated by a committed representative native fixture corpus. |
| `SourceTrajectoryStepInfo` and other active identity-linkage rewrites | Schema-guided draft rules only. They must be certified with native fixtures before production transformation relies on them. |
| Recursive step and subtrajectory handling | Detection/refusal boundary only; nested active content is not certified for migration or detachment. |
| `steps.step_payload → ChatMessagePrompt` | Unsupported in v0 because no complete schema path is established. |
| Render/agent payload paths embedding conversation IDs | Unsupported unless native fixture evidence establishes the complete path. |
| Unknown fields and unmapped payloads | Preserve exactly; absence of evidence is not permission to rewrite. |

Accordingly, v0 is a constraint and refusal contract, not transformation certification. Implementation may use it to limit scope and preserve bytes, but must not represent any active-link rewrite as production-certified solely because it appears here. Native fixtures must validate the exact target build, complete schema path, and resulting native behavior before production use. Newly evidenced transformations or detach rules require a reviewed newer map version; certifying unchanged v0 semantics does not itself change the map version.

The v0 refusal boundary therefore includes: unsupported or malformed recursive structures, embedded subtrajectories without a certified detach rule, active parent/child references without precise documented detach behavior, unproven `ChatMessagePrompt` paths, unproven render/agent reference paths, and every transformation outside the mapped fields.

## Raw-byte preservation rule

The migration transformer must use a raw protobuf wire patching layer:

- parse field boundaries while retaining exact raw encoded byte slices;
- copy untouched encoded fields byte-for-byte;
- modify only fields explicitly mapped here;
- when a nested length-delimited field changes, reassemble only the parent chain required to reach it;
- preserve unknown fields, unknown field ordering, and noncanonical-but-valid encodings of untouched fields;
- never infer embedded-message type from wire type alone;
- never apply blanket UUID/path string replacement across serialized payloads.

A whole-message decode/re-encode is not sufficient evidence of preservation. Tests must include unknown fields and noncanonical varints and compare untouched regions byte-for-byte.

Length-delimited wire values can represent strings, bytes, embedded messages, or packed fields. The transformer may recurse only where this map names the embedded message type.

## Identity and metadata transformations

| Database blob | Message type and nested field path | Rule |
| --- | --- | --- |
| `trajectory_metadata_blob.data` | `exa.cortex_pb.CortexTrajectoryMetadata` | Transform only mapped fields below. Preserve all unmapped and unknown fields. |
| `trajectory_metadata_blob.data` | `CortexTrajectoryMetadata.root_conversation_id` field 6 | Clone: set to the fresh destination cascade ID when present. Move: preserve the retained conversation identity. |
| `trajectory_metadata_blob.data` | `CortexTrajectoryMetadata.project_id` field 18 | Rewrite only according to explicit project-resolution rules. |
| `trajectory_metadata_blob.data` | `CortexTrajectoryMetadata.workspace_uris` field 7 | Rewrite only when the request supplies an explicit workspace override; otherwise preserve. |
| `trajectory_metadata_blob.data` | `CortexTrajectoryMetadata.workspaces` field 1 → `CortexWorkspaceMetadata.workspace_folder_absolute_uri` field 1 | Rewrite only when the request supplies an explicit workspace override; otherwise preserve. |
| `trajectory_metadata_blob.data` | `CortexTrajectoryMetadata.parent_conversation_id` field 5 | Active parent linkage. Its presence is child-reference evidence. Detach behavior requires a precise rule before implementation; absent that rule, refuse. |
| `steps.metadata` | `exa.cortex_pb.CortexStepMetadata.source_trajectory_step_info` field 20 → `SourceTrajectoryStepInfo.trajectory_id` field 1 | Treat as active identity linkage. Clone: remap to the fresh destination trajectory ID when present. Move: preserve. |
| `steps.metadata` | `CortexStepMetadata.source_trajectory_step_info` field 20 → `SourceTrajectoryStepInfo.cascade_id` field 4 | Treat as active identity linkage. Clone: remap to the fresh destination cascade ID when present. Move: preserve. |
| `steps.metadata` | `CortexStepMetadata.source_trajectory_step_info` field 20 → `SourceTrajectoryStepInfo.step_index` field 2 and `metadata_index` field 3 | Preserve. |
| `steps.metadata` | `CortexStepMetadata.execution_id` field 12 | Preserve. Current evidence does not establish it as a cross-conversation identity collision. |
| `steps.step_payload` | `gemini_coder.Step.metadata` field 5 → `CortexStepMetadata...` | Apply the same `CortexStepMetadata` rules as the `steps.metadata` column. |
| `steps.step_payload` | `gemini_coder.Step.subtrajectory` field 6 → `gemini_coder.Trajectory` | Nested active trajectory content. Presence is child-reference evidence. Initial implementation must refuse unless a certified detach rule is added. |
| `steps.step_payload` | `gemini_coder.Step.generic_step` field 159 → `gemini_coder.Step` | Recursive step wrapper. Apply this map recursively if present; malformed recursive structure is unsupported. |

## Thought-signature transformation

Default behavior is exact preservation. `strip_thought_signatures=true` does not delete fields and does not write empty values. For each populated mapped field, replace the value with the exact sentinel:

- bytes field: `b"skip_thought_signature_validator"`
- string field: `"skip_thought_signature_validator"`

When a mapped change alters `gen_metadata.data`, update the corresponding `gen_metadata.size` column to the new byte length of `data`.

| Database blob | Message type and nested field path | Default | Strip action |
| --- | --- | --- | --- |
| `steps.step_payload` | `gemini_coder.Step.planner_response` field 20 → `exa.cortex_pb.CortexStepPlannerResponse.thinking_signature` field 14 | Preserve | Replace populated bytes with sentinel bytes |
| `steps.step_payload` | `Step.planner_response` field 20 → `CortexStepPlannerResponse.tool_calls` field 7 → `exa.codeium_common_pb.ChatToolCall.thought_signature` field 6 | Preserve | Replace populated string with sentinel string |
| `steps.step_payload` | `Step.planner_response` field 20 → `CortexStepPlannerResponse.tool_calls` field 7 → `ChatToolCall.thinking_signature` field 7 | Preserve | Replace populated bytes with sentinel bytes |
| `steps.metadata` | `CortexStepMetadata.tool_call` field 4 → `ChatToolCall.thought_signature` field 6 | Preserve | Replace populated string with sentinel string |
| `steps.metadata` | `CortexStepMetadata.tool_call` field 4 → `ChatToolCall.thinking_signature` field 7 | Preserve | Replace populated bytes with sentinel bytes |
| `steps.metadata` | `CortexStepMetadata.tool_call_choices` field 16 → `ChatToolCall.thought_signature` field 6 | Preserve | Replace populated string with sentinel string |
| `steps.metadata` | `CortexStepMetadata.tool_call_choices` field 16 → `ChatToolCall.thinking_signature` field 7 | Preserve | Replace populated bytes with sentinel bytes |
| `steps.metadata` | `CortexStepMetadata.modified_tool_call` field 29 → `ChatToolCall.thought_signature` field 6 | Preserve | Replace populated string with sentinel string |
| `steps.metadata` | `CortexStepMetadata.modified_tool_call` field 29 → `ChatToolCall.thinking_signature` field 7 | Preserve | Replace populated bytes with sentinel bytes |
| `steps.step_payload` | `gemini_coder.Step.metadata` field 5 → the same `CortexStepMetadata` tool-call paths above | Preserve | Same replacement action as `steps.metadata` |
| `gen_metadata.data` | `exa.cortex_pb.CortexStepGeneratorMetadata.chat_model` field 1 → `exa.cortex_pb.ChatModelMetadata.message_prompts` field 2 → `exa.chat_pb.ChatMessagePrompt.thinking_signature` field 20 | Preserve | Replace populated bytes with sentinel bytes; update row `size` |
| `gen_metadata.data` | `CortexStepGeneratorMetadata.chat_model` field 1 → `ChatModelMetadata.message_prompts` field 2 → `ChatMessagePrompt.tool_calls` field 6 → `ChatToolCall.thought_signature` field 6 | Preserve | Replace populated string with sentinel string; update row `size` |
| `gen_metadata.data` | `CortexStepGeneratorMetadata.chat_model` field 1 → `ChatModelMetadata.message_prompts` field 2 → `ChatMessagePrompt.tool_calls` field 6 → `ChatToolCall.thinking_signature` field 7 | Preserve | Replace populated bytes with sentinel bytes; update row `size` |

The research reference also mentions `ChatMessagePrompt.thinking_signature` in `steps.step_payload`. Current descriptor evidence has not established a complete schema path from `gemini_coder.Step` to `ChatMessagePrompt` other than nested or opaque structures not yet justified by native fixtures. That path is therefore **unsupported** in v0. If a native fixture establishes a complete path, add it in a new map version before implementing it.

## Child-reference detection map

The first migration implementation supports top-level conversations only. Detection must inspect at least the following active linkage locations:

| Location | Evidence |
| --- | --- |
| `parent_references` table rows | Parent/child references requiring policy handling |
| `trajectory_metadata_blob.data` → `CortexTrajectoryMetadata.parent_conversation_id` field 5 | Parent linkage |
| `annotations/<cascade_id>.pbtxt` → `side_question_cascade_ids` field 17 | Desktop side-question linkage |
| `annotations/<cascade_id>.pbtxt` → `side_question_titles` field 18 | Desktop side-question metadata |
| `steps.step_payload` → `gemini_coder.Step.invoke_subagent` field 143 → `exa.cortex_pb.CortexStepInvokeSubagent.conversation_id` field 5 | Subagent conversation linkage |
| `steps.step_payload` → `gemini_coder.Step.subtrajectory` field 6 | Embedded/nested trajectory evidence |
| `steps.step_payload` → known render/agent reference paths embedding conversation IDs | Supported only after native fixture evidence establishes the complete path |

`child_references=refuse` rejects non-empty detected active references before mutation. `child_references=detach` may clear only fields with precise documented detach rules. In v0, precise detach rules are limited to annotation side-question fields and the `parent_references` table when the operation otherwise qualifies as top-level. Other nested active references remain refusal cases until native evidence justifies safe detachment.

## Preservation expectations

The transformer must produce a structured difference report proving:

1. row counts and step indexes are unchanged except for explicitly documented child-reference detachment;
2. blobs outside mapped parent chains are byte-identical;
3. within transformed parent chains, unmapped encoded fields are byte-identical;
4. identity fields change only according to clone/move mode;
5. signature fields change only when `strip_thought_signatures=true`;
6. unknown fields are preserved exactly.

Any transformation outside this map is a defect unless a newer reviewed map version explicitly authorizes it.
