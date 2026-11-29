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
	"sort"
	"strings"
	"time"
)

const CertifiedLinuxX64SHA256 = "f4fd2a6b777d25a19f08a48c6959908fd1fbb3bd63d918d4937ae8f925e59b48"
const CertifiedVersion = "1.5.20"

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
	CreatedAt      string `json:"created_at"`
}

func Install(options ImportOptions) Result {
	if err := ValidateTarget(options.AGYPath); err != nil {
		return failure("unsupported_target", err.Error(), "not_started")
	}
	store, err := storeDir(options.Store)
	if err != nil {
		return failure("invalid_request", err.Error(), "not_started")
	}
	if options.DryRun {
		return Result{Status: "planned", Workspace: options.Workspace, MessagesWritten: len(options.Messages)}
	}
	if err := os.MkdirAll(filepath.Join(store, "conversations"), 0o755); err != nil {
		return writeFailure(err)
	}
	if err := os.MkdirAll(filepath.Join(store, ".agy-import-operations"), 0o755); err != nil {
		return writeFailure(err)
	}
	key := sha256.Sum256([]byte(options.OperationID))
	journalPath := filepath.Join(store, ".agy-import-operations", hex.EncodeToString(key[:])+".json")
	if existing, err := readJournal(journalPath); err == nil {
		if existing.Digest != options.Digest {
			return failure("operation_conflict", "the operation ID was already used for a different semantic import request", "not_started")
		}
		if existing.State == "completed" {
			result := verifyImported(store, existing.ConversationID, options)
			if result.Status == "created" {
				result.Status = "already_exists"
			}
			return result
		}
		return retryIncomplete(store, existing, journalPath, options)
	}
	record := journal{
		OperationID: options.OperationID, Digest: options.Digest,
		ConversationID: uuid(), TrajectoryID: uuid(), ExecutionID: uuid(), InitializeID: uuid(),
		State: "started", CreatedAt: time.Now().UTC().Format(time.RFC3339Nano),
	}
	if err := writeFileAtomic(journalPath, mustJSON(record), 0o644); err != nil {
		return writeFailure(err)
	}
	return performImport(store, record, journalPath, options)
}

func retryIncomplete(store string, record journal, journalPath string, options ImportOptions) Result {
	dbPath := filepath.Join(store, "conversations", record.ConversationID+".db")
	_, dbErr := os.Stat(dbPath)
	transcript := transcriptPath(store, record.ConversationID)
	_, transcriptErr := os.Stat(transcript)
	if os.IsNotExist(dbErr) && os.IsNotExist(transcriptErr) {
		return performImport(store, record, journalPath, options)
	}
	if dbErr == nil && transcriptErr == nil && summaryExists(store, record.ConversationID) {
		record.State = "completed"
		if err := writeFileAtomic(journalPath, mustJSON(record), 0o644); err != nil {
			return writeFailure(err)
		}
		result := verifyImported(store, record.ConversationID, options)
		if result.Status == "created" {
			result.Status = "already_exists"
		}
		return result
	}
	return failure("write_failed", "a prior attempt interrupted publication and the owned artifacts do not reconcile exactly", "uncertain")
}

func performImport(store string, record journal, journalPath string, options ImportOptions) Result {
	staging, err := os.MkdirTemp("", "agy-import-build-*")
	if err != nil {
		return writeFailure(err)
	}
	defer os.RemoveAll(staging)
	workspaceURI := (&url.URL{Scheme: "file", Path: filepath.ToSlash(options.Workspace)}).String()
	built, meta, err := BuildConversationDatabase(BuildInput{
		ConversationID: record.ConversationID, TrajectoryID: record.TrajectoryID,
		ExecutionID: record.ExecutionID, InitializeID: record.InitializeID,
		Workspace: options.Workspace, WorkspaceURI: workspaceURI,
		Messages: options.Messages, StartedAt: time.Now().UTC(),
	}, staging)
	if err != nil {
		return failure("write_failed", err.Error(), "not_started")
	}
	conversations := filepath.Join(store, "conversations")
	dbPath := filepath.Join(conversations, record.ConversationID+".db")
	if err := copyIfAbsent(built, dbPath); err != nil {
		if errors.Is(err, os.ErrExist) {
			return failure("write_failed", "conversation ID collision with non-owned existing conversation", "uncertain")
		}
		return writeFailure(err)
	}
	if err := ensureSummary(store, record.ConversationID, options, meta, workspaceURI); err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}
	transcript := transcriptPath(store, record.ConversationID)
	if err := writeTranscripts(store, record.ConversationID, options); err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}
	if err := updateJetboxSummaries(store, record.ConversationID, workspaceURI); err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}
	result := verifyImported(store, record.ConversationID, options)
	if result.Status == "error" {
		return result
	}
	record.State = "completed"
	if err := writeFileAtomic(journalPath, mustJSON(record), 0o644); err != nil {
		return writeFailure(err)
	}
	result.DatabasePath = dbPath
	result.TranscriptPath = transcript
	return result
}

