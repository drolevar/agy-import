package protocol

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const validRequestJSON = `{
  "version":"agy-migration:request:1",
  "operation":{
    "id":"01JTESTMIGRATION",
    "mode":"move",
    "direction":"cli_to_desktop",
    "child_references":"detach",
    "archived_conversations":"activate",
    "strip_thought_signatures":true
  },
  "source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},
  "target":{
    "title":"Migrated example",
    "project_id":"92bff37b-ebc1-47df-808e-ff79143ca5fb",
    "workspace":"/home/example/project"
  }
}`

func TestParseRequestAcceptsValidRequest(t *testing.T) {
	request, err := ParseRequest(strings.NewReader(validRequestJSON))
	if err != nil {
		t.Fatalf("ParseRequest: %v", err)
	}
	if request.Operation.ID != "01JTESTMIGRATION" || request.Operation.Mode != ModeMove || request.Operation.Direction != DirectionCLIToDesktop {
		t.Fatalf("operation mismatch: %+v", request.Operation)
	}
	if request.Operation.ChildReferences != ChildReferencesDetach || request.Operation.ArchivedConversations != ArchivedConversationsActivate || !request.Operation.StripThoughtSignatures {
		t.Fatalf("policy mismatch: %+v", request.Operation)
	}
	if request.Source.ConversationID != "87e5375a-45a4-406a-872d-b383d7e99388" {
		t.Fatalf("conversation ID mismatch: %+v", request.Source)
	}
	if request.Target.Title != "Migrated example" || request.Target.ProjectID != "92bff37b-ebc1-47df-808e-ff79143ca5fb" || request.Target.Workspace != "/home/example/project" {
		t.Fatalf("target mismatch: %+v", request.Target)
	}
}

func TestParseRequestAppliesDefaultPoliciesAndEmptyTarget(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"}}`
	request, err := ParseRequest(strings.NewReader(input))
	if err != nil {
		t.Fatalf("ParseRequest: %v", err)
	}
	if request.Operation.ChildReferences != ChildReferencesRefuse {
		t.Fatalf("child reference default=%q", request.Operation.ChildReferences)
	}
	if request.Operation.ArchivedConversations != ArchivedConversationsRefuse {
		t.Fatalf("archive default=%q", request.Operation.ArchivedConversations)
	}
	if request.Operation.StripThoughtSignatures {
		t.Fatal("strip_thought_signatures default is true")
	}
	if request.Target != (Target{}) {
		t.Fatalf("target should be zero value: %+v", request.Target)
	}
}

func TestParseRequestRejectsDuplicateKeys(t *testing.T) {
	input := `{"version":"agy-migration:request:1","version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"}}`
	_, err := ParseRequest(strings.NewReader(input))
	if err == nil || !strings.Contains(err.Error(), "duplicate") {
		t.Fatalf("expected duplicate-key error, got %v", err)
	}
}

func TestParseRequestRejectsUnknownFields(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},"unexpected":true}`
	_, err := ParseRequest(strings.NewReader(input))
	if err == nil || !strings.Contains(err.Error(), "unknown request field") {
		t.Fatalf("expected unknown-field error, got %v", err)
	}
}

func TestParseRequestRejectsInvalidEnumValues(t *testing.T) {
	for _, test := range []struct{ name, fragment string }{
		{"mode", `"mode":"copy"`},
		{"direction", `"direction":" sideways "`},
		{"child references", `"mode":"clone","direction":"desktop_to_cli","child_references":"migrate"`},
		{"archived conversations", `"mode":"clone","direction":"desktop_to_cli","archived_conversations":"preserve"`},
	} {
		t.Run(test.name, func(t *testing.T) {
			operation := `"operation":{"id":"op-1",` + test.fragment
			if !strings.Contains(test.fragment, "direction") {
				operation += `,"direction":"desktop_to_cli"`
			}
			if !strings.Contains(test.fragment, "mode") {
				operation += `,"mode":"clone"`
			}
			operation += `}`
			input := `{"version":"agy-migration:request:1",` + operation + `,"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"}}`
			if _, err := ParseRequest(strings.NewReader(input)); err == nil {
				t.Fatal("expected enum validation error")
			}
		})
	}
}

func TestParseRequestRejectsUnsafeConversationIDs(t *testing.T) {
	for _, id := range []string{"", "../x", "87E5375A-45A4-406A-872D-B383D7E99388", "not-a-uuid"} {
		input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"` + id + `"}}`
		if _, err := ParseRequest(strings.NewReader(input)); err == nil {
			t.Fatalf("expected conversation ID %q to be rejected", id)
		}
	}
}

func TestParseRequestRejectsRelativeWorkspace(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},"target":{"workspace":"relative/project"}}`
	if _, err := ParseRequest(strings.NewReader(input)); err == nil {
		t.Fatal("expected relative workspace to be rejected")
	}
}

func TestParseRequestRejectsInvalidUnicode(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},"target":{"title":"\uD800"}}`
	_, err := ParseRequest(strings.NewReader(input))
	if err == nil || !strings.Contains(err.Error(), "invalid Unicode") {
		t.Fatalf("expected invalid Unicode error, got %v", err)
	}
}

