package antigravity

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

func ensureTranscripts(store, conversationID string, options ImportOptions) error {
	fullPath := transcriptPath(store, conversationID)
	shallowPath := shallowTranscriptPath(store, conversationID)
	fullErr := verifyTranscriptFile(fullPath, options.Messages)
	shallowErr := verifyTranscriptFile(shallowPath, options.Messages)
	if fullErr == nil && shallowErr == nil {
		return nil
	}
	if fullErr == nil || shallowErr == nil {
		validPath, targetPath, targetErr := fullPath, shallowPath, shallowErr
		if shallowErr == nil {
			validPath, targetPath, targetErr = shallowPath, fullPath, fullErr
		}
		if errors.Is(targetErr, os.ErrNotExist) {
			content, err := os.ReadFile(validPath)
			if err != nil {
				return err
			}
			// Copy the complete valid sibling, including later native turns. Never regenerate
			// from only the imported prefix when reconstructing an interrupted mirror.
			return writeFileAtomic(targetPath, content, 0o644)
		}
		return fmt.Errorf("transcript sibling %s is malformed or conflicts with verified history; preserving it for manual recovery: %w", targetPath, targetErr)
	}
	fullMissing := errors.Is(fullErr, os.ErrNotExist)
	shallowMissing := errors.Is(shallowErr, os.ErrNotExist)
	if fullMissing && shallowMissing {
		return writeTranscripts(store, conversationID, options)
	}
	return fmt.Errorf("transcript artifacts cannot be safely reconstructed without risking unrelated data (full: %v; shallow: %v)", fullErr, shallowErr)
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
