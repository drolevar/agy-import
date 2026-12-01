package antigravity

import (
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"

	_ "modernc.org/sqlite"
)

var errInvalidWire = errors.New("invalid protobuf wire data")

const (
	stepStatusDone          = 3
	stepTypeUserInput       = 14
	stepTypePlannerResponse = 15
	modelGemini31Pro        = 1036
	projectID               = "default-cli-project"
)

type ImportMessage struct {
	Role string
	Text string
}

type BuildInput struct {
	ConversationID string
	TrajectoryID   string
	ExecutionID    string
	InitializeID   string
	Workspace      string
	WorkspaceURI   string
	Messages       []ImportMessage
	StartedAt      time.Time
}

type BuildMetadata struct {
	StepCount          int
	LastUserIndex      int
	LastAssistantIndex int
	FirstUserText      string
}

func BuildConversationDatabase(input BuildInput, dir string) (string, BuildMetadata, error) {
	if input.ConversationID == "" || input.TrajectoryID == "" || input.ExecutionID == "" || input.InitializeID == "" {
		return "", BuildMetadata{}, errors.New("conversation, trajectory, execution, and initialization IDs are required")
	}
	if len(input.Messages) == 0 {
		return "", BuildMetadata{}, errors.New("at least one message is required")
	}
	path := filepath.Join(dir, "conversation.db")
	dsn := fmt.Sprintf("file:%s", filepath.ToSlash(path))
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return "", BuildMetadata{}, err
	}
	defer db.Close()
	for _, pragma := range []string{"PRAGMA page_size=32768", "PRAGMA journal_mode=WAL"} {
		if _, err := db.Exec(pragma); err != nil {
			return "", BuildMetadata{}, err
		}
	}
	schema := `CREATE TABLE trajectory_meta (trajectory_id text,cascade_id text,trajectory_type integer,source integer,PRIMARY KEY (trajectory_id));
CREATE TABLE steps (idx integer,step_type integer NOT NULL DEFAULT 0,status integer NOT NULL DEFAULT 0,has_subtrajectory numeric NOT NULL DEFAULT false,metadata blob,error_details blob,permissions blob,task_details blob,render_info blob,step_payload blob,step_format integer NOT NULL DEFAULT 0,PRIMARY KEY (idx));
CREATE INDEX idx_steps_status ON steps(status);
CREATE INDEX idx_steps_step_type ON steps(step_type);
CREATE TABLE gen_metadata (idx integer,data blob,size integer NOT NULL DEFAULT 0,PRIMARY KEY (idx));
CREATE TABLE executor_metadata (idx integer,data blob,PRIMARY KEY (idx));
CREATE TABLE parent_references (idx integer,data blob,PRIMARY KEY (idx));
CREATE TABLE trajectory_metadata_blob (id text DEFAULT "main",data blob,PRIMARY KEY (id));
CREATE TABLE battle_mode_infos (idx integer,data blob,PRIMARY KEY (idx));`
	if _, err := db.Exec(schema); err != nil {
		return "", BuildMetadata{}, err
	}
	if _, err := db.Exec("INSERT INTO trajectory_meta VALUES(?,?,4,17)", input.TrajectoryID, input.ConversationID); err != nil {
		return "", BuildMetadata{}, err
	}
	meta := BuildMetadata{LastUserIndex: -1, LastAssistantIndex: -1}
	stepTime := input.StartedAt
	if stepTime.IsZero() {
		stepTime = time.Now().UTC()
	}
	for index, message := range input.Messages {
		var stepType int
		var payload []byte
		var source int
		if message.Role == "user" {
			stepType, source = stepTypeUserInput, 4
			payload = concat(fieldText(2, message.Text))
			if meta.FirstUserText == "" {
				meta.FirstUserText = message.Text
			}
			meta.LastUserIndex = index
		} else if message.Role == "assistant" {
			stepType, source = stepTypePlannerResponse, 2
			payload = concat(fieldText(1, message.Text), fieldText(6, input.ExecutionID), fieldText(8, message.Text), fieldVarint(12, 2))
			meta.LastAssistantIndex = index
		} else {
			return "", BuildMetadata{}, fmt.Errorf("unsupported message role %q", message.Role)
		}
		metadata := stepMetadata(stepTime.Add(time.Duration(index)*time.Millisecond), source, input.ExecutionID, input.TrajectoryID, input.ConversationID, index)
		outer := concat(fieldVarint(1, uint64(stepType)), fieldVarint(4, stepStatusDone), fieldBytes(5, metadata))
		payloadField := 19
		if stepType == stepTypePlannerResponse {
			payloadField = 20
		}
		outer = append(outer, fieldBytes(payloadField, payload)...)
		if _, err := db.Exec("INSERT INTO steps(idx,step_type,status,has_subtrajectory,metadata,step_payload,step_format) VALUES(?,?,?,0,?,?,0)", index, stepType, stepStatusDone, metadata, outer); err != nil {
			return "", BuildMetadata{}, err
		}
		meta.StepCount++
	}
	lastAssistant := meta.LastAssistantIndex
	if lastAssistant < 0 {
		lastAssistant = 0
	}
	chatModel := fieldVarint(3, modelGemini31Pro)
	generator := concat(fieldBytes(2, varint(uint64(lastAssistant))), fieldText(4, input.ExecutionID), fieldBytes(1, chatModel))
	if _, err := db.Exec("INSERT INTO gen_metadata(idx,data,size) VALUES(0,?,0)", generator); err != nil {
		return "", BuildMetadata{}, err
	}
	executor := concat(fieldVarint(1, 4), fieldVarint(2, 1), fieldVarint(3, uint64(max(0, meta.StepCount-1))), fieldText(9, input.ExecutionID))
	if _, err := db.Exec("INSERT INTO executor_metadata(idx,data) VALUES(0,?)", executor); err != nil {
		return "", BuildMetadata{}, err
	}
	workspaceMetadata := concat(fieldText(1, input.WorkspaceURI), fieldText(3, ""))
	trajectoryMetadata := concat(fieldBytes(1, workspaceMetadata), fieldBytes(2, timestampProto(stepTime)), fieldText(3, input.InitializeID), fieldText(6, input.ConversationID), fieldText(7, input.WorkspaceURI), fieldText(18, projectID), fieldVarint(25, 2))
	if _, err := db.Exec("INSERT INTO trajectory_metadata_blob(id,data) VALUES('main',?)", trajectoryMetadata); err != nil {
		return "", BuildMetadata{}, err
	}
	if _, err := db.Exec("PRAGMA user_version=1"); err != nil {
		return "", BuildMetadata{}, err
	}
	var integrity string
	if err := db.QueryRow("PRAGMA integrity_check").Scan(&integrity); err != nil || integrity != "ok" {
		return "", BuildMetadata{}, fmt.Errorf("generated database integrity=%q err=%v", integrity, err)
	}
	if err := db.Close(); err != nil {
		return "", BuildMetadata{}, err
	}
	// Close WAL sidecars into the main image so publication is one regular file.
	for _, suffix := range []string{"-wal", "-shm"} {
		_ = os.Remove(path + suffix)
	}
	return path, meta, nil
}

func timestampProto(value time.Time) []byte {
	return concat(fieldVarint(1, uint64(value.Unix())), fieldVarint(2, uint64(value.Nanosecond())))
}

func stepMetadata(created time.Time, source int, executionID, trajectoryID, conversationID string, index int) []byte {
	sourceInfo := concat(fieldText(1, trajectoryID), fieldVarint(2, uint64(index)), fieldText(4, conversationID))
	return concat(fieldBytes(1, timestampProto(created)), fieldVarint(3, uint64(source)), fieldText(12, executionID), fieldBytes(20, sourceInfo), fieldBytes(32, timestampProto(created)))
}

func max(a, b int) int {
	if a > b {
		return a
	}
	return b
}
