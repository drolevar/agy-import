package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func testAGY(t *testing.T) string {
	t.Helper()
	if value := os.Getenv("AGY_IMPORT_TEST_AGY"); value != "" {
		return value
	}
	if _, err := os.Stat("/home/drolevar/.local/bin/agy"); err == nil {
		return "/home/drolevar/.local/bin/agy"
	}
	t.Skip("exact AGY test binary is unavailable; set AGY_IMPORT_TEST_AGY")
	return ""
}

func TestImportInputDashReadsRequestFromStdin(t *testing.T) {
	store := filepath.Join(t.TempDir(), "store")
	request := `{"protocol":"agy-import","protocol_version":1,"operation_id":"stdin-contract","source":{"application":"test","provider":"test","conversation_id":"source","workspace":"/tmp/source","selection":"all"},"target":{"workspace":"/tmp/workspace","title":"stdin"},"history":{"representation":"user_assistant_text","truncated":false,"redacted":false,"messages":[{"role":"user","text":"stdin alpha"},{"role":"assistant","text":"stdin omega"}]}}`
	output, err := runImportForTest(strings.NewReader(request), []string{"--input", "-", "--store", store, "--agy", testAGY(t), "--json"})
	if err != nil {
		t.Fatalf("run import: %v\n%s", err, output)
	}
	var response struct {
		Status   string     `json:"status"`
		Warnings []struct{} `json:"warnings"`
	}
	if err := json.Unmarshal([]byte(output), &response); err != nil {
		t.Fatalf("response is not JSON: %v\n%s", err, output)
	}
	if response.Status != "created" {
		t.Fatalf("status=%q output=%s", response.Status, output)
	}
	if response.Warnings == nil {
		t.Fatal("warnings encoded as null instead of []")
	}
}

func TestPreviewEncodesEmptyAndPolicyWarningsAsArrays(t *testing.T) {
	for _, truncated := range []bool{false, true} {
		store := filepath.Join(t.TempDir(), "store")
		policy := ""
		if truncated {
			policy = `,"policy":{"allow_truncated_history":true}`
		}
		request := `{"protocol":"agy-import","protocol_version":1,"operation_id":"preview-warnings","source":{"application":"test","provider":"test","conversation_id":"source","workspace":"/tmp/source","selection":"all"},"target":{"workspace":"/tmp/workspace","title":"preview"},"history":{"representation":"user_assistant_text","truncated":` + map[bool]string{false: "false", true: "true"}[truncated] + `,"redacted":false,"messages":[{"role":"user","text":"alpha"}]}` + policy + `}`
		output, err := runImportForTest(strings.NewReader(request), []string{"--input", "-", "--store", store, "--agy", testAGY(t), "--dry-run", "--json"})
		if err != nil {
			t.Fatalf("preview: %v\n%s", err, output)
		}
		var response struct {
			Status   string `json:"status"`
			Warnings []struct {
				Code string `json:"code"`
			} `json:"warnings"`
		}
		if err := json.Unmarshal([]byte(output), &response); err != nil {
			t.Fatalf("response JSON: %v\n%s", err, output)
		}
		if response.Warnings == nil {
			t.Fatalf("warnings null for truncated=%v", truncated)
		}
		if truncated && (len(response.Warnings) != 1 || response.Warnings[0].Code != "truncated_history") {
			t.Fatalf("truncated warning missing: %+v", response.Warnings)
		}
		if !truncated && len(response.Warnings) != 0 {
			t.Fatalf("unexpected warnings: %+v", response.Warnings)
		}
	}
}