func verifyImported(store, conversationID string, options ImportOptions) Result {
	dbPath := filepath.Join(store, "conversations", conversationID+".db")
	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		return failure("write_failed", err.Error(), "uncertain")
	}
	defer db.Close()
	var count int
	if err := db.QueryRow("select count(*) from steps").Scan(&count); err != nil || count != len(options.Messages) {
		return failure("write_failed", "generated conversation storage did not round-trip the expected step count", "uncertain")
	}
	for index, message := range options.Messages {
		var payload []byte
		if err := db.QueryRow("select step_payload from steps where idx=?", index).Scan(&payload); err != nil {
			return failure("write_failed", "generated conversation storage did not round-trip a step", "uncertain")
		}
		if !strings.Contains(string(payload), message.Text) {
			return failure("write_failed", "generated conversation storage did not round-trip exact message text", "uncertain")
		}
	}
	transcript := transcriptPath(store, conversationID)
	data, err := os.ReadFile(transcript)
	if err != nil || !strings.Contains(string(data), options.Messages[len(options.Messages)-1].Text) {
		return failure("write_failed", "generated transcript did not round-trip exact message text", "uncertain")
	}
	warnings := warningsFor(options)
	return Result{Status: "created", ConversationID: conversationID, Workspace: options.Workspace, DatabasePath: dbPath, TranscriptPath: transcript, MessagesWritten: len(options.Messages), Warnings: warnings}
}

func warningsFor(options ImportOptions) []Warning {
	var warnings []Warning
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
	if hex.EncodeToString(hash.Sum(nil)) != CertifiedLinuxX64SHA256 {
		return fmt.Errorf("effective agy executable digest is not the certified linux/amd64 1.5.20 digest")
	}
	command := exec.Command(path, "--version")
	command.Env = append(os.Environ(), "AGY_CLI_DISABLE_AUTO_UPDATE=true")
	output, err := command.CombinedOutput()
	if err != nil || strings.TrimSpace(string(output)) != CertifiedVersion {
		return fmt.Errorf("effective agy executable did not report exact certified version 1.5.20")
	}
	return nil
}

func storeDir(explicit string) (string, error) {
	if explicit != "" {
		return filepath.Abs(explicit)
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".gemini", "antigravity-cli"), nil
}

func transcriptPath(store, id string) string {
	return filepath.Join(store, "brain", id, ".system_generated", "logs", "transcript_full.jsonl")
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
	err = json.Unmarshal(data, &result)
	return result, err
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
	temp := path + ".tmp"
	file, err := os.OpenFile(temp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, mode)
	if err != nil {
		return err
	}
	if _, err := file.Write(data); err != nil {
		file.Close()
		return err
	}
	if err := file.Sync(); err != nil {
		file.Close()
		return err
	}
	if err := file.Close(); err != nil {
		return err
	}
	return os.Rename(temp, path)
}

func copyIfAbsent(source, destination string) error {
	input, err := os.Open(source)
	if err != nil {
		return err
	}
	defer input.Close()
	output, err := os.OpenFile(destination, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	if _, err := io.Copy(output, input); err != nil {
		output.Close()
		return err
	}
	if err := output.Sync(); err != nil {
		output.Close()
		return err
	}
	return output.Close()
}

func summaryExists(store, conversationID string) bool {
	db, err := sql.Open("sqlite", filepath.Join(store, "conversation_summaries.db"))
	if err != nil {
		return false
	}
	defer db.Close()
	var count int
	return db.QueryRow("select count(*) from conversation_summaries where conversation_id=?", conversationID).Scan(&count) == nil && count == 1
}

func updateJetboxSummaries(store, conversationID, workspaceURI string) error {
	path := filepath.Join(store, "jetbox_summaries_proto.pb")
	workspaceMetadata := concat(fieldText(1, workspaceURI), fieldText(3, ""))
	value := fieldBytes(9, workspaceMetadata)
	entry := concat(fieldText(1, conversationID), fieldBytes(2, value))
	var entries [][]byte
	if data, err := os.ReadFile(path); err == nil {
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
			keep := true
			for _, item := range inner {
				if item.number == 1 && item.wire == 2 && string(item.bytes) == conversationID {
					keep = false
				}
			}
			if keep {
				entries = append(entries, field.bytes)
			}
		}
	}
	entries = append(entries, entry)
	var output []byte
	for _, existing := range entries {
		output = append(output, fieldBytes(1, existing)...)
	}
	return writeFileAtomic(path, output, 0o644)
}

func mustAbs(path string) string {
	absolute, err := filepath.Abs(path)
	if err != nil {
		return path
	}
	return absolute
}

func sortedKeys[T any](values map[string]T) []string {
	keys := make([]string, 0, len(values))
	for key := range values {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}
