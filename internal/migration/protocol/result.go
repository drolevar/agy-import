package protocol

type Status string

const (
	StatusCloned        Status = "cloned"
	StatusMoved         Status = "moved"
	StatusAlreadyExists Status = "already_exists"
	StatusPlanned       Status = "planned"
	StatusError         Status = "error"
)

type Outcome string

const (
	OutcomeNotStarted Outcome = "not_started"
	OutcomeCommitted  Outcome = "committed"
	OutcomeUncertain  Outcome = "uncertain"
)

type ErrorCode string

const (
	ErrorInvalidRequest         ErrorCode = "invalid_request"
	ErrorUnsupportedVersion     ErrorCode = "unsupported_version"
	ErrorUnsupportedTarget      ErrorCode = "unsupported_target"
	ErrorUnsupportedSchema      ErrorCode = "unsupported_schema"
	ErrorNotFound               ErrorCode = "not_found"
	ErrorDestinationConflict    ErrorCode = "destination_conflict"
	ErrorOperationConflict      ErrorCode = "operation_conflict"
	ErrorChildReferencesPresent ErrorCode = "child_references_present"
	ErrorArchivedConversation   ErrorCode = "archived_conversation"
	ErrorTargetBusy             ErrorCode = "target_busy"
	ErrorVerificationFailed     ErrorCode = "verification_failed"
	ErrorWriteFailed            ErrorCode = "write_failed"
	ErrorOutcomeUncertain       ErrorCode = "outcome_uncertain"
)

type WarningCode string

const (
	WarningChildReferencesDetached    WarningCode = "child_references_detached"
	WarningArchiveStateActivated      WarningCode = "archive_state_activated"
	WarningSourceBrainRetained        WarningCode = "source_brain_retained"
	WarningThoughtSignaturesStripped  WarningCode = "thought_signatures_stripped"
	WarningThoughtSignaturesDetected  WarningCode = "thought_signatures_detected"
	WarningCLIReindexRequired         WarningCode = "cli_reindex_required"
	WarningDesktopRestartRequired     WarningCode = "desktop_restart_required"
	WarningProjectIDFallback          WarningCode = "project_id_fallback"
	WarningTranscriptMirrorIncomplete WarningCode = "transcript_mirror_incomplete"
)

type Warning struct {
	Code    WarningCode `json:"code"`
	Message string      `json:"message"`
}

type Verification struct {
	Storage      string `json:"storage"`
	Metadata     string `json:"metadata"`
	Artifacts    string `json:"artifacts"`
	NativeResume string `json:"native_resume"`
}

const (
	VerificationPassed = "passed"
	VerificationFailed = "failed"
	VerificationNotRun = "not_run"
)

type ResultError struct {
	Code    ErrorCode `json:"code"`
	Message string    `json:"message"`
	Outcome Outcome   `json:"outcome"`
}

type Result struct {
	Version        string       `json:"version"`
	Status         Status       `json:"status"`
	OperationID    string       `json:"operation_id"`
	ConversationID string       `json:"conversation_id,omitempty"`
	Workspace      string       `json:"workspace,omitempty"`
	DatabasePath   string       `json:"database_path,omitempty"`
	AnnotationPath string       `json:"annotation_path,omitempty"`
	BrainPath      string       `json:"brain_path,omitempty"`
	RecoveryPath   string       `json:"recovery_path,omitempty"`
	Warnings       []Warning    `json:"warnings"`
	Verification   Verification `json:"verification"`
	Error          *ResultError `json:"error,omitempty"`
}