func TestParseRequestRejectsRawInvalidUTF8(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},"target":{"title":"` + string([]byte{0xff}) + `"}}`
	_, err := ParseRequest(strings.NewReader(input))
	if err == nil || !strings.Contains(err.Error(), "invalid UTF-8") {
		t.Fatalf("expected invalid UTF-8 error, got %v", err)
	}
}

func TestParseRequestAcceptsEscapedBackslashUAsLiteralText(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},"target":{"title":"\\ud800"}}`
	request, err := ParseRequest(strings.NewReader(input))
	if err != nil {
		t.Fatalf("ParseRequest rejected literal backslash-u text: %v", err)
	}
	if request.Target.Title != `\ud800` {
		t.Fatalf("title=%q", request.Target.Title)
	}
}

func TestParseRequestAcceptsEscapedSurrogatePair(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},"target":{"title":"\uD83D\uDCBE"}}`
	request, err := ParseRequest(strings.NewReader(input))
	if err != nil {
		t.Fatalf("ParseRequest rejected surrogate pair: %v", err)
	}
	if request.Target.Title != "💾" {
		t.Fatalf("title=%q", request.Target.Title)
	}
}

func TestParseRequestRejectsUnpairedLowSurrogate(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli"},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"},"target":{"title":"\uDC00"}}`
	_, err := ParseRequest(strings.NewReader(input))
	if err == nil || !strings.Contains(err.Error(), "invalid Unicode") {
		t.Fatalf("expected invalid Unicode error, got %v", err)
	}
}

func TestParseRequestRejectsNestedUnknownFields(t *testing.T) {
	input := `{"version":"agy-migration:request:1","operation":{"id":"op-1","mode":"clone","direction":"desktop_to_cli","unexpected":true},"source":{"conversation_id":"87e5375a-45a4-406a-872d-b383d7e99388"}}`
	_, err := ParseRequest(strings.NewReader(input))
	if err == nil || !strings.Contains(err.Error(), "unknown operation field") {
		t.Fatalf("expected unknown operation field error, got %v", err)
	}
}

func TestCheckedInExampleMatchesDigestFixture(t *testing.T) {
	example, err := os.ReadFile(filepath.Join("..", "..", "..", "examples", "migration-request.json"))
	if err != nil {
		t.Fatalf("read example: %v", err)
	}
	fixtureData, err := os.ReadFile(filepath.Join("..", "..", "..", "examples", "migration-request-digest.json"))
	if err != nil {
		t.Fatalf("read digest fixture: %v", err)
	}
	var fixture struct {
		Digest string `json:"digest"`
	}
	if err := json.Unmarshal(fixtureData, &fixture); err != nil {
		t.Fatalf("parse digest fixture: %v", err)
	}
	request, err := ParseRequest(strings.NewReader(string(example)))
	if err != nil {
		t.Fatalf("parse example: %v", err)
	}
	if got := Digest(request); got != fixture.Digest {
		t.Fatalf("example digest=%s want %s", got, fixture.Digest)
	}
}

func TestDigestMatchesGoldenFixture(t *testing.T) {
	request, err := ParseRequest(strings.NewReader(validRequestJSON))
	if err != nil {
		t.Fatalf("ParseRequest: %v", err)
	}
	const want = "784b71c6e29e12afae8abc06e42f7046c2cf5b22fe76f7ce086fdb4f57b8a258"
	if got := Digest(request); got != want {
		t.Fatalf("Digest()=%s want %s", got, want)
	}
}

func TestDigestNormalizesZeroValuePoliciesToDefaults(t *testing.T) {
	zero := Request{
		Operation: Operation{Mode: ModeClone, Direction: DirectionDesktopToCLI},
		Source:    Source{ConversationID: "87e5375a-45a4-406a-872d-b383d7e99388"},
	}
	explicit := zero
	explicit.Operation.ChildReferences = ChildReferencesRefuse
	explicit.Operation.ArchivedConversations = ArchivedConversationsRefuse
	if Digest(zero) != Digest(explicit) {
		t.Fatalf("zero-value policy digest=%s explicit-default digest=%s", Digest(zero), Digest(explicit))
	}
}

func TestDigestUsesEffectiveDefaultPolicies(t *testing.T) {
	request := Request{
		Operation: Operation{Mode: ModeClone, Direction: DirectionDesktopToCLI, ChildReferences: ChildReferencesRefuse, ArchivedConversations: ArchivedConversationsRefuse},
		Source:    Source{ConversationID: "87e5375a-45a4-406a-872d-b383d7e99388"},
	}
	const want = "0bada10082d57fccb67ac8a7463a7aecbddf17e81b28f5b55f90f5bdf8c1526a"
	if got := Digest(request); got != want {
		t.Fatalf("Digest()=%s want %s", got, want)
	}
}
