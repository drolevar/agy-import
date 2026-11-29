package antigravity

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"path/filepath"
	"strings"
	"time"
)

const summarySchema = `CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id text PRIMARY KEY,project_id text,title text,preview text,step_count integer NOT NULL DEFAULT 0,created_at integer NOT NULL DEFAULT 0,last_modified_at integer NOT NULL DEFAULT 0,workspace_uris text,worktree_uri text,summary_type text,last_user_input_step_index integer,is_pinned numeric NOT NULL DEFAULT false,is_archived numeric NOT NULL DEFAULT false,is_hidden numeric NOT NULL DEFAULT false,app_data_dir text,current_execution_state text,last_error_message text,error_count integer NOT NULL DEFAULT 0,conversation_mode text,is_workflow numeric NOT NULL DEFAULT false,parent_conversation_id text,linked_group_ids text,steps_to_compact integer NOT NULL DEFAULT 0,conversation_metadata text,subagent_trajectory_ids text,total_token_count integer NOT NULL DEFAULT 0,raw_summary blob,group_id text,UNIQUE(conversation_id));
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_last_modified_at ON conversation_summaries(last_modified_at);
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_project_id ON conversation_summaries(project_id);
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_group_id ON conversation_summaries(group_id);
CREATE INDEX IF NOT EXISTS idx_conversation_summaries_parent_conversation_id ON conversation_summaries(parent_conversation_id);`

func ensureSummary(store, conversationID string, options ImportOptions, meta BuildMetadata, workspaceURI string) error {
	path := filepath.Join(store, "conversation_summaries.db")
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return err
	}
	defer db.Close()
	if _, err := db.Exec("PRAGMA journal_mode=WAL"); err != nil {
		return err
	}
	if _, err := db.Exec(summarySchema); err != nil {
		return err
	}
	var count int
	if err := db.QueryRow("select count(*) from conversation_summaries where conversation_id=?", conversationID).Scan(&count); err != nil {
		return err
	}
	if count != 0 {
		return nil
	}
	now := time.Now().UTC().Unix()
	title := options.Title
	if title == "" {
		title = previewText(meta.FirstUserText, 96)
	}
	preview := previewText(meta.FirstUserText, 200)
	workspaceJSON, _ := json.Marshal([]string{workspaceURI})
	metadataJSON, _ := json.Marshal(map[string]any{"imported": true, "import_operation_id": options.OperationID})
	_, err = db.Exec(`INSERT INTO conversation_summaries(conversation_id,project_id,title,preview,step_count,created_at,last_modified_at,workspace_uris,worktree_uri,summary_type,last_user_input_step_index,is_pinned,is_archived,is_hidden,app_data_dir,current_execution_state,last_error_message,error_count,conversation_mode,is_workflow,parent_conversation_id,linked_group_ids,steps_to_compact,conversation_metadata,subagent_trajectory_ids,total_token_count,raw_summary,group_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`,
		conversationID, projectID, title, preview, meta.StepCount, now, now, string(workspaceJSON), "", "", meta.LastUserIndex, 0, 0, 0, store, "CASCADE_EXECUTION_STATE_IDLE", "", 0, "UNIFIED", 0, "", "", 0, string(metadataJSON), "", 0, nil, "")
	return err
}

func previewText(text string, limit int) string {
	text = strings.Join(strings.Fields(text), " ")
	if len(text) <= limit {
		return text
	}
	return text[:limit]
}

func writeTranscripts(store, conversationID string, options ImportOptions) error {
	logDir := filepath.Join(store, "brain", conversationID, ".system_generated", "logs")
	if err := writeFileAtomic(filepath.Join(logDir, "transcript.jsonl"), transcriptJSONL(options), 0o644); err != nil {
		return err
	}
	return writeFileAtomic(filepath.Join(logDir, "transcript_full.jsonl"), transcriptJSONL(options), 0o644)
}

func transcriptJSONL(options ImportOptions) []byte {
	var output strings.Builder
	for index, message := range options.Messages {
		record := map[string]any{
			"type":      "text_message",
			"role":      message.Role,
			"text":      message.Text,
			"timestamp": time.Now().UTC().Add(time.Duration(index) * time.Millisecond).Format(time.RFC3339Nano),
		}
		data, _ := json.Marshal(record)
		fmt.Fprintln(&output, string(data))
	}
	return []byte(output.String())
}
