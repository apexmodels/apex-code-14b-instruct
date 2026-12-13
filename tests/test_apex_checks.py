"""Check execution policy, exact snapshots, timeouts and unavailable isolation."""

import copy
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from scripts import apex_check_runner as checks
from scripts.apex_implementation_io import snapshot


def profile():
    return {
        "version": 1,
        "image": "python:3.13-slim",
        "files": ["acceptance.py"],
        "checks": {"unit": {"argv": ["python", "acceptance.py"], "timeout": 5}},
    }


def proposal(root):
    return {
        "version": 1,
        "root": str(root),
        "model": "apex-coder-14b",
        "task": "Fix value",
        "changes": [
            {
                "path": "code.py",
                "content": "value = 2\n",
                "base_sha256": snapshot(root / "code.py"),
            }
        ],
    }


def setup(root):
    (root / "code.py").write_text("value = 1\n")
    (root / "acceptance.py").write_text("from code import value\nassert value == 2\n")


def test_no_host_fallback_when_isolation_unavailable(tmp_path):
    setup(tmp_path)
    with (
        patch.object(checks.shutil, "which", return_value=None),
        patch.object(checks.subprocess, "run") as execute,
    ):
        report = checks.run_checks(
            tmp_path,
            proposal(tmp_path),
            profile(),
            ["code.py"],
            tmp_path / "scratch/report.json",
        )
    assert report["status"] == "blocked"
    execute.assert_not_called()
    assert (tmp_path / "code.py").read_text() == "value = 1\n"


def test_invalid_profiles_rejected_before_execution():
    original = profile()
    assert checks.validate_profile(original)["checks"]["unit"]["cwd"] == "."
    assert "cwd" not in original["checks"]["unit"]
    for value in ("python acceptance.py", [], ["python", "\x00"]):
        invalid = copy.deepcopy(original)
        invalid["checks"]["unit"]["argv"] = value
        with pytest.raises(ValueError):
            checks.validate_profile(invalid)


def test_candidate_snapshot_and_container_arguments(tmp_path):
    setup(tmp_path)
    image = "sha256:" + "a" * 64

    def docker(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0, stdout=image if "inspect" in command else "", stderr=""
        )

    def execute(command, timeout):
        assert command[command.index("--network") + 1] == "none"
        assert "--read-only" in command
        assert "--pull" in command and "never" in command
        assert command[command.index("--user") + 1] == "65534:65534"
        assert command[command.index("--cap-drop") + 1] == "ALL"
        assert command[command.index("--entrypoint") + 1] == "python"
        mount = command[command.index("--mount") + 1]
        candidate = Path(mount.split("source=", 1)[1].split(",target=", 1)[0])
        assert (candidate / "code.py").read_text() == "value = 2\n"
        assert (candidate / "acceptance.py").read_text() == (
            tmp_path / "acceptance.py"
        ).read_text()
        return {
            "status": "passed",
            "exit_code": 0,
            "reason": "",
            "output": "passed\n",
            "elapsed_sec": 0.01,
        }

    with (
        patch.object(checks.shutil, "which", return_value="docker"),
        patch.object(checks.subprocess, "run", side_effect=docker),
        patch.object(checks, "_execute", side_effect=execute),
    ):
        report = checks.run_checks(
            tmp_path,
            proposal(tmp_path),
            profile(),
            ["code.py"],
            tmp_path / "scratch/report.json",
            proposal_file_hash="b" * 64,
        )
    assert report["status"] == "ready_to_apply"
    assert report["proposal_sha256"] == "b" * 64
    assert (tmp_path / "code.py").read_text() == "value = 1\n"
    assert not list((tmp_path / "scratch").glob("apex-check-*"))


def test_model_cannot_edit_acceptance_checks(tmp_path):
    setup(tmp_path)
    candidate = proposal(tmp_path)
    candidate["changes"][0]["path"] = "acceptance.py"
    with pytest.raises(ValueError, match="acceptance"):
        checks.run_checks(
            tmp_path, candidate, profile(), ["code.py"], tmp_path / "report.json"
        )


def test_output_is_bounded_and_process_reaped():
    result = checks._execute(
        [sys.executable, "-c", "import sys; sys.stdout.write('x' * (3 * 1024 * 1024))"],
        5,
    )
    assert result["status"] == "failed"
    assert result["reason"] == "output_limit"
    assert len(result["output"].encode()) <= 2 * 1024 * 1024


def test_check_timeout():
    result = checks._execute([sys.executable, "-c", "import time; time.sleep(5)"], 0.1)
    assert result["status"] == "failed"
    assert result["reason"] == "timeout"


