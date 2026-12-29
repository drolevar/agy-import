package antigravity

import (
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

// Target is one exact certified AGY linux/amd64 build; no ranges are allowed.
type Target struct {
	Version string
	SHA256  string
}

var Targets = []Target{
	{Version: "1.6.3", SHA256: "a62a01d46bbcd45ddc9a22cb67c187fcf1691158fb0a8eeb4b445146943c7feb"},
	{Version: "1.6.2", SHA256: "d44ab3fb5911bb0d5cf11ec64b53c6bb5f53d2958b01431c99ab3c3750052fab"},
	{Version: "1.6.1", SHA256: "93a2c733b736b700109b4efe9455e553fd97727d69f3dd3974cda0229b899a57"},
	{Version: "1.6.0", SHA256: "46f8a7a8ecf450c1beab8af0efc0de1093f910f87eb057f650952a74ded674df"},
	{Version: "1.5.32", SHA256: "810cd92324540c2299b72c291ff4fb10c2f688aa7cfbd4291be5ec030aec41a0"},
	{Version: "1.5.31", SHA256: "e7d3e36a732ab4feca4021f6443ed154999314ae6674a250c7fee2c8acb05aec"},
	{Version: "1.5.30", SHA256: "54665b3dac7445b08a0c2807e6db12de03ff5872e3d3adb59f8a0a8b1ead9c78"},
	{Version: "1.5.29", SHA256: "1cb441ddb6f4dd38e8c3a1e1bf1e11b9509da7a2deac5d1e9bba9de27111a608"},
	{Version: "1.5.28", SHA256: "ac7c7ffdd49aad6a38cf7c71177782c29d2e8d6d7c7508951ba8674cca3dfb16"},
	{Version: "1.5.27", SHA256: "fc82b2d1a2bd7e70eca6aca6e77094cc05026be44ded2de33019f5cb5749ae10"},
	{Version: "1.5.26", SHA256: "e3750a6a1ff2fe9270e1ba85fecb3299e425aea6c372b8cc3ae4781803c83d82"},
	{Version: "1.5.25", SHA256: "f3eb9b40b736feb411c086e41f2bb314af91470c60d4fe1973125482f983e449"},
	{Version: "1.5.24", SHA256: "4ac9bb6eb4814e0e9ecaa24b0b053214274cf17913e0395b288ed787f7fb29b9"},
	{Version: "1.5.23", SHA256: "df8abb2cbdec63537fef6ff2dc4b9cc5791b5de73630dfcc0e6c83339d18d6c9"},
	{Version: "1.5.22", SHA256: "315ce537334df8812d7936b417e2e1adb6327fd4671b1826227b954b8163fb7f"},
	{Version: "1.5.21", SHA256: "e8f95b916fc56ee3f79a00c246532cd38657735b1b7ae71a84a9933fbbc09813"},
	{Version: "1.5.20", SHA256: "f4fd2a6b777d25a19f08a48c6959908fd1fbb3bd63d918d4937ae8f925e59b48"},
	{Version: "1.5.18", SHA256: "7c96ad8c944c1a8d195ca34d2041a3d74d5166c96662b52183b748a3c455d52f"},
}

type ImportOptions struct {
	OperationID string
	Digest      string
	Workspace   string
	Title       string
	Messages    []ImportMessage
	Truncated   bool
	Redacted    bool
	DryRun      bool
	Store       string
	AGYPath     string
}

type Result struct {
	Status          string
	ConversationID  string
	Workspace       string
	DatabasePath    string
	TranscriptPath  string
	MessagesWritten int
	Warnings        []Warning
	ErrorCode       string
	ErrorMessage    string
	Outcome         string
}

type Warning struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type journal struct {
	OperationID    string `json:"operation_id"`
	Digest         string `json:"digest"`
	ConversationID string `json:"conversation_id"`
	TrajectoryID   string `json:"trajectory_id"`
	ExecutionID    string `json:"execution_id"`
	InitializeID   string `json:"initialize_id"`
	State          string `json:"state"`
	Phase          string `json:"phase,omitempty"`
	CreatedAt      string `json:"created_at"`
	UpdatedAt      string `json:"updated_at,omitempty"`
}

func Install(options ImportOptions) Result {
	return installWithValidation(options, true)
}

func installWithValidation(options ImportOptions, validateTarget bool) Result {
	if validateTarget {
		if err := ValidateTarget(options.AGYPath); err != nil {
			return failure("unsupported_target", err.Error(), "not_started")
		}
	}
	store, err := storeDir(options.Store)
	if err != nil {
		return failure("invalid_request", err.Error(), "not_started")
	}
	if err := InspectStore(store); err != nil {
		return failure("unsupported_target", err.Error(), "not_started")
	}
	if validateTarget && nativeWriterActive(options.AGYPath) {
		return failure("target_busy", "an active native agy/antigravity process cannot be excluded from the destination store", "not_started")
	}
	if options.DryRun {
		return Result{Status: "planned", Workspace: options.Workspace, MessagesWritten: len(options.Messages), Warnings: warningsFor(options)}
	}

	unlock, err := acquireImportLock(store)
	if err != nil {
		return failure("target_busy", err.Error(), "not_started")
	}
	defer unlock()
	if validateTarget && nativeWriterActive(options.AGYPath) {
		return failure("target_busy", "a native agy/antigravity process started before publication could be serialized", "not_started")
	}
	if err := os.MkdirAll(filepath.Join(store, "conversations"), 0o755); err != nil {
		return writeFailure(err)
	}
	if err := os.MkdirAll(filepath.Join(store, ".agy-import-operations"), 0o755); err != nil {
		return writeFailure(err)
	}

	key := sha256.Sum256([]byte(options.OperationID))
	journalPath := filepath.Join(store, ".agy-import-operations", hex.EncodeToString(key[:])+".json")
	existing, err := readJournal(journalPath)
	if err != nil {
		if !errors.Is(err, os.ErrNotExist) {
			return failure("write_failed", "the existing operation journal is unreadable or malformed; refusing to allocate a replacement identity", "uncertain")
		}
		record := journal{
			OperationID: options.OperationID, Digest: options.Digest,
			ConversationID: uuid(), TrajectoryID: uuid(), ExecutionID: uuid(), InitializeID: uuid(),
			State: "started", Phase: "reserved", CreatedAt: time.Now().UTC().Format(time.RFC3339Nano),
		}
		if err := writeJournal(journalPath, record); err != nil {
			return writeFailure(err)
		}
		return publishOrReconcile(store, record, journalPath, options)
	}
	if existing.Digest != options.Digest {
		return failure("operation_conflict", "the operation ID was already used for a different semantic import request", "not_started")
	}
	if existing.State == "completed" {
		if err := ensureTranscripts(store, existing.ConversationID, options); err != nil {
			return failure("write_failed", err.Error(), "uncertain")
		}
		result := verifyImported(store, existing, options)
		if result.Status == "created" {
			result.Status = "already_exists"
		}
		return result
	}
	return publishOrReconcile(store, existing, journalPath, options)
}

func publishOrReconcile(store string, record journal, journalPath string, options ImportOptions) Result {
	workspaceURI := fileURI(options.Workspace)
	dbPath := filepath.Join(store, "conversations", record.ConversationID+".db")
	if _, err := os.Stat(dbPath); errors.Is(err, os.ErrNotExist) {
		staging, err := os.MkdirTemp("", "agy-import-build-*")
		if err != nil {
			return writeFailure(err)
		}
		defer os.RemoveAll(staging)
		built, _, err := BuildConversationDatabase(BuildInput{
			ConversationID: record.ConversationID, TrajectoryID: record.TrajectoryID,
			ExecutionID: record.ExecutionID, InitializeID: record.InitializeID,
			Workspace: options.Workspace, WorkspaceURI: workspaceURI,
			Messages: options.Messages, StartedAt: time.Now().UTC(),
		}, staging)
		if err != nil {
			return failure("write_failed", err.Error(), "not_started")
		}
		if err := publishFileIfAbsent(built, dbPath); err != nil {
			if errors.Is(err, os.ErrExist) {
				return failure("write_failed", "conversation ID collision with non-owned existing conversation", "uncertain")
			}
			return writeFailure(err)
		}
		record.Phase = "database_published"
		if err := writeJournal(journalPath, record); err != nil {
			return writeFailure(err)
		}
	} else if err != nil {
		return writeFailure(err)
	}
	if err := verifyOwnedDatabase(store, record, options); err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}

	meta := importMetadata(options.Messages)
	if err := ensureSummary(store, record.ConversationID, options, meta, workspaceURI, record.TrajectoryID); err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}
	record.Phase = "summary_published"
	if err := writeJournal(journalPath, record); err != nil {
		return writeFailure(err)
	}

	if err := ensureTranscripts(store, record.ConversationID, options); err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}
	record.Phase = "transcripts_published"
	if err := writeJournal(journalPath, record); err != nil {
		return writeFailure(err)
	}

	if err := ensureJetboxSummary(store, record.ConversationID, workspaceURI); err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}
	record.Phase = "jetbox_published"
	if err := writeJournal(journalPath, record); err != nil {
		return writeFailure(err)
	}

	result := verifyImported(store, record, options)
	if result.Status == "error" {
		return result
	}
	record.State = "completed"
	record.Phase = "verified"
	if err := writeJournal(journalPath, record); err != nil {
		return writeFailure(err)
	}
	return result
}

