import hashlib, json, os, stat, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT=Path(__file__).parents[1]
VALIDATOR=ROOT/'scripts/validate_compatibility_evidence.py'
DIGEST='a'*64

def write_json(path,value): path.write_text(json.dumps(value,indent=2)+'\n')

class CompatibilityValidatorTest(unittest.TestCase):
    def fixture(self,certified_extra=False,omit_candidate=False,wrong_helper=False,omit_evidence=False):
        tmp=tempfile.TemporaryDirectory(); root=Path(tmp.name)
        comp=root/'compatibility'; comp.mkdir(); evidence=root/'evidence'; evidence.mkdir()
        candidate={'schema_version':1,'candidates':[{'version':'1.5.20','release_tag':'1.5.20','os':'linux','arch':'amd64','archive_name':'agy.tgz','archive_sha256':DIGEST,'effective_binary_name':'antigravity','effective_binary_sha256':'b'*64}]}
        if omit_candidate: candidate['candidates']=[]
        write_json(comp/'candidates.json',candidate)
        certified=dict(candidate['candidates'][0] if not omit_candidate else {'version':'1.5.20','release_tag':'1.5.20','os':'linux','arch':'amd64','archive_name':'agy.tgz','archive_sha256':DIGEST,'effective_binary_name':'antigravity','effective_binary_sha256':'b'*64})
        if certified_extra: certified['version']=certified['release_tag']='1.5.21'
        write_json(comp/'certified-builds.json',{'schema_version':1,'builds':[certified]})
        helper=root/'helper'
        shown_version='1.5.20' if not wrong_helper else '9.9.9'
        target={'agy_version':shown_version,'os':'linux','arch':'amd64','effective_binary_sha256':'b'*64}
        helper.write_text('#!/bin/sh\nprintf \'%s\' \''+json.dumps({'certified_targets':[target],'candidate_targets':[]})+'\'\n')
        helper.chmod(helper.stat().st_mode|stat.S_IXUSR)
        helper_sha=hashlib.sha256(helper.read_bytes()).hexdigest()
        if not omit_evidence:
            write_json(evidence/'agy-1.5.20.json',{'status':'passed','evidence':{'agy_sha256':'b'*64,'helper_sha256':helper_sha,'platform':'linux/amd64','checks':{'import_isolation':'passed','controlled_history_delivery':'passed','persistence':'passed','reopen':'passed','discovery':'passed','exact_retry':'passed','unrelated_preservation':'passed'}}})
        return tmp,root,comp,evidence,helper

    def run_validator(self,root,comp,evidence,helper,fingerprint=None):
        cmd=['python3',str(VALIDATOR),'--compatibility',str(comp),'--evidence-dir',str(evidence),'--helper',str(helper)]
        if fingerprint is not None: cmd += ['--fingerprint',fingerprint]
        return subprocess.run(cmd,capture_output=True,text=True,cwd=root)

    def test_rejects_certified_record_without_candidate_helper_and_evidence(self):
        tmp,root,comp,evidence,helper=self.fixture(certified_extra=True,omit_candidate=True,wrong_helper=True,omit_evidence=True)
        with tmp: cp=self.run_validator(root,comp,evidence,helper)
        self.assertNotEqual(cp.returncode,0)
        self.assertIn('candidate',cp.stdout+cp.stderr); self.assertIn('evidence',cp.stdout+cp.stderr)

    def test_accepts_exact_consistent_certified_addition(self):
        tmp,root,comp,evidence,helper=self.fixture()
        with tmp: cp=self.run_validator(root,comp,evidence,helper)
        self.assertEqual(cp.returncode,0,cp.stdout+cp.stderr)
        self.assertIn('compatibility evidence consistent',cp.stdout)

    def test_rejects_mismatched_requested_fingerprint(self):
        tmp,root,comp,evidence,helper=self.fixture()
        with tmp: cp=self.run_validator(root,comp,evidence,helper,'1.5.21:'+DIGEST)
        self.assertNotEqual(cp.returncode,0)
        self.assertIn('requested fingerprint',cp.stdout+cp.stderr)

    def test_rejects_malformed_requested_fingerprint(self):
        tmp,root,comp,evidence,helper=self.fixture()
        with tmp: cp=self.run_validator(root,comp,evidence,helper,'not-a-fingerprint')
        self.assertNotEqual(cp.returncode,0)
        self.assertIn('malformed',cp.stdout+cp.stderr)

    def test_accepts_matching_requested_fingerprint(self):
        tmp,root,comp,evidence,helper=self.fixture()
        with tmp: cp=self.run_validator(root,comp,evidence,helper,'1.5.20:'+DIGEST)
        self.assertEqual(cp.returncode,0,cp.stdout+cp.stderr)

    def test_maintenance_helper_workflow_requires_fingerprint_marker(self):
        workflow=(ROOT/'.github/workflows/helper.yml').read_text()
        self.assertIn('maintenance PR is missing required agy-maintenance-fingerprint',workflow)

if __name__=='__main__': unittest.main()
