import tempfile, unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import redact_firewall_evidence

ROOT=Path(__file__).parents[1]
WORKFLOW=ROOT/'.github/workflows/maintenance-network-preflight.yml'

class NetworkPreflightWorkflowTest(unittest.TestCase):
    def text(self):
        return WORKFLOW.read_text()

    def test_manual_read_only_preflight_has_no_inference_or_mutation_triggers(self):
        text=self.text()
        self.assertIn('workflow_dispatch:',text)
        self.assertNotIn('pull_request:',text)
        self.assertNotIn('pull_request_review:',text)
        self.assertNotIn('schedule:',text)
        self.assertIn('permissions:\n  contents: read',text)
        self.assertNotIn('COPILOT_GITHUB_TOKEN',text)
        self.assertNotIn('GH_AW_GITHUB_TOKEN',text)
        self.assertNotIn('copilot_harness',text)
        self.assertNotIn('safeoutputs',text)
        self.assertNotIn('contents: write',text)
        self.assertNotIn('pull-requests: write',text)
        self.assertNotIn('issues: write',text)

    def test_preflight_uses_pinned_awf_images_and_final_egress_policy(self):
        text=self.text()
        self.assertIn('github/gh-aw-actions/setup@53d0749e19424a918acd82b4d140264ce48f2f14 # v1.2.2',text)
        self.assertIn('install_awf_binary.sh" v0.29.11 --rootless',text)
        self.assertIn('"isolation":true',text)
        self.assertIn('release-assets.githubusercontent.com',text)
        self.assertIn('storage.googleapis.com',text)
        self.assertIn('proxy.golang.org',text)
        self.assertIn('0.29.11,squid=sha256:861739ecf924dd2db5e5fb652db2ad82aaafd1615623297ddabc8f41a36b2847,agent=sha256:8774a73c351395b41d2ad0af4ddb4689007c67de3cd08bd9f43bb8a0e300690e',text)
        self.assertNotIn('topologyAttach',text)
        self.assertNotIn('awmg-cli-proxy',text)

    def test_preflight_probe_commands_are_uncached_and_non_certifying(self):
        text=self.text()
        self.assertIn('GOMODCACHE=',text)
        self.assertIn('GOCACHE=',text)
        self.assertIn('mktemp -d',text)
        self.assertIn('if [ -d "$tool_cache" ] && [[ "$tool_cache" != /opt/* ]]',text)
        self.assertIn('${tool_cache_mount:+--mount "$tool_cache_mount"}',text)
        self.assertIn('curl -fsSL',text)
        self.assertIn('sha256sum -c',text)
        self.assertIn('go mod download',text)
        self.assertIn('CGO_ENABLED=0 go test -shuffle=on -timeout=5m ./cmd/... ./internal/...',text)
        self.assertNotIn('go test -race',text)
        self.assertIn('go build -trimpath',text)
        self.assertIn('./cmd/agy-import',text)
        self.assertIn('print_firewall_logs.sh" --rootless',text)
        self.assertIn('redact_firewall_evidence.py',text)
        self.assertNotIn('| tee "$evidence/awf-run.log"',text)
        self.assertIn('> "$evidence/awf-run.log" 2>&1',text)
        self.assertIn('probe_status=$?',text)
        self.assertIn('id: redaction',text)
        self.assertIn("steps.redaction.outcome == 'success'",text)
        self.assertNotIn('\nJSON\n',text)
        self.assertIn('if: always()',text)
        self.assertIn('maintenance-network-preflight-evidence',text)
        self.assertNotIn('native_certification.py',text)
        self.assertNotIn('compatibility/candidates.json',text)

class RedactFirewallEvidenceTest(unittest.TestCase):
    def test_redacts_signed_query_values_and_bearer_tokens_but_preserves_hosts(self):
        sample=(
            'CONNECT release-assets.githubusercontent.com:443\n'
            'GET https://release-assets.githubusercontent.com/path?token=secret-token&sig=secret-sig&x-amz-signature=secret-aws&safe=ok HTTP/1.1\n'
            'Authorization: Bearer secret-bearer\n'
            'Authorization:Bearer secret-jwt-token\n'
            'CONNECT storage.googleapis.com:443\n'
        )
        redacted=redact_firewall_evidence.redact_text(sample)
        self.assertIn('release-assets.githubusercontent.com',redacted)
        self.assertIn('storage.googleapis.com',redacted)
        self.assertIn('safe=ok',redacted)
        self.assertNotIn('secret-token',redacted)
        self.assertNotIn('secret-sig',redacted)
        self.assertNotIn('secret-aws',redacted)
        self.assertNotIn('secret-bearer',redacted)
        self.assertNotIn('secret-jwt-token',redacted)
        self.assertIn('<redacted>',redacted)

    def test_redaction_preserves_ordinary_paths_and_signal_diagnostics(self):
        sample=(
            '/modernc.org/token/@v/v1.1.0.zip\n'
            'signal: killed\n'
            'module auth failure\n'
        )
        redacted=redact_firewall_evidence.redact_text(sample)
        self.assertIn('/modernc.org/token/@v/v1.1.0.zip',redacted)
        self.assertIn('signal: killed',redacted)
        self.assertIn('module auth failure',redacted)

    def test_redact_tree_processes_text_logs_in_place(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            log=root/'access.log'
            log.write_text('token=artifact-secret\n')
            binary=root/'archive.tgz'
            data=b'\x00\x01token=not-text\xff'
            binary.write_bytes(data)
            count=redact_firewall_evidence.redact_tree(root)
            self.assertEqual(count,1)
            self.assertNotIn('artifact-secret',log.read_text())
            self.assertEqual(binary.read_bytes(),data)

if __name__=='__main__': unittest.main()
