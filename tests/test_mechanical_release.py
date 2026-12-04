import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mechanical_patch as mechanical
import adapter_probe as probe


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


class MechanicalTreeTest(unittest.TestCase):
    def test_entire_tree_matches_only_regenerated_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, "init", "-q")
            for path in mechanical.INPUTS:
                file = root / path
                file.parent.mkdir(exist_ok=True, parents=True)
                file.write_bytes((ROOT / path).read_bytes())
            git(root, "add", ".")
            git(
                root,
                "-c",
                "user.name=test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-qm",
                "trusted baseline",
            )
            base = git(root, "rev-parse", "HEAD")
            fp = "1.99.1:" + "a" * 64
            binary = "b" * 64
            expected = mechanical.generated_tree(root, base, fp, binary, 17)
            for name, content in mechanical.changes(
                lambda p: (root / p).read_text(), fp, binary, 17
            ).items():
                (root / name).parent.mkdir(exist_ok=True, parents=True)
                (root / name).write_text(content)
            git(root, "add", ".")
            self.assertEqual(git(root, "write-tree"), expected)
            self.assertIn(
                "1.99.1",
                json.loads((root / "release/intent.json").read_text())[
                    "supported_agy_builds"
                ],
            )
            for change in ("logic", "mode", "extra"):
                with self.subTest(change=change):
                    git(root, "read-tree", expected)
                    path = "internal/antigravity/install.go"
                    if change == "mode":
                        git(root, "update-index", "--chmod=+x", path)
                    elif change == "extra":
                        (root / "extra").symlink_to("release/intent.json")
                        git(root, "add", "extra")
                    else:
                        with (root / path).open("a") as f:
                            f.write("\n// unexpected content within an allowed file\n")
                        git(root, "add", path)
                    self.assertNotEqual(git(root, "write-tree"), expected)

    def test_only_two_identical_semantic_failures_route_to_ai(self):
        semantic = {
            "status": "failed",
            "failure": "controlled reply was not persisted in the original conversation",
            "exit_codes": {"first_continuation": 0},
        }
        timeout = {"status": "failed", "failure": "first native continuation timed out"}
        run = unittest.mock.Mock(side_effect=[semantic, semantic])
        self.assertEqual(probe.probe_outcome(run)["status"], "incompatible")
        self.assertEqual(run.call_count, 2)
        for results in (
            [timeout],
            [semantic, timeout],
            [semantic, {"status": "passed"}],
        ):
            with self.assertRaises(ValueError):
                probe.probe_outcome(unittest.mock.Mock(side_effect=results))

    def test_retry_and_discovery_command_errors_do_not_authorize_ai(self):
        for reason, command in probe.FAILURE_COMMAND.items():
            valid = {"status": "failed", "failure": reason, "exit_codes": {command: 0}}
            for codes in ({}, {command: 1}, {command: False}):
                bad = dict(valid, exit_codes=codes)
                for attempts in ([bad], [valid, bad]):
                    with (
                        self.subTest(
                            reason=reason, codes=codes, attempts=len(attempts)
                        ),
                        self.assertRaises(ValueError),
                    ):
                        probe.probe_outcome(unittest.mock.Mock(side_effect=attempts))


