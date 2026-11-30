#!/usr/bin/env python3
import argparse, re, sys
from pathlib import Path

QUERY_SECRET=re.compile(r'''(?ix)
\b(
  token|access_token|sig|signature|credential|auth|
  x-amz-signature|x-amz-credential|x-goog-signature
=)
[^&\s"']+
''')
BEARER=re.compile(r'(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}')
BASIC=re.compile(r'(?i)\b(basic\s+)[A-Za-z0-9+/=-]{8,}')
GITHUB_TOKEN=re.compile(r'\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{8,}\b')

def redact_text(text):
    text=QUERY_SECRET.sub(r'\1<redacted>',text)
    text=BEARER.sub(r'\1<redacted>',text)
    text=BASIC.sub(r'\1<redacted>',text)
    return GITHUB_TOKEN.sub('<redacted>',text)

def redact_tree(root):
    changed=0
    for path in sorted(Path(root).rglob('*')):
        if not path.is_file():
            continue
        data=path.read_bytes()
        if b'\0' in data:
            continue
        try:
            text=data.decode('utf-8')
        except UnicodeDecodeError:
            continue
        redacted=redact_text(text)
        if redacted!=text:
            path.write_text(redacted)
            changed+=1
    return changed

def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('root')
    args=parser.parse_args(argv)
    changed=redact_tree(args.root)
    print(f'redacted {changed} evidence file(s)')
    return 0

if __name__=='__main__': sys.exit(main())
