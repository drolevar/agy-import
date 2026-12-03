package protocol

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestResultErrorJSONContract(t *testing.T) {
	result := Result{
		Version:     ResultVersion,
		Status:      StatusError,
		OperationID: "op-1",
		Warnings:    []Warning{},
		Verification: Verification{
			Storage:      VerificationNotRun,
			Metadata:     VerificationNotRun,
			Artifacts:    VerificationNotRun,
			NativeResume: VerificationNotRun,
		},
		Error: &ResultError{Code: ErrorOperationConflict, Message: "operation ID was reused with different content", Outcome: OutcomeNotStarted},
	}
	data, err := json.Marshal(result)
	if err != nil {
		t.Fatalf("Marshal: %v", err)
	}
	var decoded map[string]any
	if err := json.Unmarshal(data, &decoded); err != nil {
		t.Fatalf("result JSON: %v", err)
	}
	if decoded["version"] != ResultVersion || decoded["status"] != string(StatusError) || decoded["operation_id"] != "op-1" {
		t.Fatalf("envelope mismatch: %s", data)
	}
	warnings, ok := decoded["warnings"].([]any)
	if !ok || len(warnings) != 0 {
		t.Fatalf("warnings must encode as an empty array: %s", data)
	}
	verification, ok := decoded["verification"].(map[string]any)
	if !ok || verification["native_resume"] != "not_run" {
		t.Fatalf("verification mismatch: %s", data)
	}
	failure, ok := decoded["error"].(map[string]any)
	if !ok || failure["code"] != string(ErrorOperationConflict) || failure["outcome"] != string(OutcomeNotStarted) {
		t.Fatalf("error mismatch: %s", data)
	}
}

func TestStableMigrationCodes(t *testing.T) {
	for status, want := range map[Status]string{
		StatusCloned:        "cloned",
		StatusMoved:         "moved",
		StatusAlreadyExists: "already_exists",
		StatusPlanned:       "planned",
		StatusError:         "error",
	} {
		if string(status) != want {
			t.Fatalf("status=%q want %q", status, want)
		}
	}
	for code, want := range map[ErrorCode]string{
		ErrorInvalidRequest:         "invalid_request",
		ErrorUnsupportedVersion:     "unsupported_version",
		ErrorUnsupportedTarget:      "unsupported_target",
		ErrorUnsupportedSchema:      "unsupported_schema",
		ErrorNotFound:               "not_found",
		ErrorDestinationConflict:    "destination_conflict",
		ErrorOperationConflict:      "operation_conflict",
		ErrorChildReferencesPresent: "child_references_present",
		ErrorArchivedConversation:   "archived_conversation",
		ErrorTargetBusy:             "target_busy",
		ErrorVerificationFailed:     "verification_failed",
		ErrorWriteFailed:            "write_failed",
		ErrorOutcomeUncertain:       "outcome_uncertain",
	} {
		if string(code) != want {
			t.Fatalf("error code=%q want %q", code, want)
		}
	}
	for code, want := range map[WarningCode]string{
		WarningChildReferencesDetached:    "child_references_detached",
		WarningArchiveStateActivated:      "archive_state_activated",
		WarningSourceBrainRetained:        "source_brain_retained",
		WarningThoughtSignaturesStripped:  "thought_signatures_stripped",
		WarningThoughtSignaturesDetected:  "thought_signatures_detected",
		WarningCLIReindexRequired:         "cli_reindex_required",
		WarningDesktopRestartRequired:     "desktop_restart_required",
		WarningProjectIDFallback:          "project_id_fallback",
		WarningTranscriptMirrorIncomplete: "transcript_mirror_incomplete",
	} {
		if string(code) != want {
			t.Fatalf("warning code=%q want %q", code, want)
		}
	}
}

func TestResultVersionConstant(t *testing.T) {
	if !strings.HasPrefix(ResultVersion, "agy-migration:result:") {
		t.Fatalf("unexpected result version %q", ResultVersion)
	}
}
