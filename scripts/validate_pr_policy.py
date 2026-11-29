#!/usr/bin/env python3
"""Deterministic maintenance-PR path policy."""
import fnmatch, os, subprocess, sys
ALLOWED=[
 'cmd/agy-import/**','internal/antigravity/**','internal/protocol/**','compatibility/**','testdata/**',
 'scripts/native_certification.py','scripts/check_agy_release.py','scripts/validate_pr_policy.py',
 'go.mod','go.sum','release/intent.json','docs/automated-maintenance.md','docs/native-compatibility.md','docs/release-notes/**'
]
FORBIDDEN=['.github/**','client/**','schema/**','examples/**','AGENTS.md','**/AGENTS.md']
base=os.environ.get('PR_BASE') or sys.argv[1] if len(sys.argv)>1 else 'origin/main'
head=os.environ.get('PR_HEAD') or sys.argv[2] if len(sys.argv)>2 else 'HEAD'
cp=subprocess.run(['git','diff','--name-only',base+'...'+head],capture_output=True,text=True)
if cp.returncode: print(cp.stderr,file=sys.stderr); sys.exit(1)
files=[x for x in cp.stdout.splitlines() if x]
if not files: print('maintenance PR has no file changes'); sys.exit(1)
errors=[]
for path in files:
    if any(fnmatch.fnmatch(path,p) for p in FORBIDDEN): errors.append(f'{path}: protected path')
    if not any(fnmatch.fnmatch(path,p) for p in ALLOWED): errors.append(f'{path}: outside maintenance allowlist')
if errors:
    print('\n'.join(errors)); sys.exit(1)
print(f'path policy passed for {len(files)} files')
