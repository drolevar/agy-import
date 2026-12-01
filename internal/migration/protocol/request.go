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
	RequestVersion  = "agy-migration:request:1"
	ResultVersion   = "agy-migration:result:1"
	MaxRequestBytes = 1 << 20
)

type Mode string

const (
	ModeClone Mode = "clone"
	ModeMove  Mode = "move"
)

type Direction string

const (
	DirectionCLIToDesktop Direction = "cli_to_desktop"
	DirectionDesktopToCLI Direction = "desktop_to_cli"
)

type ChildReferencesPolicy string

const (
	ChildReferencesRefuse ChildReferencesPolicy = "refuse"
	ChildReferencesDetach ChildReferencesPolicy = "detach"
)

type ArchivedConversationsPolicy string

const (
	ArchivedConversationsRefuse   ArchivedConversationsPolicy = "refuse"
	ArchivedConversationsActivate ArchivedConversationsPolicy = "activate"
)

type Operation struct {
	ID                     string
	Mode                   Mode
	Direction              Direction
	ChildReferences        ChildReferencesPolicy
	ArchivedConversations  ArchivedConversationsPolicy
	StripThoughtSignatures bool
}

type Source struct {
	ConversationID string
}

type Target struct {
	Title     string
	ProjectID string
	Workspace string
}

type Request struct {
	Operation Operation
	Source    Source
	Target    Target
}