func importMetadata(messages []ImportMessage) BuildMetadata {
	meta := BuildMetadata{LastUserIndex: -1, LastAssistantIndex: -1, StepCount: len(messages)}
	for index, message := range messages {
		if message.Role == "user" {
			if meta.FirstUserText == "" {
				meta.FirstUserText = message.Text
			}
			meta.LastUserIndex = index
		} else if message.Role == "assistant" {
			meta.LastAssistantIndex = index
		}
	}
	return meta
}

func verifyImported(store string, record journal, options ImportOptions) Result {
	if err := verifyOwnedDatabase(store, record, options); err != nil {
		return failure("verification_failed", err.Error(), "uncertain")
	}
	if err := verifyTranscript(store, record.ConversationID, options.Messages); err != nil {
		return failure("verification_failed", err.Error(), "uncertain")
	}
	if err := verifySummary(store, record.ConversationID, options); err != nil {
		return failure("verification_failed", err.Error(), "uncertain")
	}
	if err := verifyJetboxSummary(store, record.ConversationID, fileURI(options.Workspace)); err != nil {
		return failure("verification_failed", err.Error(), "uncertain")
	}
	dbPath := filepath.Join(store, "conversations", record.ConversationID+".db")
	transcript := transcriptPath(store, record.ConversationID)
	return Result{Status: "created", ConversationID: record.ConversationID, Workspace: options.Workspace, DatabasePath: dbPath, TranscriptPath: transcript, MessagesWritten: len(options.Messages), Warnings: warningsFor(options)}
}

