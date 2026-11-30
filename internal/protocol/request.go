package protocol

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"hash"
	"io"
	"strconv"
	"strings"
	"unicode/utf8"
)

const (
	Name               = "agy-import"
	Version            = 1
	RepresentationText = "user_assistant_text"
	MaxRequestBytes    = 64 << 20
	MaxMessageBytes    = 16 << 20
	MaxMessages        = 100_000
)

type Source struct {
	Application    string `json:"application,omitempty"`
	Provider       string `json:"provider,omitempty"`
	ConversationID string `json:"conversation_id,omitempty"`
	Workspace      string `json:"workspace,omitempty"`
	Selection      string `json:"selection,omitempty"`
	Revision       string `json:"revision,omitempty"`
}

type Message struct {
	Role string `json:"role"`
	Text string `json:"text"`
}

type Request struct {
	OperationID           string
	Source                Source
	Workspace             string
	Title                 string
	Messages              []Message
	Truncated             bool
	Redacted              bool
	AllowTruncatedHistory bool
}

func ParseRequest(reader io.Reader) (Request, error) {
	data, err := io.ReadAll(io.LimitReader(reader, MaxRequestBytes+1))
	if err != nil {
		return Request{}, err
	}
	if len(data) > MaxRequestBytes {
		return Request{}, errors.New("request exceeds the 64 MiB limit")
	}
	p := &parser{data: data}
	value, err := p.value(0)
	if err != nil {
		return Request{}, err
	}
	p.space()
	if p.pos != len(p.data) {
		return Request{}, errors.New("request has trailing data")
	}
	object, ok := value.(map[string]any)
	if !ok {
		return Request{}, errors.New("request must be a JSON object")
	}
	return decodeRequest(object)
}

type parser struct {
	data []byte
	pos  int
}

func (p *parser) space() {
	for p.pos < len(p.data) {
		switch p.data[p.pos] {
		case ' ', '\t', '\r', '\n':
			p.pos++
		default:
			return
		}
	}
}

func (p *parser) value(depth int) (any, error) {
	if depth > 128 {
		return nil, errors.New("request nesting exceeds 128 containers")
	}
	p.space()
	if p.pos >= len(p.data) {
		return nil, errors.New("unexpected end of request")
	}
	switch p.data[p.pos] {
	case '{':
		return p.object(depth)
	case '[':
		return p.array(depth)
	case '"':
		return p.string()
	case 't':
		if p.consume("true") {
			return true, nil
		}
	case 'f':
		if p.consume("false") {
			return false, nil
		}
	case 'n':
		if p.consume("null") {
			return nil, nil
		}
	default:
		return p.number()
	}
	return nil, fmt.Errorf("invalid JSON at byte %d", p.pos)
}

func (p *parser) consume(literal string) bool {
	if bytes.HasPrefix(p.data[p.pos:], []byte(literal)) {
		p.pos += len(literal)
		return true
	}
	return false
}

func (p *parser) object(depth int) (map[string]any, error) {
	p.pos++
	result := map[string]any{}
	p.space()
	if p.pos < len(p.data) && p.data[p.pos] == '}' {
		p.pos++
		return result, nil
	}
	for {
		p.space()
		key, err := p.string()
		if err != nil {
			return nil, err
		}
		p.space()
		if p.pos >= len(p.data) || p.data[p.pos] != ':' {
			return nil, errors.New("object member is missing ':'")
		}
		p.pos++
		value, err := p.value(depth + 1)
		if err != nil {
			return nil, err
		}
		if _, exists := result[key]; exists {
			return nil, fmt.Errorf("duplicate object key %q", key)
		}
		result[key] = value
		p.space()
		if p.pos >= len(p.data) {
			return nil, errors.New("unterminated object")
		}
		if p.data[p.pos] == '}' {
			p.pos++
			return result, nil
		}
		if p.data[p.pos] != ',' {
			return nil, errors.New("object members must be separated by ','")
		}
		p.pos++
	}
}

func (p *parser) array(depth int) ([]any, error) {
	p.pos++
	var result []any
	p.space()
	if p.pos < len(p.data) && p.data[p.pos] == ']' {
		p.pos++
		return result, nil
	}
	for {
		value, err := p.value(depth + 1)
		if err != nil {
			return nil, err
		}
		result = append(result, value)
		p.space()
		if p.pos >= len(p.data) {
			return nil, errors.New("unterminated array")
		}
		if p.data[p.pos] == ']' {
			p.pos++
			return result, nil
		}
		if p.data[p.pos] != ',' {
			return nil, errors.New("array values must be separated by ','")
		}
		p.pos++
	}
}

