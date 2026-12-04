"""Run the unmodified storage adapter against one exact candidate in throwaway profiles."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

from mechanical_patch import FP, TARGETS, describe, register_target
from validate_compatibility_evidence import REQUIRED_CHECKS, sha256

# A shared harness message can describe a nonzero command exit or a content
# mismatch after success. Only the latter can justify paid implementation.
FAILURE_COMMAND = {
    "import did not preserve unrelated conversation/shared metadata": "import",
    "controlled request did not carry exact structured history roles/text/follow-up in order": "first_continuation",
    "controlled reply was not persisted in the original conversation": "first_continuation",
    "reopened request did not include exact structured persisted turns and new follow-up": "second_continuation",
    "exact retry after continuation was unstable or duplicated turns": "exact_retry_after_continuation",
    "fresh showagent discovery did not find the resumable conversation identity/workspace": "discovery",
    "unrelated store/project data was not preserved": "discovery",
}


def confirmed_failure(receipt):
    command = FAILURE_COMMAND.get(receipt.get("failure"))
    code = receipt.get("exit_codes", {}).get(command)
    return (
        receipt.get("status") == "failed"
        and command is not None
        and type(code) is int
        and code == 0
    )


def probe_outcome(run):
    first = run(1)
    if first["status"] == "passed":
        return {"status": "passed"}
    reason = first.get("failure")
    if not confirmed_failure(first):
        raise ValueError("inconclusive native preflight: " + str(reason))
    second = run(2)
    if not confirmed_failure(second) or second.get("failure") != reason:
        raise ValueError("native failure did not reproduce in a fresh profile")
    return {"status": "incompatible", "failure": reason}


def main(fp, root, output, showagent):
    tag, version, archive_digest = FP.fullmatch(fp).groups()
    output.mkdir(exist_ok=True, parents=True)
    harness = Path(__file__).resolve().with_name("native_certification.py")
    base = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    with tempfile.TemporaryDirectory() as tmp:
        temp = Path(tmp)
        archive, binary, helper = (
            temp / n for n in ("archive.tgz", "antigravity", "agy-import")
        )
        url = f"https://github.com/google-antigravity/antigravity-cli/releases/download/{tag}/agy_cli_linux_x64.tar.gz"
        subprocess.run(
            [
                "curl",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--retry",
                "2",
                "--max-time",
                "180",
                "--output",
                archive,
                url,
            ],
            check=True,
        )
        if sha256(archive) != archive_digest:
            raise ValueError("official archive fingerprint mismatch")
        with tarfile.open(archive) as tar:
            items = [i for i in tar if i.name in ("antigravity", "./antigravity")]
            if (
                len(items) != 1
                or not items[0].isreg()
                or not 0 < items[0].size <= 1024**3
            ):
                raise ValueError("expected one regular native executable")
            with binary.open("wb") as dest:
                shutil.copyfileobj(tar.extractfile(items[0]), dest)
        binary.chmod(0o700)
        digest = sha256(binary)
        if (
            subprocess.check_output(
                [binary, "--version"],
                cwd=temp,
                text=True,
                timeout=30,
                env={
                    "HOME": tmp,
                    "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
                    "PATH": os.environ["PATH"],
                },
            ).strip()
            != version
        ):
            raise ValueError("native version mismatch")
        source = root / TARGETS
        source.write_text(register_target(source.read_text(), describe(fp, digest)))
        subprocess.run(
            ["go", "build", "-trimpath", "-o", helper, "./cmd/agy-import"],
            cwd=root,
            env=dict(os.environ, CGO_ENABLED="0"),
            check=True,
        )

        def run(attempt):
            cp = subprocess.run(
                [
                    sys.executable,
                    harness,
                    helper,
                    binary,
                    temp / f"home-{attempt}",
                    showagent,
                ],
                capture_output=True,
                text=True,
                timeout=360,
            )
            data = json.loads(cp.stdout)
            ev = data["evidence"]
            if (
                ev["agy_sha256"] != digest
                or ev["helper_sha256"] != sha256(helper)
                or ev["platform"] != "linux/amd64"
            ):
                raise ValueError("native evidence identity mismatch")
            if cp.returncode == 0 and data["status"] == "passed":
                if any(
                    ev.get("checks", {}).get(k) != "passed"
                    for k in REQUIRED_CHECKS | {"discovery"}
                ):
                    raise ValueError("incomplete native evidence")
            elif cp.returncode != 1 or data["status"] != "failed":
                raise ValueError("native harness did not produce a valid outcome")
            # Retain assertions and identities without raw process output or auth URLs.
            receipt = {
                "status": data["status"],
                "failure": data.get("failure"),
                "checks": ev["checks"],
                "binary": digest,
                "helper": ev["helper_sha256"],
                "base": base,
                "exit_codes": {
                    stage: ev[stage]["returncode"]
                    for stage in sorted(set(FAILURE_COMMAND.values()))
                    if stage in ev and "returncode" in ev[stage]
                },
            }
            (output / f"assertions-{attempt}.json").write_text(
                json.dumps(receipt, indent=2)
            )
            return receipt

        result = probe_outcome(run)
        result.update(
            fingerprint=fp,
            base=base,
            binary=digest,
            run_id=int(os.environ["GITHUB_RUN_ID"]),
            run_attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]),
        )
        (output / "result.json").write_text(json.dumps(result, sort_keys=True))
        print(json.dumps(result))


if __name__ == "__main__":
    main(
        sys.argv[1],
        Path(sys.argv[2]).resolve(),
        Path(sys.argv[3]).resolve(),
        Path(sys.argv[4]).resolve(),
    )