func ParseRequest(reader io.Reader) (Request, error) {
	data, err := io.ReadAll(io.LimitReader(reader, MaxRequestBytes+1))
	if err != nil {
		return Request{}, err
	}
	if len(data) > MaxRequestBytes {
		return Request{}, errors.New("request exceeds the 1 MiB limit")
	}
	if !utf8.Valid(data) {
		return Request{}, errors.New("request contains invalid UTF-8")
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
			if !utf8.ValidString(value) || invalidSurrogateEscape(raw) {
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

func invalidSurrogateEscape(raw []byte) bool {
	if len(raw) < 2 {
		return false
	}
	end := len(raw) - 1
	for i := 1; i < end; i++ {
		if raw[i] != '\\' {
			continue
		}
		if i+1 >= end {
			return false
		}
		if raw[i+1] != 'u' {
			i++
			continue
		}
		if i+6 > end {
			return false
		}
		n, err := strconv.ParseUint(string(raw[i+2:i+6]), 16, 32)
		if err != nil {
			i += 5
			continue
		}
		if n >= 0xdc00 && n <= 0xdfff {
			return true
		}
		if n < 0xd800 || n > 0xdbff {
			i += 5
			continue
		}
		if i+12 > end || raw[i+6] != '\\' || raw[i+7] != 'u' {
			return true
		}
		m, err := strconv.ParseUint(string(raw[i+8:i+12]), 16, 32)
		if err != nil || m < 0xdc00 || m > 0xdfff {
			return true
		}
		i += 11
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
	for key := range object {
		if !map[string]bool{"version": true, "operation": true, "source": true, "target": true}[key] {
			return Request{}, fmt.Errorf("unknown request field %q", key)
		}
	}
	if object["version"] != RequestVersion {
		return Request{}, errors.New("unsupported migration request version")
	}
	operationObject, ok := object["operation"].(map[string]any)
	if !ok {
		return Request{}, errors.New("operation object is required")
	}
	operation, err := decodeOperation(operationObject)
	if err != nil {
		return Request{}, err
	}
	sourceObject, ok := object["source"].(map[string]any)
	if !ok {
		return Request{}, errors.New("source object is required")
	}
	source, err := decodeSource(sourceObject)
	if err != nil {
		return Request{}, err
	}
	var target Target
	if targetValue, exists := object["target"]; exists {
		targetObject, ok := targetValue.(map[string]any)
		if !ok {
			return Request{}, errors.New("target must be an object")
		}
		target, err = decodeTarget(targetObject)
		if err != nil {
			return Request{}, err
		}
	}
	return Request{Operation: operation, Source: source, Target: target}, nil
}

func decodeOperation(object map[string]any) (Operation, error) {
	for key := range object {
		if !map[string]bool{"id": true, "mode": true, "direction": true, "child_references": true, "archived_conversations": true, "strip_thought_signatures": true}[key] {
			return Operation{}, fmt.Errorf("unknown operation field %q", key)
		}
	}
	id, err := requiredString(object, "id")
	if err != nil {
		return Operation{}, err
	}
	if !validOperationID(id) {
		return Operation{}, errors.New("operation.id is invalid")
	}
	mode, err := requiredString(object, "mode")
	if err != nil {
		return Operation{}, err
	}
	if Mode(mode) != ModeClone && Mode(mode) != ModeMove {
		return Operation{}, errors.New("operation.mode must be clone or move")
	}
	direction, err := requiredString(object, "direction")
	if err != nil {
		return Operation{}, err
	}
	if Direction(direction) != DirectionCLIToDesktop && Direction(direction) != DirectionDesktopToCLI {
		return Operation{}, errors.New("operation.direction must be cli_to_desktop or desktop_to_cli")
	}
	childReferences := string(ChildReferencesRefuse)
	if value, exists := object["child_references"]; exists {
		text, ok := value.(string)
		if !ok {
			return Operation{}, errors.New("operation.child_references must be a string")
		}
		childReferences = text
	}
	if ChildReferencesPolicy(childReferences) != ChildReferencesRefuse && ChildReferencesPolicy(childReferences) != ChildReferencesDetach {
		return Operation{}, errors.New("operation.child_references must be refuse or detach")
	}
	archived := string(ArchivedConversationsRefuse)
	if value, exists := object["archived_conversations"]; exists {
		text, ok := value.(string)
		if !ok {
			return Operation{}, errors.New("operation.archived_conversations must be a string")
		}
		archived = text
	}
	if ArchivedConversationsPolicy(archived) != ArchivedConversationsRefuse && ArchivedConversationsPolicy(archived) != ArchivedConversationsActivate {
		return Operation{}, errors.New("operation.archived_conversations must be refuse or activate")
	}
	strip := false
	if value, exists := object["strip_thought_signatures"]; exists {
		boolean, ok := value.(bool)
		if !ok {
			return Operation{}, errors.New("operation.strip_thought_signatures must be boolean")
		}
		strip = boolean
	}
	return Operation{ID: id, Mode: Mode(mode), Direction: Direction(direction), ChildReferences: ChildReferencesPolicy(childReferences), ArchivedConversations: ArchivedConversationsPolicy(archived), StripThoughtSignatures: strip}, nil
}

func decodeSource(object map[string]any) (Source, error) {
	for key := range object {
		if key != "conversation_id" {
			return Source{}, fmt.Errorf("unknown source field %q", key)
		}
	}
	conversationID, err := requiredString(object, "conversation_id")
	if err != nil {
		return Source{}, err
	}
	if !validConversationID(conversationID) {
		return Source{}, errors.New("source.conversation_id must be a canonical lowercase UUID")
	}
	return Source{ConversationID: conversationID}, nil
}

func decodeTarget(object map[string]any) (Target, error) {
	for key := range object {
		if !map[string]bool{"title": true, "project_id": true, "workspace": true}[key] {
			return Target{}, fmt.Errorf("unknown target field %q", key)
		}
	}
	var target Target
	var err error
	if target.Title, err = optionalString(object, "title"); err != nil {
		return Target{}, err
	}
	if len(target.Title) > 4096 {
		return Target{}, errors.New("target.title exceeds 4096 bytes")
	}
	if target.ProjectID, err = optionalString(object, "project_id"); err != nil {
		return Target{}, err
	}
	if _, exists := object["project_id"]; exists && target.ProjectID == "" {
		return Target{}, errors.New("target.project_id must be omitted or nonempty")
	}
	if target.ProjectID != "" && !validProjectID(target.ProjectID) {
		return Target{}, errors.New("target.project_id is invalid")
	}
	if target.Workspace, err = optionalString(object, "workspace"); err != nil {
		return Target{}, err
	}
	if _, exists := object["workspace"]; exists && target.Workspace == "" {
		return Target{}, errors.New("target.workspace must be omitted or nonempty")
	}
	if strings.IndexByte(target.Workspace, 0) >= 0 {
		return Target{}, errors.New("target.workspace must not contain NUL")
	}
	if target.Workspace != "" && !strings.HasPrefix(target.Workspace, "/") {
		return Target{}, errors.New("target.workspace must be an absolute Linux path")
	}
	return target, nil
}

func requiredString(object map[string]any, key string) (string, error) {
	value, ok := object[key].(string)
	if !ok || value == "" {
		return "", fmt.Errorf("%s must be a nonempty string", key)
	}
	return value, nil
}

func optionalString(object map[string]any, key string) (string, error) {
	value, exists := object[key]
	if !exists {
		return "", nil
	}
	text, ok := value.(string)
	if !ok {
		return "", fmt.Errorf("%s must be a string", key)
	}
	return text, nil
}

func validOperationID(value string) bool {
	return validSafeToken(value, 128)
}

func validProjectID(value string) bool {
	return validSafeToken(value, 128)
}

func validSafeToken(value string, maximum int) bool {
	if len(value) == 0 || len(value) > maximum || !isASCIIAlphanumeric(value[0]) {
		return false
	}
	for i := 0; i < len(value); i++ {
		c := value[i]
		if !(isASCIIAlphanumeric(c) || c == '.' || c == '_' || c == ':' || c == '-') {
			return false
		}
	}
	return true
}

func isASCIIAlphanumeric(c byte) bool {
	return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9'
}

func validConversationID(value string) bool {
	if len(value) != 36 {
		return false
	}
	for i := 0; i < len(value); i++ {
		c := value[i]
		switch i {
		case 8, 13, 18, 23:
			if c != '-' {
				return false
			}
		default:
			if !(c >= '0' && c <= '9' || c >= 'a' && c <= 'f') {
				return false
			}
		}
	}
	return true
}

func Digest(request Request) string {
	childReferences := request.Operation.ChildReferences
	if childReferences == "" {
		childReferences = ChildReferencesRefuse
	}
	archivedConversations := request.Operation.ArchivedConversations
	if archivedConversations == "" {
		archivedConversations = ArchivedConversationsRefuse
	}
	digest := sha256.New()
	for _, token := range []string{
		RequestVersion,
		string(request.Operation.Direction),
		string(request.Operation.Mode),
		request.Source.ConversationID,
		request.Target.Title,
		request.Target.ProjectID,
		request.Target.Workspace,
		string(childReferences),
		string(archivedConversations),
		boolToken(request.Operation.StripThoughtSignatures),
	} {
		writeDigestToken(digest, token)
	}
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