func verifyOwnedDatabase(store string, record journal, options ImportOptions) error {
	dbPath := filepath.Join(store, "conversations", record.ConversationID+".db")
	db, err := sql.Open("sqlite", sqliteReadOnlyURI(dbPath))
	if err != nil {
		return err
	}
	defer db.Close()
	var trajectoryID string
	if err := db.QueryRow("select trajectory_id from trajectory_meta where cascade_id=?", record.ConversationID).Scan(&trajectoryID); err != nil {
		return fmt.Errorf("owned trajectory identity is missing: %w", err)
	}
	if trajectoryID != record.TrajectoryID {
		return errors.New("owned trajectory identity does not match the operation journal")
	}
	var count int
	if err := db.QueryRow("select count(*) from steps").Scan(&count); err != nil {
		return err
	}
	if count < len(options.Messages) {
		return fmt.Errorf("conversation has %d steps, fewer than the %d imported steps", count, len(options.Messages))
	}
	for index, message := range options.Messages {
		var stepType, status int
		var payload []byte
		if err := db.QueryRow("select step_type,status,step_payload from steps where idx=?", index).Scan(&stepType, &status, &payload); err != nil {
			return fmt.Errorf("imported step %d is missing: %w", index, err)
		}
		wantType := stepTypeUserInput
		if message.Role == "assistant" {
			wantType = stepTypePlannerResponse
		}
		if stepType != wantType || status != stepStatusDone {
			return fmt.Errorf("imported step %d has type/status %d/%d", index, stepType, status)
		}
		text, err := decodeStepText(stepType, payload)
		if err != nil {
			return fmt.Errorf("imported step %d cannot be decoded: %w", index, err)
		}
		if text != message.Text {
			return fmt.Errorf("imported step %d text does not round-trip exactly", index)
		}
	}
	return nil
}