def test_failed_checks_drive_an_audited_bounded_repair(tmp_path):
    import io
    import json
    from scripts import apex_implementation_client as client

    setup(tmp_path)
    first = proposal(tmp_path)
    first_path = tmp_path / "proposal.json"
    first_path.write_text(json.dumps(first))
    result = {
        "status": "proposed",
        "proposal": str(first_path),
        "proposal_sha256": snapshot(first_path),
        "model_calls": [],
        "ask": "Fix value",
        "session": "repair-fixture",
    }
    observed = []

    def run_checks(root, candidate, policy, sources, output, *args, **kwargs):
        observed.append(candidate)
        if len(observed) == 1:
            log = tmp_path / "failure.log"
            log.write_text("expected value 3 but got 2")
            return {
                "status": "failed",
                "suggested_response": "Repair the failing value",
                "checks": [
                    {
                        "status": "failed",
                        "check_id": "unit",
                        "exit_code": 1,
                        "reason": "",
                        "log": str(log),
                    }
                ],
            }
        assert candidate["changes"][0]["content"] == "value = 3\n"
        return {
            "status": "ready_to_apply",
            "suggested_response": "Review verified candidate",
            "checks": [],
        }

    def respond(request, timeout):
        body = json.loads(request.data)
        prompt = json.loads(body["messages"][-1]["content"])
        assert prompt["intent"] == "repair"
        assert prompt["ask"] == "Fix value"
        assert prompt["pinned_requirements"] == ["Preserve the existing API"]
        assert (
            "expected value 3" in prompt["observed_check_failures"][0]["output_excerpt"]
        )
        source = next(
            entry for entry in prompt["context"] if entry["path"] == "code.py"
        )
        assert source["failed_candidate"] is True
        assert source["content"] == "value = 2\n"
        assert (
            "Do not return the same failed candidate" in body["messages"][0]["content"]
        )
        reply = {
            "done": True,
            "done_reason": "stop",
            "model": "apex-coder-14b",
            "prompt_eval_count": 12,
            "eval_count": 8,
            "message": {
                "content": json.dumps(
                    {"files": [{"path": "code.py", "content": "value = 3\n"}]}
                )
            },
        }
        return io.BytesIO(json.dumps(reply).encode())

    with (
        patch.object(checks, "run_checks", side_effect=run_checks),
        patch.object(client.urllib.request, "urlopen", side_effect=respond),
    ):
        repaired = checks.verify_and_repair(
            tmp_path,
            result,
            profile(),
            ["code.py"],
            ["code.py"],
            [],
            client.DEFAULT_ENDPOINT,
            client.DEFAULT_MODEL,
            max_repairs=1,
            requirements=["Preserve the existing API"],
        )
    assert repaired["status"] == "ready_to_apply"
    assert len(repaired["model_calls"]) == 1
    assert len(observed) == 2
    assert (tmp_path / "code.py").read_text() == "value = 1\n"
    assert Path(repaired["receipt"]).exists()


def test_acceptance_hardlink_alias_is_immutable(tmp_path):
    setup(tmp_path)
    (tmp_path / "alias.py").hardlink_to(tmp_path / "acceptance.py")
    candidate = proposal(tmp_path)
    candidate["changes"][0].update(
        path="alias.py", base_sha256=snapshot(tmp_path / "alias.py")
    )
    with pytest.raises(ValueError, match="acceptance"):
        checks.run_checks(
            tmp_path, candidate, profile(), ["code.py"], tmp_path / "report.json"
        )


def test_identical_functional_repair_stops_without_rerunning_checks(
    tmp_path, monkeypatch
):
    import json
    from scripts import apex_implement

    setup(tmp_path)
    candidate = proposal(tmp_path)
    original = tmp_path / "proposal.json"
    original.write_text(json.dumps(candidate))
    log = tmp_path / "failure.log"
    log.write_text("rejected permission grant")
    check_calls = []

    def failed(*args, **kwargs):
        check_calls.append(args[1])
        return {
            "status": "failed",
            "suggested_response": "repair",
            "checks": [
                {
                    "status": "failed",
                    "check_id": "unit",
                    "exit_code": 1,
                    "reason": "",
                    "log": str(log),
                }
            ],
        }

    def repeat(task, context, allowed, *args):
        from scripts.apex_model_audit import record_model_call

        record_model_call(
            "/api/chat", {"model": "apex-coder-14b"}, {"model": "apex-coder-14b"}
        )
        return [
            {"path": c["path"], "content": c["content"]} for c in candidate["changes"]
        ]

    monkeypatch.setattr(checks, "run_checks", failed)
    monkeypatch.setattr(apex_implement, "generate_files", repeat)
    result = checks.verify_and_repair(
        tmp_path,
        {
            "proposal": str(original),
            "proposal_sha256": snapshot(original),
            "model_calls": [],
        },
        profile(),
        ["code.py"],
        ["code.py"],
        [],
        "unused",
        "apex-coder-14b",
    )
    assert len(check_calls) == len(result["model_calls"]) == 1
    assert result["status"] == "failed"
    assert result["proposal"] == str(original)
    receipt = json.loads(Path(result["rejected_repair_receipt"]).read_text())
    assert receipt["status"] == "failed"
    assert receipt["verification"] is None
