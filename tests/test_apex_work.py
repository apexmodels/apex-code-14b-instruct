"""End-to-end offline fixtures for automatic ApexCode routing and evidence."""

import io
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch


from scripts import apex_implementation_client as client


def action(tool, arguments):
    return {
        "version": 1,
        "intent": tool if tool in {"finish", "blocked"} else "investigate",
        "ask": "Investigate",
        "suggested_response": "",
        "action": {"tool": tool, "arguments": arguments},
    }


def model_server(actions, generated=None, before_finish=None):
    requests = []
    iterator = iter(actions)

    def respond(request, timeout):
        body = json.loads(request.data)
        requests.append(body)
        if "action" in body["format"].get("properties", {}):
            content = next(iterator)
            if content["action"]["tool"] == "finish" and before_finish:
                before_finish()
        elif "plan" in body["format"].get("properties", {}):
            content = {
                "intent": "plan",
                "ask": "Fix the value",
                "suggested_response": "Inspect source",
                "summary": "Inspect and propose the change",
                "important": [],
                "background": [],
                "plan": [
                    "Inspect affected code",
                    "Propose the fix",
                    "Verify with selected checks",
                ],
            }
        else:
            content = {
                "files": generated or [{"path": "code.py", "content": "value = 2\n"}]
            }
        envelope = {
            "done": True,
            "done_reason": "stop",
            "model": "apex-coder-14b",
            "message": {"content": json.dumps(content)},
            "prompt_eval_count": 10,
            "eval_count": 5,
            "total_duration": 1000,
        }
        return io.BytesIO(json.dumps(envelope).encode())

    return respond, requests


def run(root, **options):
    from scripts.apex_investigation import run_work

    return run_work(
        root=root,
        task="Fix the value",
        files=["code.py"],
        scopes=["code.py"],
        contexts=[],
        important=["Keep the public API"],
        output=root / "scratch/proposal.json",
        session="test-work",
        state_path=None,
        endpoint=client.DEFAULT_ENDPOINT,
        model=client.DEFAULT_MODEL,
        max_steps=options.pop("max_steps", 8),
        **options,
    )


def test_work_calls_model_investigates_and_generates_receipt(tmp_path):
    (tmp_path / "code.py").write_text("value = 1\n")
    respond, requests = model_server(
        [
            action("read_file", {"path": "code.py"}),
            action(
                "finish", {"summary": "Read the existing value", "paths": ["code.py"]}
            ),
        ]
    )
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        result = run(tmp_path)
    assert result["status"] == "proposed"
    receipt = json.loads((tmp_path / "scratch/proposal.json.receipt.json").read_text())
    assert len(receipt["model_calls"]) == 4
    assert all(
        call["requested_model"] == "apex-coder-14b" for call in receipt["model_calls"]
    )
    assert all(call["prompt_tokens"] == 10 for call in receipt["model_calls"])
    assert receipt["proposal_sha256"]
    assert (tmp_path / "code.py").read_text() == "value = 1\n"
    assert len(requests) == 4
    assert "Keep the public API" in requests[0]["messages"][-1]["content"]
    assert "code.py" in requests[1]["messages"][-1]["content"]


def test_tool_policy_rejects_out_of_scope_read(tmp_path):
    (tmp_path / "code.py").write_text("value = 1\n")
    (tmp_path / "other.py").write_text("secret = 3\n")
    respond, requests = model_server(
        [
            action("read_file", {"path": "other.py"}),
            action("blocked", {"reason": "Required file is outside scope"}),
        ]
    )
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        result = run(tmp_path)
    assert result["status"] == "blocked"
    assert "secret = 3" not in json.dumps(requests)
    assert not (tmp_path / "scratch/proposal.json").exists()


def test_stale_evidence_blocks_codegen(tmp_path):
    source = tmp_path / "code.py"
    source.write_text("value = 1\n")
    respond, requests = model_server(
        [
            action("read_file", {"path": "code.py"}),
            action("finish", {"summary": "Ready", "paths": ["code.py"]}),
        ],
        before_finish=lambda: source.write_text("value = 99\n"),
    )
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        result = run(tmp_path)
    assert result["status"] == "blocked"
    assert "stale" in result["suggested_response"].lower()
    assert len(requests) == 3
    assert not (tmp_path / "scratch/proposal.json").exists()


