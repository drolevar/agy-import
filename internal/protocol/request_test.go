package protocol

import (
	"strings"
	"testing"
)

func TestParseRequestRejectsDuplicateKeys(t *testing.T) {
	input := `{"protocol":"agy-import","protocol_version":1,"operation_id":"op-1","operation_id":"op-2","target":{"workspace":"/tmp"},"history":{"representation":"user_assistant_text","truncated":false,"redacted":false,"messages":[{"role":"user","text":"hello"}]}}`
	_, err := ParseRequest(strings.NewReader(input))
	if err == nil || !strings.Contains(err.Error(), "duplicate") {
		t.Fatalf("expected duplicate-key error, got %v", err)
	}
}

func TestDigestMatchesClientFixture(t *testing.T) {
	request := Request{
		OperationID: "example-import-001",
		Source:      Source{Application: "showagent", Provider: "codex", ConversationID: "synthetic-source-001", Workspace: "C:\\src\\example", Selection: "all"},
		Workspace:   "/home/example/projects/demo",
		Title:       "Imported example",
		Messages:    []Message{{Role: "user", Text: "Use Parquet for the datasets. Keep Unicode: blåbær."}, {Role: "assistant", Text: "The project will contain Parquet datasets and JSON metadata.\n\n    preserve indentation"}},
	}
	if got, want := Digest(request), "8ac001959a1c5881282896d652df4b0fc2f6fffd0b357b920711105536c6130f"; got != want {
		t.Fatalf("Digest()=%s want %s", got, want)
	}
}
