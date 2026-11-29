package antigravity

import (
	"database/sql"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const summarySchema = `CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id text,title text NOT NULL DEFAULT "",preview text NOT NULL DEFAULT "",step_count integer NOT NULL DEFAULT 0,last_modified_time datetime NOT NULL,workspace_uris text NOT NULL,status text NOT NULL DEFAULT "",source text NOT NULL DEFAULT "",project_id text NOT NULL DEFAULT "",agent_name text NOT NULL DEFAULT "",parent_conversation_id text NOT NULL DEFAULT "",nesting_depth integer NOT NULL DEFAULT 0,battle_id text NOT NULL DEFAULT "",winning_conversation_id text NOT NULL DEFAULT "",not_fully_idle numeric NOT NULL DEFAULT false,killed numeric NOT NULL DEFAULT false,last_user_input_time datetime NOT NULL,last_user_input_step_index integer NOT NULL DEFAULT -1,app_data_dir text NOT NULL DEFAULT "",raw_summary blob,group_id text NOT NULL DEFAULT "",PRIMARY KEY (conversation_id));
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_last_modified_time ON conversation_summaries(last_modified_time);
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_project_id ON conversation_summaries(project_id);
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_group_id ON conversation_summaries(group_id);
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_parent_conversation_id ON conversation_summaries(parent_conversation_id);
PRAGMA user_version=3;`

func ensureSummary(store, conversationID string, options ImportOptions, meta BuildMetadata, workspaceURI, trajectoryID string) error {
	path := filepath.Join(store, "conversation_summaries.db")
	info, statErr := os.Stat(path)
	existingInitialized := statErr == nil && info.Mode().IsRegular() && info.Size() > 0
	if statErr != nil && !errors.Is(statErr, os.ErrNotExist) {
		return statErr
	}
	if existingInitialized {
		// Existing stores must already match the verified generation/profile. Never use
		// initialization SQL (especially PRAGMA user_version) to rewrite an unknown store.
		if err := inspectSummaryDatabase(path); err != nil {
			return err
		}
	}
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return err
	}
	defer db.Close()
	if _, err := db.Exec("PRAGMA journal_mode=WAL"); err != nil {
		return err
	}
	if !existingInitialized {
		if _, err := db.Exec(summarySchema); err != nil {
			return err
		}
	}
	var count int
	if err := db.QueryRow("select count(*) from conversation_summaries where conversation_id=?", conversationID).Scan(&count); err != nil {
		return err
	}
	if count != 0 {
		return verifySummary(store, conversationID, options)
	}
	// Native AGY summaries derive their display label from the preview and keep
	// the relational title empty. A nonempty helper-only title is rewritten by
	// AGY's reconciliation, so do not introduce metadata AGY cannot represent in
	// the native protobuf projection.
	title := ""
	_ = options.Title
	preview := previewText(meta.FirstUserText, 200)
	workspaceJSON, _ := json.Marshal([]string{workspaceURI})
	now := time.Now().UTC()
	nowText := now.Format("2006-01-02 15:04:05.999999999-07:00")
	// AGY reconciles rows whose native protobuf disagrees with the conversation DB
	// into a zero-valued workspace-only summary. Reuse the exact tracked-workspace
	// bytes already published in trajectory_metadata_blob and the exact trajectory ID.
	convDB, convErr := sql.Open("sqlite", filepath.Join(store, "conversations", conversationID+".db"))
	if convErr != nil {
		return convErr
	}
	var trackedWorkspace []byte
	convErr = convDB.QueryRow("select data from trajectory_metadata_blob where id='main'").Scan(&trackedWorkspace)
	closeErr := convDB.Close()
	if convErr != nil {
		return convErr
	}
	if closeErr != nil {
		return closeErr
	}
	rawSummary := rawSummaryProto(preview, meta.StepCount, now, now, now, trajectoryID, workspaceURI, trackedWorkspace, meta.LastUserIndex)
	_, err = db.Exec(`INSERT INTO conversation_summaries(conversation_id,title,preview,step_count,last_modified_time,workspace_uris,status,source,project_id,agent_name,parent_conversation_id,nesting_depth,battle_id,winning_conversation_id,not_fully_idle,killed,last_user_input_time,last_user_input_step_index,app_data_dir,raw_summary,group_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`,
		conversationID, title, preview, meta.StepCount, nowText, string(workspaceJSON), "CASCADE_RUN_STATUS_IDLE", "", projectID, "", "", 0, "", "", 0, 0, nowText, meta.LastUserIndex, "antigravity-cli", rawSummary, "")
	if err != nil {
		return err
	}
	return verifySummary(store, conversationID, options)
}

func previewText(text string, limit int) string {
	if line, _, ok := strings.Cut(text, "\n"); ok {
		text = line
	}
	text = strings.Join(strings.Fields(text), " ")
	if len(text) <= limit {
		return text
	}
	return text[:limit]
}

var errSummaryMissing = errors.New("summary row is missing")