def test_unavailable_model_never_falls_back(tmp_path):
    from urllib.error import URLError

    (tmp_path / "code.py").write_text("value = 1\n")
    with patch.object(
        client.urllib.request, "urlopen", side_effect=URLError("unavailable")
    ):
        result = run(tmp_path)
    assert result["status"] == "blocked"
    assert not (tmp_path / "scratch/proposal.json").exists()
    assert (tmp_path / "code.py").read_text() == "value = 1\n"


def test_resume_does_not_repeat_completed_read(tmp_path):
    (tmp_path / "code.py").write_text("value = 1\n")
    respond, _ = model_server([action("read_file", {"path": "code.py"})])
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        assert run(tmp_path, max_steps=1)["status"] == "blocked"
    respond, requests = model_server(
        [action("finish", {"summary": "Use the saved read", "paths": ["code.py"]})]
    )
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        assert run(tmp_path)["status"] == "proposed"
    assert len(requests) == 2
    assert "observations" in requests[0]["messages"][-1]["content"]


def test_entry_point_help_works_outside_repo(tmp_path):
    entry = Path(__file__).resolve().parents[1] / "scripts/apex_work.py"
    result = subprocess.run(
        [sys.executable, str(entry), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "--task" in result.stdout


def test_completed_source_read_restricts_available_tools(tmp_path):
    (tmp_path / "code.py").write_text("value = 1\n")
    respond, requests = model_server(
        [
            action("read_file", {"path": "code.py"}),
            action("finish", {"summary": "Ready", "paths": ["code.py"]}),
        ]
    )
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        assert run(tmp_path)["status"] == "proposed"
    enum = requests[2]["format"]["properties"]["action"]["properties"]["tool"]["enum"]
    assert enum == ["finish", "blocked"]


def test_verification_status_is_persisted_separately_from_model_notes(tmp_path):
    from scripts.apex_investigation import checkpoint_verification
    from scripts.apex_context import ContextStore
    from scripts.apex_implementation_io import snapshot

    (tmp_path / "code.py").write_text("value = 1\n")
    respond, _ = model_server(
        [
            action("read_file", {"path": "code.py"}),
            action("finish", {"summary": "Ready", "paths": ["code.py"]}),
        ]
    )
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        result = run(tmp_path)
    assert result["state"]
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "status": "ready_to_apply",
                "proposal_sha256": result["proposal_sha256"],
                "checks": [{"status": "passed", "exit_code": 0, "reason": ""}],
                "image_id": "sha256:" + "a" * 64,
                "snapshot_sha256": "b" * 64,
            }
        )
    )
    verified = {**result, "status": "ready_to_apply", "verification": str(report)}
    checkpoint_verification(tmp_path, verified)
    with ContextStore(Path(result["state"]), tmp_path) as store:
        row = store.conn.execute("SELECT state FROM apex_runs").fetchone()
        state = json.loads(row[0])
        assert state["status"] == "ready_to_apply"
        assert state["candidate"]["sha256"] == snapshot(Path(result["proposal"]))


def test_direct_mode_uses_one_model_call_and_retains_context(tmp_path):
    (tmp_path / "code.py").write_text("value = 1\n")
    respond, requests = model_server([])
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        result = run(tmp_path, mode="auto")
    assert result["status"] == "proposed"
    assert result["mode"] == "direct"
    assert len(requests) == 1
    assert len(result["model_calls"]) == 1
    assert "Keep the public API" in requests[0]["messages"][-1]["content"]
    assert (tmp_path / "code.py").read_text() == "value = 1\n"


def test_ready_checkpoint_rejects_missing_successful_checks(tmp_path):
    import pytest
    from scripts.apex_investigation import checkpoint_verification

    (tmp_path / "code.py").write_text("value = 1\n")
    respond, _ = model_server([])
    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        result = run(tmp_path, mode="direct")
    report = tmp_path / "fake-report.json"
    report.write_text(
        json.dumps(
            {
                "status": "ready_to_apply",
                "proposal_sha256": result["proposal_sha256"],
                "checks": [],
                "image_id": "sha256:" + "a" * 64,
                "snapshot_sha256": "b" * 64,
            }
        )
    )
    with pytest.raises(ValueError, match="successful checks"):
        checkpoint_verification(
            tmp_path,
            {**result, "status": "ready_to_apply", "verification": str(report)},
        )