func decodeStepText(stepType int, outer []byte) (string, error) {
	fields, err := parseWire(outer)
	if err != nil {
		return "", err
	}
	payloadField := 19
	textField := 2
	if stepType == stepTypePlannerResponse {
		payloadField = 20
		textField = 1
	}
	for _, field := range fields {
		if field.number != payloadField || field.wire != 2 {
			continue
		}
		inner, err := parseWire(field.bytes)
		if err != nil {
			return "", err
		}
		for _, item := range inner {
			if item.number == textField && item.wire == 2 {
				return string(item.bytes), nil
			}
		}
	}
	return "", errors.New("step payload text is missing")
}

type transcriptRecord struct {
	StepIndex int    `json:"step_index"`
	Source    string `json:"source"`
	Type      string `json:"type"`
	Status    string `json:"status"`
	CreatedAt string `json:"created_at"`
	Content   string `json:"content"`
}

func verifyTranscript(store, conversationID string, messages []ImportMessage) error {
	for _, path := range []string{transcriptPath(store, conversationID), shallowTranscriptPath(store, conversationID)} {
		if err := verifyTranscriptFile(path, messages); err != nil {
			return err
		}
	}
	return nil
}

func verifyTranscriptFile(path string, messages []ImportMessage) error {
	records, err := readTranscriptRecords(path)
	if err != nil {
		return err
	}
	if len(records) < len(messages) {
		return fmt.Errorf("transcript has %d records, fewer than the %d imported messages", len(records), len(messages))
	}
	for index, message := range messages {
		wantType := "USER_INPUT"
		if message.Role == "assistant" {
			wantType = "PLANNER_RESPONSE"
		}
		record := records[index]
		if record.Type != wantType || record.Status != "DONE" || record.Content != message.Text {
			return fmt.Errorf("transcript record %d does not round-trip the imported role/text exactly", index)
		}
	}
	return nil
}

func readTranscriptRecords(path string) ([]transcriptRecord, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var records []transcriptRecord
	for lineNumber, line := range strings.Split(strings.TrimSuffix(string(data), "\n"), "\n") {
		if line == "" {
			continue
		}
		var record transcriptRecord
		if err := json.Unmarshal([]byte(line), &record); err != nil {
			return nil, fmt.Errorf("transcript line %d is malformed: %w", lineNumber+1, err)
		}
		records = append(records, record)
	}
	return records, nil
}

func verifySummary(store, conversationID string, options ImportOptions) error {
	db, err := sql.Open("sqlite", sqliteReadOnlyURI(filepath.Join(store, "conversation_summaries.db")))
	if err != nil {
		return err
	}
	defer db.Close()
	var stepCount int
	var workspaceJSON string
	if err := db.QueryRow("select step_count,workspace_uris from conversation_summaries where conversation_id=?", conversationID).Scan(&stepCount, &workspaceJSON); err != nil {
		return fmt.Errorf("summary row is missing: %w", err)
	}
	if stepCount < len(options.Messages) {
		return fmt.Errorf("summary step count %d is smaller than the imported prefix %d", stepCount, len(options.Messages))
	}
	if !strings.Contains(workspaceJSON, fileURI(options.Workspace)) {
		return errors.New("summary workspace does not match the operation workspace")
	}
	return nil
}

func warningsFor(options ImportOptions) []Warning {
	warnings := make([]Warning, 0, 2)
	if options.Truncated {
		warnings = append(warnings, Warning{Code: "truncated_history", Message: "The source history is explicitly marked truncated."})
	}
	if options.Redacted {
		warnings = append(warnings, Warning{Code: "redacted_history", Message: "The source history is explicitly marked redacted."})
	}
	return warnings
}