class PreflightTransportTest(unittest.TestCase):
    def test_native_receipt_binds_run_attempt_base_fingerprint_and_assertions(self):
        import hashlib
        import io
        import zipfile
        import test_first

        base, binary, fp = "a" * 40, "b" * 64, "1.5.25:" + "c" * 64
        run = {"id": 138, "run_attempt": 2, "head_sha": base}
        result = dict(
            status="passed",
            base=base,
            binary=binary,
            fingerprint=fp,
            run_id=138,
            run_attempt=2,
        )
        checks = {key: "passed" for key in probe.REQUIRED_CHECKS | {"discovery"}}
        assertions = dict(
            status="passed", base=base, binary=binary, helper="e" * 64, checks=checks
        )
        for accepted, metadata, ev in [
            (True, result, assertions),
            (False, dict(result, run_attempt=1), assertions),
            (False, dict(result, fingerprint="other"), assertions),
            (False, result, dict(assertions, checks={})),
        ]:
            with self.subTest(metadata=metadata, assertions=ev):
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as archive:
                    archive.writestr("result.json", json.dumps(metadata))
                    archive.writestr("assertions-1.json", json.dumps(ev))
                raw = buf.getvalue()
                artifact = {
                    "id": 10,
                    "name": "adapter-preflight",
                    "expired": False,
                    "size_in_bytes": len(raw),
                    "workflow_run": {"id": 138, "head_sha": base},
                    "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
                }
                with (
                    patch.object(test_first.api, "pages", return_value=[artifact]),
                    patch.object(
                        test_first.api,
                        "fetch_zip",
                        side_effect=lambda repo, i, f: f.write_bytes(raw),
                    ),
                ):
                    if accepted:
                        self.assertEqual(
                            test_first.result_artifact("owner/repo", run, fp, base)[
                                "artifact_id"
                            ],
                            10,
                        )
                    else:
                        with self.assertRaises(ValueError):
                            test_first.result_artifact("owner/repo", run, fp, base)

    def test_failed_evidence_is_bounded_and_never_allocates_ai(self):
        import test_first
        from unittest import mock

        base, fp = "a" * 40, "1.5.25:" + "b" * 64
        state = {"observed": {fp: {}}, "tasks": {}, "attempted": {}}
        with (
            mock.patch.object(test_first.store, "save_remote") as save,
            mock.patch.object(
                test_first.store, "gh", return_value=mock.Mock(returncode=0)
            ) as dispatch,
            mock.patch.object(test_first.api, "pages") as runs,
            mock.patch.object(
                test_first, "result_artifact", side_effect=ValueError("expired")
            ),
        ):

            def tick(dry=False):
                return test_first.ensure_probe(
                    "owner/repo", state, "blob", fp, base, dry
                )["status"]

            self.assertEqual(tick(True), "would_dispatch_preflight")
            save.assert_not_called()
            for attempt in (1, 2):
                self.assertEqual(tick(), "preflight_dispatched")
                reservation = state["tasks"][fp]["probes"][base][-1]["reservation"]
                run = {
                    "id": attempt,
                    "event": "workflow_dispatch",
                    "head_repository": {"full_name": "owner/repo"},
                    "display_title": "adapter-probe-" + reservation,
                    "path": ".github/workflows/adapter-preflight.yml",
                    "head_branch": "main",
                    "head_sha": base,
                    "status": "queued",
                    "html_url": "https://example.test/run",
                    "conclusion": None,
                }
                runs.return_value = [run]
                self.assertEqual(tick(), "awaiting_preflight")
                run.update(status="completed", conclusion="success")
                self.assertEqual(tick(), "preflight_inconclusive")
            self.assertEqual(tick(), "blocked")
            self.assertEqual(dispatch.call_count, 2)
            self.assertTrue(
                all(
                    c.args[0][2] == "adapter-preflight.yml"
                    for c in dispatch.call_args_list
                )
            )
            self.assertFalse(state["attempted"])

    def test_generated_branch_and_pr_resume_after_lost_response(self):
        import contextlib
        from unittest import mock
        import test_first

        fp = "1.99.1:" + "1" * 64
        result = {"binary": "2" * 64, "run_id": 83}
        repo = "owner/repo"
        with tempfile.TemporaryDirectory() as tmp:
            remote, runner = Path(tmp) / "remote.git", Path(tmp) / "runner"
            git(tmp, "clone", "-q", "--bare", "--shared", str(ROOT), str(remote))
            base = git(ROOT, "rev-parse", "HEAD")
            git(remote, "update-ref", "refs/heads/main", base)
            git(
                tmp,
                "clone",
                "-q",
                "--no-checkout",
                "--shared",
                str(remote),
                str(runner),
            )
            accepted = []

            def gh(args):
                if args == ["api", "user"]:
                    return mock.Mock(stdout=json.dumps({"login": "owner", "id": 7}))
                self.assertEqual(args[:2], ["pr", "create"])
                self.assertTrue(
                    args[args.index("--title") + 1].startswith("[agy-maintenance] ")
                )
                head = git(remote, "rev-parse", test_first.branch_name(fp))
                accepted.append({"number": 91, "state": "open", "head": {"sha": head}})
                raise RuntimeError("response lost after GitHub created PR")

            def rest(repository, endpoint):
                if endpoint == "rules/branches/main":
                    return []
                self.assertTrue(endpoint.startswith("pulls?state=all&base=main&head="))
                return accepted

            with (
                contextlib.chdir(runner),
                patch.object(test_first.store, "gh", side_effect=gh),
                patch.object(test_first.api, "api", side_effect=rest),
            ):
                with self.assertRaisesRegex(RuntimeError, "response lost"):
                    test_first.create_pr(repo, fp, base, result, False)
                # Main may advance between the push and the PR response.
                new_base = git(
                    remote,
                    "-c",
                    "user.name=test",
                    "-c",
                    "user.email=test@example.com",
                    "commit-tree",
                    base + "^{tree}",
                    "-p",
                    base,
                    "-m",
                    "advance main",
                )
                git(remote, "update-ref", "refs/heads/main", new_base, base)
                actual = test_first.create_pr(
                    repo, fp, base, result, False, reserved_opening=True
                )
                self.assertEqual(actual, {"status": "generated_pr_exists", "pr": 91})
                self.assertEqual(len(accepted), 1)
                head = accepted[0]["head"]["sha"]
                expected = mechanical.generated_tree(
                    remote, base, fp, result["binary"], result["run_id"]
                )
                self.assertEqual(git(remote, "rev-parse", head + "^{tree}"), expected)
                self.assertEqual(git(remote, "rev-parse", head + "^"), base)
                # Advance main and regenerate on the same PR. Both the ref lease
                # and the whole new tree must match, even after a lost response.
                updated = test_first.create_pr(
                    repo, fp, new_base, result, False, previous_head=head
                )
                new_head = updated["head"]
                self.assertEqual(
                    git(remote, "show", "-s", "--format=%P", new_head),
                    new_base + " " + head,
                )
                self.assertEqual(
                    git(remote, "rev-parse", new_head + "^{tree}"),
                    mechanical.generated_tree(
                        remote, new_base, fp, result["binary"], result["run_id"]
                    ),
                )
                self.assertEqual(
                    test_first.create_pr(
                        repo, fp, new_base, result, False, previous_head=head
                    ),
                    updated,
                )
                ref = "refs/heads/" + test_first.branch_name(fp)
                git(remote, "update-ref", ref, base, new_head)
                refused = test_first.create_pr(
                    repo, fp, new_base, result, False, previous_head=new_head
                )
                self.assertEqual(refused["status"], "blocked")
                self.assertEqual(git(remote, "rev-parse", ref), base)
                self.assertEqual(len(accepted), 1)