func (p *parser) string() (string, error) {
	start := p.pos
	if p.pos >= len(p.data) || p.data[p.pos] != '"' {
		return "", errors.New("expected JSON string")
	}
	p.pos++
	for p.pos < len(p.data) {
		c := p.data[p.pos]
		if c == '"' {
			p.pos++
			raw := p.data[start:p.pos]
			var value string
			if err := json.Unmarshal(raw, &value); err != nil {
				return "", err
			}
			if !utf8.ValidString(value) || invalidSurrogateEscape(string(raw)) {
				return "", errors.New("request contains invalid Unicode")
			}
			return value, nil
		}
		if c < 0x20 {
			return "", errors.New("unescaped control character in string")
		}
		if c == '\\' {
			p.pos += 2
			continue
		}
		p.pos++
	}
	return "", errors.New("unterminated string")
}

func invalidSurrogateEscape(raw string) bool {
	for i := 0; i+5 < len(raw); i++ {
		if raw[i] == '\\' && raw[i+1] == 'u' {
			n, err := strconv.ParseUint(raw[i+2:i+6], 16, 32)
			if err == nil && n >= 0xd800 && n <= 0xdfff {
				if n >= 0xdc00 || i+11 >= len(raw) || raw[i+6] != '\\' || raw[i+7] != 'u' {
					return true
				}
				m, err := strconv.ParseUint(raw[i+8:i+12], 16, 32)
				if err != nil || m < 0xdc00 || m > 0xdfff {
					return true
				}
				i += 11
			}
		}
	}
	return false
}

func (p *parser) number() (json.Number, error) {
	start := p.pos
	if p.pos < len(p.data) && p.data[p.pos] == '-' {
		p.pos++
	}
	for p.pos < len(p.data) && p.data[p.pos] >= '0' && p.data[p.pos] <= '9' {
		p.pos++
	}
	if p.pos < len(p.data) && p.data[p.pos] == '.' {
		p.pos++
		for p.pos < len(p.data) && p.data[p.pos] >= '0' && p.data[p.pos] <= '9' {
			p.pos++
		}
	}
	if p.pos < len(p.data) && (p.data[p.pos] == 'e' || p.data[p.pos] == 'E') {
		p.pos++
		if p.pos < len(p.data) && (p.data[p.pos] == '+' || p.data[p.pos] == '-') {
			p.pos++
		}
		for p.pos < len(p.data) && p.data[p.pos] >= '0' && p.data[p.pos] <= '9' {
			p.pos++
		}
	}
	if start == p.pos {
		return "", fmt.Errorf("invalid JSON value at byte %d", start)
	}
	text := string(p.data[start:p.pos])
	var value json.Number
	if err := json.Unmarshal([]byte(text), &value); err != nil {
		return "", err
	}
	return value, nil
}