func ValidateTarget(binary string) error {
	if runtime.GOOS != "linux" || runtime.GOARCH != "amd64" {
		return fmt.Errorf("this helper release certifies only linux/amd64; current target is %s/%s", runtime.GOOS, runtime.GOARCH)
	}
	path := binary
	if path == "" {
		var err error
		path, err = exec.LookPath("agy")
		if err != nil {
			path, err = exec.LookPath("antigravity")
		}
		if err != nil {
			return errors.New("agy/antigravity executable was not found")
		}
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err == nil {
		path = resolved
	}
	file, err := os.Open(path)
	if err != nil {
		return err
	}
	hash := sha256.New()
	if _, err := io.Copy(hash, file); err != nil {
		file.Close()
		return err
	}
	file.Close()
	digest := hex.EncodeToString(hash.Sum(nil))
	var target *Target
	for i := range Targets {
		if Targets[i].SHA256 == digest {
			target = &Targets[i]
		}
	}
	if target == nil {
		return fmt.Errorf("effective agy executable digest is not a certified linux/amd64 digest")
	}
	command := exec.Command(path, "--version")
	command.Env = append(os.Environ(), "AGY_CLI_DISABLE_AUTO_UPDATE=true")
	output, err := command.CombinedOutput()
	if err != nil || strings.TrimSpace(string(output)) != target.Version {
		return fmt.Errorf("effective agy executable did not report exact expected version %s", target.Version)
	}
	return nil
}

func storeDir(explicit string) (string, error) {
	if explicit != "" {
		return filepath.Abs(explicit)
	}
	if home := os.Getenv("ANTIGRAVITY_HOME"); home != "" {
		absolute, err := filepath.Abs(home)
		if err != nil {
			return "", err
		}
		return filepath.Join(absolute, "antigravity-cli"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".gemini", "antigravity-cli"), nil
}

func InspectStore(store string) error {
	entries, err := os.ReadDir(store)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	_ = entries
	summaryPath := filepath.Join(store, "conversation_summaries.db")
	if info, err := os.Stat(summaryPath); err == nil && info.Mode().IsRegular() {
		if err := inspectSummaryDatabase(summaryPath); err != nil {
			return fmt.Errorf("unsupported existing summary store: %w", err)
		}
	} else if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	conversations := filepath.Join(store, "conversations")
	if entries, err := os.ReadDir(conversations); err == nil {
		for _, entry := range entries {
			if entry.IsDir() || !strings.HasSuffix(entry.Name(), ".db") {
				continue
			}
			if err := inspectConversationDatabase(filepath.Join(conversations, entry.Name())); err != nil {
				return fmt.Errorf("unsupported existing conversation store %s: %w", entry.Name(), err)
			}
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	jetbox := filepath.Join(store, "jetbox_summaries_proto.pb")
	if info, err := os.Stat(jetbox); err == nil && info.Mode().IsRegular() {
		data, err := os.ReadFile(jetbox)
		if err != nil {
			return err
		}
		if _, err := parseWire(data); err != nil {
			return fmt.Errorf("unsupported shared Jetbox metadata: %w", err)
		}
	} else if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}

func inspectSummaryDatabase(path string) error {
	db, cleanup, err := openSQLiteSnapshot(path)
	if err != nil {
		return err
	}
	defer cleanup()
	defer db.Close()
	var userVersion int
	if err := db.QueryRow("pragma user_version").Scan(&userVersion); err != nil {
		return err
	}
	if userVersion != 3 {
		return fmt.Errorf("unsupported summary SQLite user_version %d", userVersion)
	}
	var triggerCount int
	if err := db.QueryRow("select count(*) from sqlite_master where type='trigger'").Scan(&triggerCount); err != nil {
		return err
	}
	if triggerCount != 0 {
		return fmt.Errorf("unsupported summary store has %d triggers", triggerCount)
	}
	var tableSQL string
	if err := db.QueryRow("select sql from sqlite_master where type='table' and name='conversation_summaries'").Scan(&tableSQL); err != nil {
		return fmt.Errorf("required table conversation_summaries is missing: %w", err)
	}
	upperSQL := strings.ToUpper(tableSQL)
	for _, forbidden := range []string{"CHECK", "FOREIGN KEY", "UNIQUE", "GENERATED"} {
		if strings.Contains(upperSQL, forbidden) {
			return fmt.Errorf("unsupported summary table constraint %s", forbidden)
		}
	}
	expected := []struct{ name, typ string }{
		{"conversation_id", "text"}, {"title", "text"}, {"preview", "text"}, {"step_count", "integer"}, {"last_modified_time", "datetime"}, {"workspace_uris", "text"}, {"status", "text"}, {"source", "text"}, {"project_id", "text"}, {"agent_name", "text"}, {"parent_conversation_id", "text"}, {"nesting_depth", "integer"}, {"battle_id", "text"}, {"winning_conversation_id", "text"}, {"not_fully_idle", "numeric"}, {"killed", "numeric"}, {"last_user_input_time", "datetime"}, {"last_user_input_step_index", "integer"}, {"app_data_dir", "text"}, {"raw_summary", "blob"}, {"group_id", "text"},
	}
	rows, err := db.Query("select name,type from pragma_table_info('conversation_summaries') order by cid")
	if err != nil {
		return err
	}
	defer rows.Close()
	actual := []struct{ name, typ string }{}
	for rows.Next() {
		var column struct{ name, typ string }
		if err := rows.Scan(&column.name, &column.typ); err != nil {
			return err
		}
		actual = append(actual, column)
	}
	if err := rows.Err(); err != nil {
		return err
	}
	if len(actual) != len(expected) {
		return fmt.Errorf("unsupported summary column profile: got %d columns, expected %d", len(actual), len(expected))
	}
	for index := range expected {
		if actual[index].name != expected[index].name || !strings.EqualFold(actual[index].typ, expected[index].typ) {
			return fmt.Errorf("unsupported summary column %d: got %s %s, expected %s %s", index, actual[index].name, actual[index].typ, expected[index].name, expected[index].typ)
		}
	}
	return nil
}

func inspectConversationDatabase(path string) error {
	db, cleanup, err := openSQLiteSnapshot(path)
	if err != nil {
		return err
	}
	defer cleanup()
	defer db.Close()
	var userVersion int
	if err := db.QueryRow("pragma user_version").Scan(&userVersion); err != nil {
		return err
	}
	if userVersion != 1 {
		return fmt.Errorf("unsupported SQLite user_version %d", userVersion)
	}
	for table, columns := range map[string][]string{
		"trajectory_meta":          {"trajectory_id", "cascade_id", "trajectory_type", "source"},
		"steps":                    {"idx", "step_type", "status", "metadata", "step_payload", "step_format"},
		"gen_metadata":             {"idx", "data"},
		"executor_metadata":        {"idx", "data"},
		"trajectory_metadata_blob": {"id", "data"},
	} {
		if err := requireTableColumns(db, table, columns); err != nil {
			return err
		}
	}
	return nil
}

func requireTableColumns(db *sql.DB, table string, required []string) error {
	rows, err := db.Query("select name from pragma_table_info(?)", table)
	if err != nil {
		return err
	}
	defer rows.Close()
	present := map[string]bool{}
	for rows.Next() {
		var name string
		if err := rows.Scan(&name); err != nil {
			return err
		}
		present[name] = true
	}
	if err := rows.Err(); err != nil {
		return err
	}
	if len(present) == 0 {
		return fmt.Errorf("required table %s is missing", table)
	}
	for _, column := range required {
		if !present[column] {
			return fmt.Errorf("required column %s.%s is missing", table, column)
		}
	}
	return nil
}

func copyFileContents(source, destination string) error {
	in, err := os.Open(source)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(destination, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	_, copyErr := io.Copy(out, in)
	closeErr := out.Close()
	if copyErr != nil {
		return copyErr
	}
	return closeErr
}

func openSQLiteSnapshot(path string) (*sql.DB, func(), error) {
	tmp, err := os.MkdirTemp("", "agy-import-sqlite-inspect-")
	if err != nil {
		return nil, func() {}, err
	}
	cleanup := func() { _ = os.RemoveAll(tmp) }
	base := filepath.Base(path)
	snapshot := filepath.Join(tmp, base)
	if err := copyFileContents(path, snapshot); err != nil {
		cleanup()
		return nil, func() {}, err
	}
	for _, suffix := range []string{"-wal", "-shm"} {
		source := path + suffix
		if _, err := os.Stat(source); err == nil {
			if err := copyFileContents(source, snapshot+suffix); err != nil {
				cleanup()
				return nil, func() {}, err
			}
		} else if !errors.Is(err, os.ErrNotExist) {
			cleanup()
			return nil, func() {}, err
		}
	}
	// Inspect the disposable byte-for-byte copy as a normal SQLite database so WAL
	// recovery sees copied sidecars. Any recovery writes affect only this temporary
	// snapshot; immutable=1 is never applied to the live store.
	db, err := sql.Open("sqlite", snapshot)
	if err != nil {
		cleanup()
		return nil, func() {}, err
	}
	return db, cleanup, nil
}

func sqliteReadOnlyURI(path string) string {
	return (&url.URL{Scheme: "file", Path: filepath.ToSlash(path), RawQuery: "mode=ro"}).String()
}

func nativeWriterActive(binary string) bool {
	if runtime.GOOS != "linux" {
		return false
	}
	path := binary
	if path == "" {
		var err error
		path, err = exec.LookPath("agy")
		if err != nil {
			path, err = exec.LookPath("antigravity")
		}
		if err != nil {
			return false
		}
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err == nil {
		path = resolved
	}
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return false
	}
	self := os.Getpid()
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		var pid int
		if _, err := fmt.Sscanf(entry.Name(), "%d", &pid); err != nil || pid == self {
			continue
		}
		exe, err := os.Readlink(filepath.Join("/proc", entry.Name(), "exe"))
		if err != nil {
			continue
		}
		if exe == path || filepath.Base(exe) == "agy" || filepath.Base(exe) == "antigravity" {
			return true
		}
	}
	return false
}

func transcriptPath(store, id string) string {
	return filepath.Join(store, "brain", id, ".system_generated", "logs", "transcript_full.jsonl")
}

func shallowTranscriptPath(store, id string) string {
	return filepath.Join(store, "brain", id, ".system_generated", "logs", "transcript.jsonl")
}

func fileURI(path string) string {
	return (&url.URL{Scheme: "file", Path: filepath.ToSlash(path)}).String()
}

func uuid() string {
	var value [16]byte
	if _, err := rand.Read(value[:]); err != nil {
		panic(err)
	}
	value[6] = (value[6] & 0x0f) | 0x40
	value[8] = (value[8] & 0x3f) | 0x80
	return fmt.Sprintf("%08x-%04x-%04x-%04x-%012x", value[0:4], value[4:6], value[6:8], value[8:10], value[10:16])
}

func failure(code, message, outcome string) Result {
	return Result{Status: "error", ErrorCode: code, ErrorMessage: message, Outcome: outcome}
}
func writeFailure(err error) Result { return failure("write_failed", err.Error(), "uncertain") }

func readJournal(path string) (journal, error) {
	var result journal
	data, err := os.ReadFile(path)
	if err != nil {
		return result, err
	}
	if err := json.Unmarshal(data, &result); err != nil {
		return result, err
	}
	if result.OperationID == "" || result.Digest == "" || result.ConversationID == "" || result.TrajectoryID == "" || result.ExecutionID == "" || result.InitializeID == "" || result.State == "" {
		return result, errors.New("operation journal is missing required identity fields")
	}
	return result, nil
}

func writeJournal(path string, record journal) error {
	record.UpdatedAt = time.Now().UTC().Format(time.RFC3339Nano)
	return writeFileAtomic(path, mustJSON(record), 0o644)
}

func mustJSON(value any) []byte {
	data, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		panic(err)
	}
	return append(data, '\n')
}

func writeFileAtomic(path string, data []byte, mode os.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	temp, err := os.CreateTemp(filepath.Dir(path), ".tmp-*")
	if err != nil {
		return err
	}
	tempName := temp.Name()
	defer os.Remove(tempName)
	if err := temp.Chmod(mode); err != nil {
		temp.Close()
		return err
	}
	if _, err := temp.Write(data); err != nil {
		temp.Close()
		return err
	}
	if err := temp.Sync(); err != nil {
		temp.Close()
		return err
	}
	if err := temp.Close(); err != nil {
		return err
	}
	return os.Rename(tempName, path)
}

func publishFileIfAbsent(source, destination string) error {
	input, err := os.Open(source)
	if err != nil {
		return err
	}
	defer input.Close()
	if err := os.MkdirAll(filepath.Dir(destination), 0o755); err != nil {
		return err
	}
	temp, err := os.CreateTemp(filepath.Dir(destination), ".publish-*")
	if err != nil {
		return err
	}
	tempName := temp.Name()
	defer os.Remove(tempName)
	if _, err := io.Copy(temp, input); err != nil {
		temp.Close()
		return err
	}
	if err := temp.Sync(); err != nil {
		temp.Close()
		return err
	}
	if err := temp.Close(); err != nil {
		return err
	}
	if err := os.Link(tempName, destination); err != nil {
		return err
	}
	return nil
}

func ensureJetboxSummary(store, conversationID, workspaceURI string) error {
	if err := verifyJetboxSummary(store, conversationID, workspaceURI); err == nil {
		return nil
	}
	return updateJetboxSummaries(store, conversationID, workspaceURI)
}

func verifyJetboxSummary(store, conversationID, workspaceURI string) error {
	path := filepath.Join(store, "jetbox_summaries_proto.pb")
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	fields, err := parseWire(data)
	if err != nil {
		return err
	}
	for _, field := range fields {
		if field.number != 1 || field.wire != 2 {
			continue
		}
		inner, err := parseWire(field.bytes)
		if err != nil {
			return err
		}
		keyMatches := false
		var value []byte
		for _, item := range inner {
			if item.number == 1 && item.wire == 2 && string(item.bytes) == conversationID {
				keyMatches = true
			}
			if item.number == 2 && item.wire == 2 {
				value = item.bytes
			}
		}
		if !keyMatches {
			continue
		}
		valueFields, err := parseWire(value)
		if err != nil {
			return err
		}
		hasStepCount := false
		hasTrajectoryIdentity := false
		trackedWorkspaceMatches := false
		workspaceMatches := false
		for _, valueField := range valueFields {
			switch {
			case valueField.number == 2 && valueField.wire == 0:
				hasStepCount = true
			case valueField.number == 4 && valueField.wire == 2 && len(valueField.bytes) == 36:
				hasTrajectoryIdentity = true
			case valueField.number == 9 && valueField.wire == 2:
				metadataFields, err := parseWire(valueField.bytes)
				if err != nil {
					return err
				}
				for _, metadataField := range metadataFields {
					if metadataField.number == 1 && metadataField.wire == 2 && string(metadataField.bytes) == workspaceURI {
						workspaceMatches = true
					}
				}
			case valueField.number == 17 && valueField.wire == 2:
				trackedFields, err := parseWire(valueField.bytes)
				if err != nil {
					return err
				}
				for _, trackedField := range trackedFields {
					if trackedField.number == 6 && trackedField.wire == 2 && string(trackedField.bytes) == conversationID {
						trackedWorkspaceMatches = true
					}
				}
			}
		}
		if workspaceMatches && hasStepCount && hasTrajectoryIdentity && trackedWorkspaceMatches {
			return nil
		}
		return errors.New("Jetbox entry exists but does not contain the expected native workspace projection")
	}
	return errors.New("Jetbox entry is missing")
}

func updateJetboxSummaries(store, conversationID, workspaceURI string) error {
	path := filepath.Join(store, "jetbox_summaries_proto.pb")
	summaryDB, err := sql.Open("sqlite", filepath.Join(store, "conversation_summaries.db"))
	if err != nil {
		return err
	}
	var value []byte
	err = summaryDB.QueryRow("select raw_summary from conversation_summaries where conversation_id=?", conversationID).Scan(&value)
	closeErr := summaryDB.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	if len(value) == 0 {
		return errors.New("native summary projection is missing")
	}
	entry := concat(fieldText(1, conversationID), fieldBytes(2, value))
	var fields []wireField
	if data, err := os.ReadFile(path); err == nil {
		parsed, err := parseWire(data)
		if err != nil {
			return err
		}
		fields = parsed
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	var output []byte
	for _, field := range fields {
		if field.number == 1 && field.wire == 2 {
			inner, err := parseWire(field.bytes)
			if err != nil {
				return err
			}
			sameID := false
			for _, item := range inner {
				if item.number == 1 && item.wire == 2 && string(item.bytes) == conversationID {
					sameID = true
				}
			}
			if sameID {
				continue
			}
		}
		output = append(output, encodeWire([]wireField{field})...)
	}
	output = append(output, fieldBytes(1, entry)...)
	if err := writeFileAtomic(path, output, 0o644); err != nil {
		return err
	}
	return verifyJetboxSummary(store, conversationID, workspaceURI)
}
