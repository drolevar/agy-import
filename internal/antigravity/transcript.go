package antigravity

import (
	"encoding/json"
	"fmt"
	"path/filepath"
	"strings"
	"time"
)

func ensureTranscripts(store, conversationID string, options ImportOptions) error {
	if err := verifyTranscript(store, conversationID, options.Messages); err == nil {
		return nil
	}
	return writeTranscripts(store, conversationID, options)
}

func writeTranscripts(store, conversationID string, options ImportOptions) error {
	logDir := filepath.Join(store, "brain", conversationID, ".system_generated", "logs")
	content := transcriptJSONL(options)
	if err := writeFileAtomic(filepath.Join(logDir, "transcript.jsonl"), content, 0o644); err != nil {
		return err
	}
	return writeFileAtomic(filepath.Join(logDir, "transcript_full.jsonl"), content, 0o644)
}

func transcriptJSONL(options ImportOptions) []byte {
	var output strings.Builder
	base := time.Now().UTC()
	for index, message := range options.Messages {
		recordType := "USER_INPUT"
		source := "USER_EXPLICIT"
		if message.Role == "assistant" {
			recordType = "PLANNER_RESPONSE"
			source = "MODEL"
		}
		record := map[string]any{
			"step_index": index,
			"source":     source,
			"type":       recordType,
			"status":     "DONE",
			"created_at": base.Add(time.Duration(index) * time.Millisecond).Format(time.RFC3339),
			"content":    message.Text,
		}
		data, _ := json.Marshal(record)
		fmt.Fprintln(&output, string(data))
	}
	return []byte(output.String())
}
