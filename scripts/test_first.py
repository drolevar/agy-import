"""Reserve read-only native preflight; create reproducible maintenance PRs after a pass."""

import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import quote
import uuid
import zipfile

import adapter_probe
import mechanical_patch as patch
import publication_lifecycle as api
from publication_lifecycle import require
import check_agy_release as store

WORKFLOW = "adapter-preflight.yml"


def git(*args, check=True, env=None):
    return subprocess.run(
        ["git", *args], check=check, text=True, capture_output=True, env=env
    )


def main_sha(repo):
    base = api.api(repo, "git/ref/heads/main")["object"]["sha"]
    require(patch.COMMIT.fullmatch(base), "invalid main commit")
    return base


def result_artifact(repo, run, fp, base):
    files = api.pages(repo, f"actions/runs/{run['id']}/artifacts", "artifacts")
    candidates = [
        a for a in files if a["name"] == "adapter-preflight" and not a["expired"]
    ]
    require(len(candidates) == 1, "missing or ambiguous preflight evidence")
    (a,) = candidates
    require(
        a["workflow_run"]["id"] == run["id"]
        and a["workflow_run"]["head_sha"] == run["head_sha"]
        and 0 < a["size_in_bytes"] < 1024**2,
        "preflight artifact identity mismatch",
    )
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "result.zip"
        api.fetch_zip(repo, a["id"], file)
        require(
            "sha256:" + hashlib.sha256(file.read_bytes()).hexdigest() == a["digest"],
            "probe ZIP digest mismatch",
        )
        with zipfile.ZipFile(file) as z:
            require(
                z.namelist().count("result.json") == 1
                and z.getinfo("result.json").file_size < 4096,
                "invalid preflight result size or name",
            )
            result = json.loads(z.read("result.json"))
            require(
                result["status"] in {"passed", "incompatible"}
                and result["fingerprint"] == fp
                and result["base"] == base
                and result["run_id"] == run["id"]
                and result["run_attempt"] == run["run_attempt"]
                and patch.DIGEST.fullmatch(result["binary"]),
                "preflight result identity mismatch",
            )
            attempts = 2 if result["status"] == "incompatible" else 1
            helpers = set()
            for i in range(1, attempts + 1):
                name = f"assertions-{i}.json"
                require(
                    z.namelist().count(name) == 1 and z.getinfo(name).file_size < 8192,
                    "missing native assertions",
                )
                ev = json.loads(z.read(name))
                require(
                    ev["binary"] == result["binary"]
                    and ev["base"] == base
                    and patch.DIGEST.fullmatch(ev["helper"]),
                    "native assertion identity mismatch",
                )
                helpers.add(ev["helper"])
                if result["status"] == "passed":
                    require(
                        ev["status"] == "passed"
                        and all(
                            ev["checks"].get(k) == "passed"
                            for k in adapter_probe.REQUIRED_CHECKS | {"discovery"}
                        ),
                        "incomplete native assertions",
                    )
                else:
                    require(
                        ev["status"] == "failed"
                        and ev["failure"] == result["failure"]
                        and adapter_probe.confirmed_failure(ev),
                        "unproven adapter failure",
                    )
            require(
                len(helpers) == 1, "preflight attempts used different adapter binaries"
            )
    return dict(result, artifact_id=a["id"], artifact_digest=a["digest"])


def ensure_probe(repo, state, blob, fp, base, dry_run):
    task = state["tasks"].setdefault(fp, {"release": state["observed"][fp]})
    history = task.setdefault("probes", {}).setdefault(base, [])
    rec = history[-1] if history else {}
    if rec.get("result"):
        return rec["result"]
    if not rec or rec.get("failed"):
        if len(history) >= 2:
            return {
                "status": "blocked",
                "reason": f"Native preflight inconclusive twice: {rec['failed']}",
            }
        if dry_run:
            return {"status": "would_dispatch_preflight"}
        reservation = uuid.uuid4().hex
        history.append(
            {
                "reservation": reservation,
                "created": datetime.datetime.now(datetime.timezone.utc)
                .date()
                .isoformat(),
            }
        )
        store.save_remote(repo, state, blob, "Reserve exact-build native preflight")
        cp = store.gh(
            [
                "workflow",
                "run",
                WORKFLOW,
                "--repo",
                repo,
                "--ref",
                "main",
                "-f",
                "reservation=" + reservation,
                "-f",
                "fingerprint=" + fp,
                "-f",
                "base=" + base,
            ],
            check=False,
        )
        return {
            "status": "preflight_dispatched"
            if cp.returncode == 0
            else "preflight_dispatch_uncertain"
        }
    runs = api.pages(
        repo,
        f"actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&created="
        + quote(">=" + rec["created"], safe=""),
        "workflow_runs",
    )
    matches = [
        r for r in runs if r["display_title"] == "adapter-probe-" + rec["reservation"]
    ]
    require(len(matches) <= 1, "multiple runs for the same preflight reservation")
    if not matches:
        rec["lookups"] = rec.get("lookups", 0) + 1
        if rec["lookups"] >= 3:
            rec["failed"] = "no associated run after three observations"
        if not dry_run:
            store.save_remote(
                repo, state, blob, "Reconcile uncertain native preflight dispatch"
            )
        return {"status": "preflight_dispatch_uncertain"}
    (run,) = matches
    require(
        run["event"] == "workflow_dispatch"
        and run["path"] == ".github/workflows/" + WORKFLOW
        and run["head_repository"]["full_name"] == repo
        and run["head_branch"] == "main",
        "unexpected preflight workflow",
    )
    if run["status"] != "completed":
        return {"status": "awaiting_preflight", "run_id": run["id"]}
    if run["conclusion"] == "success" and run["head_sha"] == base:
        try:
            rec["result"] = result_artifact(repo, run, fp, base)
        except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile) as error:
            rec["failed"] = (
                f"{run['html_url']}: invalid preflight evidence ({type(error).__name__})"
            )
        # Transient GitHub API failures propagate. A later tick can retrieve
        # the same completed run before reserving any more compute.
    else:
        rec["failed"] = f"{run['html_url']} ({run['conclusion']})"
    if not dry_run:
        store.save_remote(repo, state, blob, "Record trusted native preflight outcome")
    return rec.get("result", {"status": "preflight_inconclusive", "run_id": run["id"]})


