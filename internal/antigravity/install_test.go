package antigravity

import (
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	_ "modernc.org/sqlite"
)

func testImportOptions(store string, operation string) ImportOptions {
	return ImportOptions{
		OperationID: operation,
		Digest:      "test-digest-" + operation,
		Workspace:   "/tmp/workspace",
		Title:       "test import",
		Messages: []ImportMessage{
			{Role: "user", Text: "first line\nquoted \"text\" \\ slash"},
			{Role: "assistant", Text: "answer with\nnewline and \"quotes\""},
		},
		Store: store,
	}
}

func installForTest(t *testing.T, options ImportOptions) Result {
	t.Helper()
	return installWithValidation(options, false)
}

func TestImportVerifiesEscapedTranscriptTextExactly(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	result := installForTest(t, testImportOptions(store, "escaped-transcript"))
	if result.Status != "created" {
		t.Fatalf("status=%s error=%s: %s", result.Status, result.ErrorCode, result.ErrorMessage)
	}
	if result.Warnings == nil {
		t.Fatal("warnings must be an empty array, not nil")
	}
}

func TestExactRetryAfterNativeContinuationPreservesLaterTurns(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	options := testImportOptions(store, "continued-retry")
	first := installForTest(t, options)
	if first.Status != "created" {
		t.Fatalf("first import status=%s error=%s", first.Status, first.ErrorCode)
	}
	db, err := sql.Open("sqlite", first.DatabasePath)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec("INSERT INTO steps(idx,step_type,status,has_subtrajectory,metadata,step_payload,step_format) VALUES(?,?,?,0,NULL,NULL,0)", len(options.Messages), stepTypeUserInput, stepStatusDone); err != nil {
		t.Fatal(err)
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	nativeLine, _ := json.Marshal(map[string]any{"step_index": len(options.Messages), "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": time.Now().UTC().Format(time.RFC3339), "content": "native follow-up"})
	file, err := os.OpenFile(first.TranscriptPath, os.O_APPEND|os.O_WRONLY, 0)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := file.Write(append(nativeLine, '\n')); err != nil {
		t.Fatal(err)
	}
	if err := file.Close(); err != nil {
		t.Fatal(err)
	}

	retry := installForTest(t, options)
	if retry.Status != "already_exists" || retry.ConversationID != first.ConversationID {
		t.Fatalf("retry=%+v, first=%+v", retry, first)
	}
	db, err = sql.Open("sqlite", first.DatabasePath)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var count int
	if err := db.QueryRow("select count(*) from steps").Scan(&count); err != nil {
		t.Fatal(err)
	}
	if count != len(options.Messages)+1 {
		t.Fatalf("native continuation was lost or duplicated: step count=%d", count)
	}
}

func TestCorruptJournalFailsClosedInsteadOfAllocatingSecondConversation(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	operation := "corrupt-journal"
	key := sha256.Sum256([]byte(operation))
	journalDir := filepath.Join(store, ".agy-import-operations")
	if err := os.MkdirAll(journalDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(journalDir, hex.EncodeToString(key[:])+".json"), []byte("not-json"), 0o644); err != nil {
		t.Fatal(err)
	}
	result := installForTest(t, testImportOptions(store, operation))
	if result.Status != "error" || result.ErrorCode == "operation_conflict" {
		t.Fatalf("expected explicit corrupt-journal failure, got %+v", result)
	}
	entries, err := os.ReadDir(filepath.Join(store, "conversations"))
	if err == nil && len(entries) != 0 {
		t.Fatalf("corrupt journal allocated a replacement conversation: %d entries", len(entries))
	}
}

func TestJetboxRewritePreservesUnknownTopLevelFields(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	if err := os.MkdirAll(store, 0o755); err != nil {
		t.Fatal(err)
	}
	unknown := fieldBytes(99, []byte("unknown-shared-metadata"))
	if err := os.WriteFile(filepath.Join(store, "jetbox_summaries_proto.pb"), unknown, 0o644); err != nil {
		t.Fatal(err)
	}
	result := installForTest(t, testImportOptions(store, "jetbox-preservation"))
	if result.Status != "created" {
		t.Fatalf("status=%s error=%s: %s", result.Status, result.ErrorCode, result.ErrorMessage)
	}
	data, err := os.ReadFile(filepath.Join(store, "jetbox_summaries_proto.pb"))
	if err != nil {
		t.Fatal(err)
	}
	fields, err := parseWire(data)
	if err != nil {
		t.Fatal(err)
	}
	found := false
	for _, field := range fields {
		if field.number == 99 && string(field.bytes) == "unknown-shared-metadata" {
			found = true
		}
	}
	if !found {
		t.Fatal("unknown top-level Jetbox field was discarded")
	}
}

func TestUnsupportedExistingSummaryProfileRefusesBeforeWrites(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	if err := os.MkdirAll(store, 0o755); err != nil {
		t.Fatal(err)
	}
	db, err := sql.Open("sqlite", filepath.Join(store, "conversation_summaries.db"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec("CREATE TABLE conversation_summaries (conversation_id text PRIMARY KEY)"); err != nil {
		t.Fatal(err)
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	result := installForTest(t, testImportOptions(store, "unsupported-store"))
	if result.Status != "error" || result.ErrorCode != "unsupported_target" {
		t.Fatalf("expected unsupported_target, got %+v", result)
	}
	if _, err := os.Stat(filepath.Join(store, "conversations")); !os.IsNotExist(err) {
		t.Fatalf("unsupported store was mutated before refusal: stat err=%v", err)
	}
}

func TestDryRunPerformsNoStoreWrites(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	options := testImportOptions(store, "dry-run")
	options.DryRun = true
	result := installForTest(t, options)
	if result.Status != "planned" {
		t.Fatalf("status=%s error=%s", result.Status, result.ErrorCode)
	}
	if result.Warnings == nil {
		t.Fatal("dry-run warnings must be an empty array, not nil")
	}
	if _, err := os.Stat(store); !os.IsNotExist(err) {
		t.Fatalf("dry-run created store data: stat err=%v", err)
	}
}

func TestAntigravityHomeSelectsSurfaceAndExplicitStoreWins(t *testing.T) {
	root := t.TempDir()
	surface := filepath.Join(root, "home", "antigravity-cli")
	t.Setenv("ANTIGRAVITY_HOME", filepath.Join(root, "home"))
	got, err := storeDir("")
	if err != nil {
		t.Fatal(err)
	}
	if got != surface {
		t.Fatalf("storeDir()=%q want %q", got, surface)
	}
	explicit := filepath.Join(root, "direct-store")
	got, err = storeDir(explicit)
	if err != nil {
		t.Fatal(err)
	}
	if got != explicit {
		t.Fatalf("explicit store=%q want %q", got, explicit)
	}
}

func TestInterruptedStartedOperationReconcilesSameIdentity(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	operation := "interrupted-started"
	options := testImportOptions(store, operation)
	key := sha256.Sum256([]byte(operation))
	journalDir := filepath.Join(store, ".agy-import-operations")
	if err := os.MkdirAll(journalDir, 0o755); err != nil {
		t.Fatal(err)
	}
	record := journal{OperationID: operation, Digest: options.Digest, ConversationID: "11111111-1111-4111-8111-111111111111", TrajectoryID: "22222222-2222-4222-8222-222222222222", ExecutionID: "33333333-3333-4333-8333-333333333333", InitializeID: "44444444-4444-4444-8444-444444444444", State: "started", Phase: "reserved", CreatedAt: time.Now().UTC().Format(time.RFC3339Nano)}
	if err := writeJournal(filepath.Join(journalDir, hex.EncodeToString(key[:])+".json"), record); err != nil {
		t.Fatal(err)
	}
	result := installForTest(t, options)
	if result.Status != "created" || result.ConversationID != record.ConversationID {
		t.Fatalf("interrupted operation did not reconcile with stable identity: %+v", result)
	}
	retry := installForTest(t, options)
	if retry.Status != "already_exists" || retry.ConversationID != record.ConversationID {
		t.Fatalf("reconciled operation retry unstable: %+v", retry)
	}
}

func TestConcurrentOperationsDoNotAllocateDuplicateIdentities(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	options := testImportOptions(store, "concurrent-operation")
	type outcome struct{ result Result }
	channel := make(chan outcome, 2)
	for i := 0; i < 2; i++ {
		go func() { channel <- outcome{installWithValidation(options, false)} }()
	}
	first, second := <-channel, <-channel
	statuses := []string{first.result.Status, second.result.Status}
	created := 0
	for _, status := range statuses {
		if status == "created" || status == "already_exists" {
			created++
		} else if status != "error" {
			t.Fatalf("unexpected concurrent status %q", status)
		}
	}
	if created == 0 {
		t.Fatalf("neither concurrent operation completed: %v", statuses)
	}
	entries, err := os.ReadDir(filepath.Join(store, "conversations"))
	if err != nil {
		t.Fatal(err)
	}
	databases := 0
	for _, entry := range entries {
		if filepath.Ext(entry.Name()) == ".db" {
			databases++
		}
	}
	if databases != 1 {
		t.Fatalf("concurrent operations allocated %d conversations", databases)
	}
}
