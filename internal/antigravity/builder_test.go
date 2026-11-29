package antigravity

import (
	"database/sql"
	"os"
	"path/filepath"
	"testing"
	"time"

	_ "modernc.org/sqlite"
)

func TestBuildConversationDatabaseCreatesCertifiedShape(t *testing.T) {
	dir := t.TempDir()
	path, meta, err := BuildConversationDatabase(BuildInput{
		ConversationID: "11111111-2222-4333-8444-555555555555",
		TrajectoryID:   "66666666-7777-4888-8999-000000000000",
		ExecutionID:    "77777777-8888-4999-8999-111111111111",
		InitializeID:   "88888888-9999-4999-8999-222222222222",
		Workspace:      "/tmp/work",
		WorkspaceURI:   "file:///tmp/work",
		Messages:       []ImportMessage{{Role: "user", Text: "ALPHA"}, {Role: "assistant", Text: "OMEGA"}},
		StartedAt:      time.Date(2026, 11, 29, 14, 0, 0, 0, time.UTC),
	}, dir)
	if err != nil {
		t.Fatal(err)
	}
	if meta.StepCount != 2 || meta.LastAssistantIndex != 1 {
		t.Fatalf("unexpected metadata %+v", meta)
	}
	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var userVersion int
	if err := db.QueryRow("pragma user_version").Scan(&userVersion); err != nil || userVersion != 1 {
		t.Fatalf("user_version=%d err=%v", userVersion, err)
	}
	var stepType, status int
	if err := db.QueryRow("select step_type,status from steps where idx=0").Scan(&stepType, &status); err != nil {
		t.Fatal(err)
	}
	if stepType != 14 || status != 3 {
		t.Fatalf("step 0 type/status=%d/%d", stepType, status)
	}
	var genLen, execLen int
	if err := db.QueryRow("select length(data) from gen_metadata where idx=0").Scan(&genLen); err != nil || genLen == 0 {
		t.Fatalf("gen metadata len=%d err=%v", genLen, err)
	}
	if err := db.QueryRow("select length(data) from executor_metadata where idx=0").Scan(&execLen); err != nil || execLen == 0 {
		t.Fatalf("executor metadata len=%d err=%v", execLen, err)
	}
	if _, err := os.Stat(filepath.Join(dir, filepath.Base(path))); err != nil {
		t.Fatal(err)
	}
}
