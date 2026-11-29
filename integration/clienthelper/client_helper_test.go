package clienthelper

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	agyimport "github.com/drolevar/agy-import/client"
)

func testPaths(t *testing.T) (string, string) {
	t.Helper()
	helper := os.Getenv("AGY_IMPORT_TEST_HELPER")
	if helper == "" {
		helper = filepath.Join(os.Getenv("RUNNER_TEMP"), "agy-import")
	}
	agy := os.Getenv("AGY_IMPORT_TEST_AGY")
	if agy == "" {
		if _, err := os.Stat("/home/drolevar/.local/bin/agy"); err == nil {
			agy = "/home/drolevar/.local/bin/agy"
		}
	}
	if _, err := os.Stat(helper); err != nil {
		t.Skip("built helper unavailable; set AGY_IMPORT_TEST_HELPER")
	}
	if agy == "" {
		t.Skip("exact AGY binary unavailable; set AGY_IMPORT_TEST_AGY")
	}
	t.Setenv("AGY_IMPORT_TEST_AGY", agy)
	// The helper discovers agy through PATH when no explicit flag is supplied by the client.
	t.Setenv("PATH", filepath.Dir(agy)+string(os.PathListSeparator)+os.Getenv("PATH"))
	return helper, agy
}

func TestIndependentClientBuiltHelperLifecycle(t *testing.T) {
	helper, _ := testPaths(t)
	root := t.TempDir()
	store := filepath.Join(root, "antigravity-cli")
	workspace := filepath.Join(root, "workspace")
	if err := os.Mkdir(workspace, 0o755); err != nil {
		t.Fatal(err)
	}
	client := agyimport.New(agyimport.Options{Executable: helper, Store: store})
	request := agyimport.Request{
		OperationID: "client-integration-001",
		Source:      agyimport.Source{Application: "integration-test", Provider: "codex", ConversationID: "source", Workspace: workspace, Selection: "all"},
		Workspace:   workspace,
		Title:       "client integration",
		Messages:    []agyimport.Message{{Role: "user", Text: "CLIENT_ALPHA\nwith newline"}, {Role: "assistant", Text: "CLIENT_OMEGA \"quoted\""}},
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	plan, err := client.Preview(ctx, request)
	if err != nil {
		t.Fatalf("preview: %v", err)
	}
	if plan.MessagesPlanned != 2 || plan.Warnings == nil {
		t.Fatalf("bad plan: %+v", plan)
	}
	if entries, err := os.ReadDir(store); err == nil && len(entries) != 0 {
		t.Fatalf("preview wrote store entries: %d", len(entries))
	}

	first, err := client.Import(ctx, request)
	if err != nil {
		t.Fatalf("import: %v", err)
	}
	if first.Status != "created" || first.ConversationID == "" || first.Warnings == nil {
		t.Fatalf("bad first result: %+v", first)
	}
	retry, err := client.Import(ctx, request)
	if err != nil {
		t.Fatalf("exact retry: %v", err)
	}
	if retry.Status != "already_exists" || retry.ConversationID != first.ConversationID {
		t.Fatalf("bad retry: %+v first %+v", retry, first)
	}

	conflictRequest := request
	conflictRequest.Messages = []agyimport.Message{{Role: "user", Text: "different semantic content"}}
	_, err = client.Import(ctx, conflictRequest)
	var importErr *agyimport.Error
	if !errors.As(err, &importErr) || importErr.Code != agyimport.CodeOperationConflict {
		t.Fatalf("expected operation_conflict, got err=%v importErr=%+v", err, importErr)
	}
}

func TestExplicitStoreOverridesAntigravityHome(t *testing.T) {
	helper, _ := testPaths(t)
	root := t.TempDir()
	workspace := filepath.Join(root, "workspace")
	if err := os.Mkdir(workspace, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("ANTIGRAVITY_HOME", filepath.Join(root, "env-home"))
	explicit := filepath.Join(root, "explicit-store")
	client := agyimport.New(agyimport.Options{Executable: helper, Store: explicit})
	request := agyimport.Request{OperationID: "store-precedence", Workspace: workspace, Messages: []agyimport.Message{{Role: "user", Text: "store precedence"}}}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	result, err := client.Import(ctx, request)
	if err != nil {
		t.Fatalf("import: %v", err)
	}
	if filepath.Dir(filepath.Dir(result.DatabasePath)) != explicit {
		t.Fatalf("database is not beneath explicit store: %s", result.DatabasePath)
	}
	if _, err := os.Stat(filepath.Join(root, "env-home", "antigravity-cli")); !os.IsNotExist(err) {
		t.Fatalf("ANTIGRAVITY_HOME was used despite explicit store: %v", err)
	}
}
