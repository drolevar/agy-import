#!/usr/bin/env python3
"""Validate that certified compatibility claims are backed by exact candidate, helper, and evidence identity."""
import argparse, hashlib, json, re, subprocess, sys
from pathlib import Path

REQUIRED_CHECKS={'import_isolation','controlled_history_delivery','persistence','reopen','exact_retry','unrelated_preservation'}

def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''): h.update(chunk)
    return h.hexdigest()

def load(path):
    try: return json.loads(Path(path).read_text())
    except Exception as e: raise ValueError(f'{path}: invalid JSON: {e}')

def key(record):
    return (record.get('release_tag') or record.get('version'),record.get('os'),record.get('arch'),record.get('archive_sha256'),record.get('effective_binary_sha256'))

def evidence_files(evidence_dir,version):
    root=Path(evidence_dir)
    return sorted(root.glob(f'agy-{version}.json'))+sorted(root.glob(f'*{version}*/certification-*.json'))+sorted(root.glob(f'*{version}*.json'))

def validate(args):
    errors=[]
    comp=Path(args.compatibility)
    candidates=load(comp/'candidates.json').get('candidates')
    certified=load(comp/'certified-builds.json').get('builds')
    if not isinstance(candidates,list) or not candidates:
        errors.append('candidate coverage is empty or malformed'); candidates=[]
    if not isinstance(certified,list):
        errors.append('certified build list is malformed'); certified=[]
    cp=subprocess.run([args.helper,'capabilities'],capture_output=True,text=True)
    if cp.returncode:
        errors.append('helper capabilities command failed')
        caps={}
    else:
        try: caps=json.loads(cp.stdout)
        except Exception: errors.append('helper capabilities are not valid JSON'); caps={}
    targets=caps.get('certified_targets')
    if not isinstance(targets,list): errors.append('helper capabilities certified_targets missing'); targets=[]
    helper_sha=sha256(args.helper)
    cand_keys={key(c) for c in candidates if isinstance(c,dict)}
    helper_keys={(str(t.get('agy_version')),t.get('os'),t.get('arch'),None,t.get('effective_binary_sha256')) for t in targets if isinstance(t,dict)}
    requested=None
    if args.fingerprint:
        match=re.fullmatch(r'(.+):([0-9a-fA-F]{64})',args.fingerprint)
        if not match:
            errors.append(f'requested fingerprint {args.fingerprint} is malformed; expected <release-tag>:<archive-sha256>')
        else:
            requested=(match.group(1),match.group(2).lower())
            candidate_match=any((c.get('release_tag') or c.get('version'))==requested[0] and c.get('archive_sha256')==requested[1] for c in candidates if isinstance(c,dict))
            certified_match=any((c.get('release_tag') or c.get('version'))==requested[0] and c.get('archive_sha256')==requested[1] for c in certified if isinstance(c,dict))
            if not candidate_match:
                errors.append(f'requested fingerprint {args.fingerprint} is not present as an exact candidate target')
            if not certified_match:
                errors.append(f'requested fingerprint {args.fingerprint} is not present as a certified exact target')
    for record in certified:
        if not isinstance(record,dict): errors.append('certified record is malformed'); continue
        version=record.get('release_tag') or record.get('version')
        label=f'{version or "<missing>"}/{record.get("os")}/{record.get("arch")}'
        if key(record) not in cand_keys:
            errors.append(f'{label}: no exact matching candidate archive/binary/platform identity')
        hkey=(str(version),record.get('os'),record.get('arch'),None,record.get('effective_binary_sha256'))
        if hkey not in helper_keys:
            errors.append(f'{label}: built helper capabilities do not advertise exact certified target')
        files=evidence_files(args.evidence_dir,str(version))
        matched=False
        for file in files:
            try: data=load(file)
            except ValueError as e: errors.append(f'{label}: malformed evidence {file}: {e}'); continue
            ev=data.get('evidence',{})
            checks=ev.get('checks',{})
            if data.get('status')!='passed': continue
            if ev.get('agy_sha256')!=record.get('effective_binary_sha256'): continue
            if ev.get('helper_sha256')!=helper_sha: continue
            if ev.get('platform')!=f"{record.get('os')}/{record.get('arch')}": continue
            if not REQUIRED_CHECKS.issubset(checks): continue
            if any(checks.get(name)!='passed' for name in REQUIRED_CHECKS): continue
            matched=True; break
        if not matched:
            errors.append(f'{label}: no successful exact-build evidence matching helper and AGY identity')
    return errors

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--compatibility',default='compatibility')
    p.add_argument('--evidence-dir',required=True)
    p.add_argument('--helper',required=True)
    p.add_argument('--fingerprint')
    args=p.parse_args()
    try: errors=validate(args)
    except Exception as e: errors=[str(e)]
    if errors:
        for e in errors: print('compatibility validation failed: '+e,file=sys.stderr)
        return 1
    print('compatibility evidence consistent')
    return 0
if __name__=='__main__': sys.exit(main())
