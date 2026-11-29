package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"

	"github.com/drolevar/agy-import/internal/antigravity"
	"github.com/drolevar/agy-import/internal/protocol"
)

const helperVersion = "0.1.0"

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: agy-import <import|capabilities|doctor> ...")
		os.Exit(2)
	}
	switch os.Args[1] {
	case "import":
		os.Exit(runImport(os.Args[2:]))
	case "capabilities":
		writeJSON(map[string]any{"protocol": protocol.Name, "protocol_version": protocol.Version, "helper_version": helperVersion, "capabilities": []string{"import", "dry-run"}, "certified_targets": []map[string]string{{"agy_version": antigravity.CertifiedVersion, "os": "linux", "arch": "amd64", "effective_binary_sha256": antigravity.CertifiedLinuxX64SHA256}}})
		os.Exit(0)
	case "doctor":
		if err := antigravity.ValidateTarget(""); err != nil {
			fmt.Fprintf(os.Stderr, "unsupported_target: %v\n", err)
			os.Exit(1)
		}
		fmt.Println("certified target available")
		os.Exit(0)
	default:
		fmt.Fprintf(os.Stderr, "unknown command %q\n", os.Args[1])
		os.Exit(2)
	}
}

func runImport(args []string) int {
	flags := flag.NewFlagSet("import", flag.ContinueOnError)
	input := flags.String("input", "", "path to an agy-import v1 request JSON file")
	jsonOutput := flags.Bool("json", true, "write exactly one protocol JSON response to stdout")
	store := flags.String("store", "", "antigravity-cli store directory (default ~/.gemini/antigravity-cli)")
	dryRun := flags.Bool("dry-run", false, "validate and plan without writing")
	agyPath := flags.String("agy", "", "path to the agy/antigravity executable to certify")
	if err := flags.Parse(args); err != nil {
		return 2
	}
	_ = *jsonOutput
	if *input == "" {
		fmt.Fprintln(os.Stderr, "--input is required")
		return 2
	}
	file, err := os.Open(*input)
	if err != nil {
		return responseError("", "invalid_request", err.Error(), "not_started")
	}
	defer file.Close()
	request, err := protocol.ParseRequest(file)
	if err != nil {
		return responseError("", "invalid_request", err.Error(), "not_started")
	}
	if !protocol.ValidateWorkspaceAbsolute(request.Workspace) {
		return responseError(request.OperationID, "invalid_request", "target.workspace must be an absolute path", "not_started")
	}
	messages := make([]antigravity.ImportMessage, len(request.Messages))
	for i, message := range request.Messages {
		messages[i] = antigravity.ImportMessage{Role: message.Role, Text: message.Text}
	}
	result := antigravity.Install(antigravity.ImportOptions{
		OperationID: request.OperationID, Digest: protocol.Digest(request), Workspace: request.Workspace,
		Title: request.Title, Messages: messages, Truncated: request.Truncated, Redacted: request.Redacted,
		DryRun: *dryRun, Store: *store, AGYPath: *agyPath,
	})
	writeResult(request.OperationID, result)
	if result.Status == "error" {
		return 1
	}
	return 0
}

func responseError(operationID, code, message, outcome string) int {
	writeJSON(errorPayload(operationID, code, message, outcome))
	return 1
}

func writeResult(operationID string, result antigravity.Result) {
	if result.Status == "error" {
		writeJSON(errorPayload(operationID, result.ErrorCode, result.ErrorMessage, result.Outcome))
		return
	}
	payload := map[string]any{
		"protocol": protocol.Name, "protocol_version": protocol.Version, "operation_id": operationID,
		"status": result.Status, "representation": protocol.RepresentationText, "warnings": result.Warnings,
	}
	if result.Status == "planned" {
		payload["workspace"] = result.Workspace
		payload["messages_planned"] = result.MessagesWritten
	} else {
		payload["conversation_id"] = result.ConversationID
		payload["workspace"] = result.Workspace
		payload["database_path"] = result.DatabasePath
		payload["transcript_path"] = result.TranscriptPath
		payload["messages_written"] = result.MessagesWritten
		payload["verification"] = map[string]string{"storage": "passed", "transcript_round_trip": "passed", "native_resume": "not_run"}
	}
	writeJSON(payload)
}

func errorPayload(operationID, code, message, outcome string) map[string]any {
	var operation any
	if operationID != "" {
		operation = operationID
	}
	return map[string]any{"protocol": protocol.Name, "protocol_version": protocol.Version, "operation_id": operation, "status": "error", "error": map[string]string{"code": code, "message": message, "outcome": outcome}}
}

func writeJSON(value any) {
	data, _ := json.Marshal(value)
	fmt.Println(string(data))
}