func decodeRequest(object map[string]any) (Request, error) {
	allowed := map[string]bool{"protocol": true, "protocol_version": true, "operation_id": true, "source": true, "target": true, "history": true, "policy": true}
	for key := range object {
		if !allowed[key] {
			return Request{}, fmt.Errorf("unknown request field %q", key)
		}
	}
	if object["protocol"] != Name {
		return Request{}, errors.New("unsupported protocol")
	}
	version, ok := integer(object["protocol_version"])
	if !ok || version != Version {
		return Request{}, errors.New("unsupported protocol version")
	}
	var request Request
	var err error
	if request.OperationID, err = requiredString(object, "operation_id"); err != nil {
		return Request{}, err
	}
	if !validOperationID(request.OperationID) {
		return Request{}, errors.New("operation_id is invalid")
	}
	if source, ok := object["source"].(map[string]any); ok {
		for key := range source {
			if !map[string]bool{"application": true, "provider": true, "conversation_id": true, "workspace": true, "selection": true, "revision": true}[key] {
				return Request{}, fmt.Errorf("unknown source field %q", key)
			}
		}
		request.Source = Source{Application: stringValue(source["application"]), Provider: stringValue(source["provider"]), ConversationID: stringValue(source["conversation_id"]), Workspace: stringValue(source["workspace"]), Selection: stringValue(source["selection"]), Revision: stringValue(source["revision"])}
	}
	target, ok := object["target"].(map[string]any)
	if !ok {
		return Request{}, errors.New("target object is required")
	}
	for key := range target {
		if key != "workspace" && key != "title" {
			return Request{}, fmt.Errorf("unknown target field %q", key)
		}
	}
	if request.Workspace, err = requiredString(target, "workspace"); err != nil {
		return Request{}, err
	}
	request.Title = stringValue(target["title"])
	history, ok := object["history"].(map[string]any)
	if !ok {
		return Request{}, errors.New("history object is required")
	}
	for key := range history {
		if !map[string]bool{"representation": true, "truncated": true, "redacted": true, "messages": true}[key] {
			return Request{}, fmt.Errorf("unknown history field %q", key)
		}
	}
	if history["representation"] != RepresentationText {
		return Request{}, errors.New("unsupported history representation")
	}
	truncated, ok := history["truncated"].(bool)
	if !ok {
		return Request{}, errors.New("history.truncated must be boolean")
	}
	redacted, ok := history["redacted"].(bool)
	if !ok {
		return Request{}, errors.New("history.redacted must be boolean")
	}
	request.Truncated, request.Redacted = truncated, redacted
	items, ok := history["messages"].([]any)
	if !ok || len(items) == 0 || len(items) > MaxMessages {
		return Request{}, errors.New("history.messages must contain 1 to 100000 messages")
	}
	for _, item := range items {
		message, ok := item.(map[string]any)
		if !ok {
			return Request{}, errors.New("history message must be an object")
		}
		for key := range message {
			if key != "role" && key != "text" {
				return Request{}, fmt.Errorf("unknown message field %q", key)
			}
		}
		role, _ := message["role"].(string)
		text, _ := message["text"].(string)
		if role != "user" && role != "assistant" {
			return Request{}, errors.New("message role must be user or assistant")
		}
		if text == "" || len(text) > MaxMessageBytes {
			return Request{}, errors.New("message text must contain between 1 byte and 16 MiB")
		}
		request.Messages = append(request.Messages, Message{Role: role, Text: text})
	}
	if policy, ok := object["policy"].(map[string]any); ok {
		for key := range policy {
			if key != "allow_truncated_history" {
				return Request{}, fmt.Errorf("unknown policy field %q", key)
			}
		}
		request.AllowTruncatedHistory, _ = policy["allow_truncated_history"].(bool)
	}
	if request.Truncated && !request.AllowTruncatedHistory {
		return Request{}, errors.New("truncated history requires explicit acceptance")
	}
	for _, message := range request.Messages {
		if !utf8.ValidString(message.Text) {
			return Request{}, errors.New("message text is invalid UTF-8")
		}
	}
	return request, nil
}

func integer(value any) (int, bool) {
	number, ok := value.(json.Number)
	if !ok {
		return 0, false
	}
	v, err := strconv.Atoi(number.String())
	return v, err == nil
}

func requiredString(object map[string]any, key string) (string, error) {
	value, ok := object[key].(string)
	if !ok || value == "" {
		return "", fmt.Errorf("%s must be a nonempty string", key)
	}
	return value, nil
}

func stringValue(value any) string {
	text, _ := value.(string)
	return text
}

func validOperationID(value string) bool {
	if len(value) == 0 || len(value) > 128 || (value[0] >= '0' && value[0] <= '9') == false && (value[0] >= 'a' && value[0] <= 'z') == false && (value[0] >= 'A' && value[0] <= 'Z') == false {
		return false
	}
	for i := 0; i < len(value); i++ {
		c := value[i]
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '.' || c == '_' || c == ':' || c == '-') {
			return false
		}
	}
	return true
}

func Digest(request Request) string {
	digest := sha256.New()
	writeDigestToken(digest, "agy-import:request:1")
	for _, token := range []string{request.Source.Application, request.Source.Provider, request.Source.ConversationID, request.Source.Workspace, request.Source.Selection, request.Source.Revision, request.Workspace, request.Title, RepresentationText, boolToken(request.Truncated), boolToken(request.Redacted), strconv.Itoa(len(request.Messages))} {
		writeDigestToken(digest, token)
	}
	for _, message := range request.Messages {
		writeDigestToken(digest, message.Role)
		writeDigestToken(digest, message.Text)
	}
	writeDigestToken(digest, boolToken(request.AllowTruncatedHistory))
	return hex.EncodeToString(digest.Sum(nil))
}

func writeDigestToken(digest hash.Hash, value string) {
	_, _ = digest.Write([]byte(strconv.Itoa(len(value))))
	_, _ = digest.Write([]byte{':'})
	_, _ = digest.Write([]byte(value))
}

func boolToken(value bool) string {
	if value {
		return "1"
	}
	return "0"
}

func ValidateWorkspaceAbsolute(path string) bool {
	return strings.HasPrefix(path, "/") || (len(path) >= 3 && path[1] == ':' && (path[2] == '\\' || path[2] == '/'))
}