def branch_name(fp):
    tag, digest = fp.split(":")
    return "maintenance/agy-generated-" + tag + "-" + digest[:16]


def create_pr(
    repo, fp, base, result, dry_run, previous_head=None, reserved_opening=False
):
    if dry_run:
        return {
            "status": "would_refresh_generated_pr"
            if previous_head
            else "would_open_generated_pr"
        }
    # The effective-rules endpoint includes inherited rules. A blanket automatic
    # review would spend AI as soon as GitHub received this PR.
    if any(
        r["type"] == "copilot_code_review" for r in api.api(repo, "rules/branches/main")
    ):
        return {
            "status": "automatic_copilot_rule_enabled",
            "reason": "mechanical PR held before automatic review",
        }
    git("fetch", "--no-tags", "origin", "refs/heads/main")
    if git("rev-parse", "FETCH_HEAD").stdout.strip() != base:
        # Finish an already reserved PR opening against its original tested
        # base. The queue then probes new main and updates that same PR by lease.
        if (
            not reserved_opening
            or previous_head
            or git(
                "merge-base", "--is-ancestor", base, "FETCH_HEAD", check=False
            ).returncode
        ):
            return {"status": "base_changed"}
    tree = patch.generated_tree(".", base, fp, result["binary"], result["run_id"])
    branch = branch_name(fp)
    ref = "refs/heads/" + branch
    # A deterministic commit lets a lost push/PR response resume the same branch.
    date = git("show", "-s", "--format=%aI", base).stdout.strip()
    env = dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    title = "[agy-maintenance] Register exact AGY CLI build " + fp.split(":")[0]
    parents = ["-p", base]
    if previous_head:
        parents.extend(["-p", previous_head])
    actor = json.loads(store.gh(["api", "user"]).stdout)
    require(
        actor["login"] == repo.split("/")[0] and type(actor["id"]) is int,
        "unexpected controller identity",
    )
    email = f"{actor['id']}+{actor['login']}@users.noreply.github.com"
    commit = git(
        "-c",
        "user.name=" + actor["login"],
        "-c",
        "user.email=" + email,
        "commit-tree",
        tree,
        *parents,
        "-m",
        title,
        env=env,
    ).stdout.strip()
    existing = git("ls-remote", "--refs", "origin", ref).stdout.split()
    observed = existing[0] if existing else ""
    if observed != commit and observed == (previous_head or ""):
        git(
            "-c",
            "credential.helper=",
            "-c",
            "credential.helper=!gh auth git-credential",
            "push",
            "--no-verify",
            "--force-with-lease=" + ref + ":" + observed,
            "origin",
            commit + ":" + ref,
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
        )
    elif observed != commit:
        return {
            "status": "blocked",
            "reason": "Generated branch differs from the reserved head; inspect before updating.",
        }
    if previous_head:
        return {"status": "generated_pr_refreshed", "head": commit}
    prs = api.api(
        repo,
        "pulls?state=all&base=main&head="
        + quote(repo.split("/")[0] + ":" + branch, safe=""),
    )
    if prs:
        require(
            len(prs) == 1
            and prs[0]["state"] == "open"
            and prs[0]["head"]["sha"] == commit,
            "conflicting or closed generated PR; refusing duplicate",
        )
        return {"status": "generated_pr_exists", "pr": prs[0]["number"]}
    body = (
        f"agy-maintenance-fingerprint:{fp}\n\nNative preflight passed for the unchanged adapter on "
        f"`{base}`. [Exact-build evidence](https://github.com/{repo}/actions/runs/{result['run_id']}). "
        "Required PR checks and release certification run independently."
    )
    created = store.gh(
        [
            "pr",
            "create",
            "--repo",
            repo,
            "--base",
            "main",
            "--head",
            branch,
            "--title",
            title,
            "--body",
            body,
        ]
    ).stdout.strip()
    return {"status": "generated_pr_opened", "url": created}


def passing_result(task, base):
    probes = task.get("probes", {}).get(base, [])
    result = probes[-1].get("result") if probes else None
    return result if result and result["status"] == "passed" else None


def matching_tree(fp, task, pr, snapshot):
    result = passing_result(task, snapshot["main"])
    if not result or result["fingerprint"] != fp or result["base"] != snapshot["main"]:
        return None
    tree = patch.generated_tree(
        ".", snapshot["main"], fp, result["binary"], result["run_id"]
    )
    return (
        tree
        if git("rev-parse", pr["headRefOid"] + "^{tree}").stdout.strip() == tree
        else None
    )
