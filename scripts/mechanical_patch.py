"""Generate the complete routine release change from trusted Git objects."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

TARGETS = "internal/antigravity/install.go"
COMMAND = "cmd/agy-import/main.go"
CANDIDATES = "compatibility/candidates.json"
CERTIFIED = "compatibility/certified-builds.json"
INTENT = "release/intent.json"
INPUTS = (TARGETS, COMMAND, CANDIDATES, CERTIFIED, INTENT)
DIGEST = re.compile("[0-9a-f]{64}")
FP = re.compile(r"(v?(\d+\.\d+\.\d+)):([0-9a-f]{64})")
COMMIT = re.compile("[0-9a-f]{40}")


def describe(fp, binary):
    match = FP.fullmatch(fp)
    if not match or not DIGEST.fullmatch(binary):
        raise ValueError("invalid candidate fingerprint or binary digest")
    tag, version, archive = match.groups()
    return dict(
        version=version,
        release_tag=tag,
        os="linux",
        arch="amd64",
        archive_name="agy_cli_linux_x64.tar.gz",
        archive_sha256=archive,
        effective_binary_name="antigravity",
        effective_binary_sha256=binary,
    )


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("trusted generator input has changed: " + old)
    return text.replace(old, new, 1)


def register_target(source, record):
    marker = "var Targets = []Target{\n"
    entry = '\t{Version: "%s", SHA256: "%s"},\n' % (
        record["version"],
        record["effective_binary_sha256"],
    )
    return replace_once(source, marker, marker + entry)


def changes(read, fp, binary, run_id):
    if type(run_id) is not int or run_id < 1:
        raise ValueError("invalid native preflight run ID")
    record = describe(fp, binary)
    intent = json.loads(read(INTENT))
    old = intent["helper_version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", old) or intent["publish"] is not True:
        raise ValueError("unsupported helper release intent")
    major, minor, patch = map(int, old.split("."))
    version = f"{major}.{minor}.{patch + 1}"
    notes = f"docs/release-notes/v{version}.md"
    builds = intent["supported_agy_builds"]
    if record["version"] in builds:
        raise ValueError(
            "AGY version already present; same-version rebuild requires separate evidence"
        )
    builds.append(record["version"])
    intent.update(helper_version=version, notes=notes)
    candidates, certified = json.loads(read(CANDIDATES)), json.loads(read(CERTIFIED))
    candidates["candidates"].insert(0, dict(record, status="observed-candidate"))
    certified["builds"].insert(
        0,
        dict(
            record,
            status="certified",
            certification_evidence=f"https://github.com/drolevar/agy-import/actions/runs/{run_id}",
            certification_note="Exact Linux/amd64 candidate passed the controlled localhost native preflight.",
        ),
    )
    result = {
        path: json.dumps(data, indent=2) + "\n"
        for path, data in [
            (INTENT, intent),
            (CANDIDATES, candidates),
            (CERTIFIED, certified),
        ]
    }
    result[TARGETS] = register_target(read(TARGETS), record)
    result[COMMAND] = replace_once(
        read(COMMAND),
        f'const helperVersion = "{old}"',
        f'const helperVersion = "{version}"',
    )
    result[notes] = (
        f"# agy-import helper v{version}\n\nAdds Linux/amd64 support for AGY CLI "
        f"{record['version']}. Previously certified builds remain supported.\n"
    )
    return result


def generated_tree(root, base, fp, binary, run_id):
    if not COMMIT.fullmatch(base):
        raise ValueError("invalid generator base")

    def git(*args, data=None, env=None):
        return subprocess.check_output(
            ["git", "-C", str(root), *args], input=data, env=env
        ).decode()

    files = changes(lambda path: git("show", base + ":" + path), fp, binary, run_id)
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git("read-tree", base, env=env)
        for path, content in files.items():
            entry = git("ls-tree", base, "--", path)
            if (path in INPUTS and not entry.startswith("100644 blob ")) or (
                path not in INPUTS and entry
            ):
                raise ValueError(
                    "unexpected file type or existing release notes at " + path
                )
            blob = git("hash-object", "-w", "--stdin", data=content.encode()).strip()
            git(
                "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env
            )
        return git("write-tree", env=env).strip()
