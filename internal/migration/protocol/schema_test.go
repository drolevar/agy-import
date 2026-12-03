package protocol

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dlclark/regexp2"
	"github.com/santhosh-tekuri/jsonschema/v6"
)

type ecmaScriptRegexp regexp2.Regexp

func (re *ecmaScriptRegexp) MatchString(value string) bool {
	matched, err := (*regexp2.Regexp)(re).MatchString(value)
	return err == nil && matched
}

func (re *ecmaScriptRegexp) String() string {
	return (*regexp2.Regexp)(re).String()
}

func compileECMAScriptRegexp(pattern string) (jsonschema.Regexp, error) {
	re, err := regexp2.Compile(pattern, regexp2.ECMAScript)
	if err != nil {
		return nil, err
	}
	return (*ecmaScriptRegexp)(re), nil
}

type requestContractFixture struct {
	Name        string `json:"name"`
	RequestJSON string `json:"request_json"`
	SchemaValid bool   `json:"schema_valid"`
	ParserValid bool   `json:"parser_valid"`
	Note        string `json:"note"`
}

type resultContractFixture struct {
	Name        string          `json:"name"`
	Document    json.RawMessage `json:"document"`
	SchemaValid bool            `json:"schema_valid"`
	Note        string          `json:"note"`
}

func compileSchema(t *testing.T, relativePath string) *jsonschema.Schema {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "..", relativePath))
	if err != nil {
		t.Fatalf("read schema: %v", err)
	}
	document, err := jsonschema.UnmarshalJSON(strings.NewReader(string(data)))
	if err != nil {
		t.Fatalf("decode schema: %v", err)
	}
	compiler := jsonschema.NewCompiler()
	compiler.UseRegexpEngine(compileECMAScriptRegexp)
	location := "mem:///" + relativePath
	if err := compiler.AddResource(location, document); err != nil {
		t.Fatalf("add schema resource: %v", err)
	}
	schema, err := compiler.Compile(location)
	if err != nil {
		t.Fatalf("compile schema: %v", err)
	}
	return schema
}

func TestMigrationRequestSchemaAndParserShareFixtures(t *testing.T) {
	schema := compileSchema(t, filepath.Join("schema", "migration-request-v1.schema.json"))
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "schema", "migration-request-v1.fixtures.json"))
	if err != nil {
		t.Fatalf("read fixtures: %v", err)
	}
	var fixtures struct {
		Cases []requestContractFixture `json:"cases"`
	}
	if err := json.Unmarshal(data, &fixtures); err != nil {
		t.Fatalf("decode fixtures: %v", err)
	}
	if len(fixtures.Cases) == 0 {
		t.Fatal("request fixture file contains no cases")
	}
	for _, fixture := range fixtures.Cases {
		t.Run(fixture.Name, func(t *testing.T) {
			document, err := jsonschema.UnmarshalJSON(strings.NewReader(fixture.RequestJSON))
			if err != nil {
				t.Fatalf("fixture request is not valid JSON: %v", err)
			}
			schemaErr := schema.Validate(document)
			if got := schemaErr == nil; got != fixture.SchemaValid {
				t.Fatalf("schema valid=%t error=%v, want %t", got, schemaErr, fixture.SchemaValid)
			}
			_, parserErr := ParseRequest(strings.NewReader(fixture.RequestJSON))
			if got := parserErr == nil; got != fixture.ParserValid {
				t.Fatalf("parser valid=%t error=%v, want %t", got, parserErr, fixture.ParserValid)
			}
		})
	}
}

func TestMigrationResultSchemaFixtures(t *testing.T) {
	schema := compileSchema(t, filepath.Join("schema", "migration-result-v1.schema.json"))
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "schema", "migration-result-v1.fixtures.json"))
	if err != nil {
		t.Fatalf("read fixtures: %v", err)
	}
	var fixtures struct {
		Cases []resultContractFixture `json:"cases"`
	}
	if err := json.Unmarshal(data, &fixtures); err != nil {
		t.Fatalf("decode fixtures: %v", err)
	}
	if len(fixtures.Cases) == 0 {
		t.Fatal("result fixture file contains no cases")
	}
	for _, fixture := range fixtures.Cases {
		t.Run(fixture.Name, func(t *testing.T) {
			document, err := jsonschema.UnmarshalJSON(strings.NewReader(string(fixture.Document)))
			if err != nil {
				t.Fatalf("fixture document is not valid JSON: %v", err)
			}
			schemaErr := schema.Validate(document)
			if got := schemaErr == nil; got != fixture.SchemaValid {
				t.Fatalf("schema valid=%t error=%v, want %t", got, schemaErr, fixture.SchemaValid)
			}
		})
	}
}
