"""Offline regression checks for model proposals and source-file boundaries."""

import io
import json
from unittest.mock import patch

import pytest

from scripts import apex_implementation_client as client
from scripts import apex_implement as harness
from scripts.apex_implementation_io import (
    apply_proposal,
    safe_path,
    snapshot,
    validate_files,
)


def proposal(root, changes):
    return {
        "version": 1,
        "root": str(root.resolve()),
        "model": "apex-coder-14b",
        "task": "test",
        "changes": changes,
    }


def change(path, content, base=None):
    return {"path": path, "content": content, "base_sha256": base}


@pytest.mark.parametrize(
    "name",
    [
        "../outside.py",
        "/tmp/out.py",
        ".git/config",
        ".ssh/key",
        ".env",
        "config/.env.local",
        "",
        "a/../b.py",
    ],
)
def test_unsafe_paths(tmp_path, name):
    with pytest.raises(ValueError):
        safe_path(tmp_path, name)


def test_parent_and_dangling_symlinks_rejected(tmp_path):
    (tmp_path / "actual").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "actual", target_is_directory=True)
    (tmp_path / "dangling").symlink_to(tmp_path / "missing")
    for name in ("link/code.py", "dangling"):
        with pytest.raises(ValueError):
            safe_path(tmp_path, name)


def test_empty_file_hash_is_not_absent(tmp_path):
    path = tmp_path / "empty.py"
    assert snapshot(path) is None
    path.write_bytes(b"")
    assert snapshot(path) is not None


@pytest.mark.parametrize(
    "files",
    [
        [],
        [{"path": "a.py", "content": "x = 1"}] * 2,
        [{"path": "other.py", "content": "x = 1"}],
        [{"path": "a.py", "content": "bad("}],
        [{"path": "a.py", "content": "\x00"}],
        [{"path": "a.py", "content": 3}],
        [{"path": "a.py", "content": "pass", "extra": True}],
    ],
)
def test_malformed_proposals(tmp_path, files):
    with pytest.raises((ValueError, SyntaxError)):
        validate_files(tmp_path, files, ["a.py"])


def test_apply_preserves_permissions_and_allows_new_files(tmp_path):
    old = tmp_path / "old.py"
    old.write_text("x = 0\n")
    old.chmod(0o755)
    changes = [
        change("old.py", "x = 1\n", snapshot(old)),
        change("new/data.txt", "not Python (", None),
    ]
    assert apply_proposal(tmp_path, proposal(tmp_path, changes)) == [
        "old.py",
        "new/data.txt",
    ]
    assert old.read_text() == "x = 1\n"
    assert old.stat().st_mode & 0o777 == 0o755
    assert (tmp_path / "new/data.txt").read_text() == "not Python ("


def test_all_changes_validated_before_writing(tmp_path):
    path = tmp_path / "a.py"
    path.write_text("original = True\n")
    changes = [
        change("a.py", "changed = True\n", snapshot(path)),
        change("b.py", "broken("),
    ]
    with pytest.raises((ValueError, SyntaxError)):
        apply_proposal(tmp_path, proposal(tmp_path, changes))
    assert path.read_text() == "original = True\n"
    assert not (tmp_path / "b.py").exists()


def test_stale_and_newly_created_files_rejected(tmp_path):
    path = tmp_path / "a.py"
    changes = [change("a.py", "value = 1\n")]
    path.write_text("value = 2\n")
    with pytest.raises(ValueError):
        apply_proposal(tmp_path, proposal(tmp_path, changes))
    changes[0]["base_sha256"] = snapshot(path)
    path.write_text("value = 3\n")
    with pytest.raises(ValueError):
        apply_proposal(tmp_path, proposal(tmp_path, changes))
    assert path.read_text() == "value = 3\n"


def test_wrong_root_and_version_rejected(tmp_path):
    doc = proposal(tmp_path, [change("a.py", "pass\n")])
    for key, value in (("root", "/elsewhere"), ("version", 2), ("version", True)):
        invalid = {**doc, key: value}
        with pytest.raises(ValueError):
            apply_proposal(tmp_path, invalid)
    assert not (tmp_path / "a.py").exists()


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"[]",
        b'{"done":false}',
        b'{"done":true,"done_reason":"length"}',
        b'{"error":"unavailable"}',
        b"x" * (2 * 1024 * 1024 + 1),
    ],
)
def test_client_rejects_bad_responses(data):
    with patch.object(client.urllib.request, "urlopen", return_value=io.BytesIO(data)):
        with pytest.raises(ValueError):
            client.post_json(client.DEFAULT_ENDPOINT, "/api/chat", {})


def test_client_sends_actual_schema_and_generation_options():
    expected = [{"path": "new.py", "content": "value = 1\n"}]
    response = {
        "model": "apex-coder-14b",
        "done": True,
        "done_reason": "stop",
        "message": {"content": json.dumps({"files": expected})},
    }

    def respond(request, timeout):
        body = json.loads(request.data)
        assert timeout == 300
        assert isinstance(body["format"], dict)
        assert body["format"]["properties"]["files"]["items"]["properties"]["path"][
            "enum"
        ] == ["new.py"]
        assert body["keep_alive"] == "30m"
        assert body["options"]["temperature"] == 0
        assert body["stream"] is False
        assert "messages" in body
        return io.BytesIO(json.dumps(response).encode())

    with patch.object(client.urllib.request, "urlopen", side_effect=respond):
        assert client.generate_files("Implement", [], ["new.py"]) == expected


def test_warmup_loads_requested_model():
    with patch.object(client, "post_json", return_value={"done": True}) as post:
        client.warmup()
    endpoint, route, payload = post.call_args.args
    assert route == "/api/generate"
    assert payload["model"] == "apex-coder-14b"
    assert payload["prompt"] == ""
    assert payload["keep_alive"] == "30m"


def test_generate_uses_cards_and_does_not_write_source(tmp_path, monkeypatch):
    (tmp_path / "AGENTS.md").write_text("Respect repository instructions\n")
    (tmp_path / "old.py").write_text("value = 0\n")
    (tmp_path / "reference.txt").write_text("Reference data\n")
    output = tmp_path / "proposal.json"

    def generate(task, context, allowed, endpoint, model):
        assert allowed == ["old.py", "new.py"]
        assert model == "apex-coder-14b"
        by_path = {item["path"]: item for item in context}
        assert by_path["old.py"]["content"] == "value = 0\n"
        assert by_path["new.py"]["content"] is None
        assert by_path["reference.txt"]["editable"] is False
        assert by_path["AGENTS.md"]["instructions"] is True
        return [
            {"path": "old.py", "content": "value = 1\n"},
            {"path": "new.py", "content": "value = 2\n"},
        ]

    monkeypatch.setattr(harness, "generate_files", generate)
    doc = harness.generate_proposal(
        tmp_path, "Implement", ["old.py", "new.py"], ["reference.txt"], output
    )
    assert json.loads(output.read_text()) == doc
    assert (tmp_path / "old.py").read_text() == "value = 0\n"
    assert not (tmp_path / "new.py").exists()
    assert (
        harness.main(["apply", "--root", str(tmp_path), "--proposal", str(output)]) == 0
    )
    assert (tmp_path / "new.py").read_text() == "value = 2\n"


def test_generate_rejects_changes_during_inference(tmp_path, monkeypatch):
    source = tmp_path / "a.py"
    source.write_text("value = 0\n")

    def mutate(*args):
        source.write_text("value = 99\n")
        return [{"path": "a.py", "content": "value = 1\n"}]

    monkeypatch.setattr(harness, "generate_files", mutate)
    with pytest.raises(ValueError, match="changed during"):
        harness.generate_proposal(
            tmp_path, "Implement", ["a.py"], [], tmp_path / "proposal.json"
        )
    assert not (tmp_path / "proposal.json").exists()
    assert source.read_text() == "value = 99\n"


def test_artifact_cannot_overwrite_context_or_existing_file(tmp_path, monkeypatch):
    ref = tmp_path / "ref.txt"
    ref.write_text("reference")

    def fail(*args):
        raise AssertionError("Should fail before inference")

    monkeypatch.setattr(harness, "generate_files", fail)
    with pytest.raises(ValueError):
        harness.generate_proposal(tmp_path, "Implement", ["new.py"], ["ref.txt"], ref)
    assert ref.read_text() == "reference"


def test_context_limit_checked_before_inference(tmp_path, monkeypatch):
    (tmp_path / "huge.txt").write_text("x" * 48001)

    def fail(*args):
        raise AssertionError("Should fail before inference")

    monkeypatch.setattr(harness, "generate_files", fail)
    with pytest.raises(ValueError, match="Context exceeds"):
        harness.generate_proposal(
            tmp_path, "Implement", ["new.py"], ["huge.txt"], tmp_path / "proposal.json"
        )


def test_cli_returns_failure_for_missing_proposal(tmp_path):
    assert (
        harness.main(
            [
                "apply",
                "--root",
                str(tmp_path),
                "--proposal",
                str(tmp_path / "absent.json"),
            ]
        )
        == 1
    )


def test_replace_failure_restores_entire_batch(tmp_path, monkeypatch):
    from scripts import apex_implementation_io as implementation_io

    (tmp_path / "a.py").write_text("value = 0\n")
    (tmp_path / "b.py").write_text("value = 0\n")
    changes = [
        change(name, "value = 1\n", snapshot(tmp_path / name))
        for name in ("a.py", "b.py")
    ]
    real_replace = implementation_io.os.replace
    count = 0

    def fail_second(source, target):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("simulated disk write failure")
        return real_replace(source, target)

    monkeypatch.setattr(implementation_io.os, "replace", fail_second)
    with pytest.raises(OSError, match="simulated"):
        apply_proposal(tmp_path, proposal(tmp_path, changes))
    assert (tmp_path / "a.py").read_text() == "value = 0\n"
    assert (tmp_path / "b.py").read_text() == "value = 0\n"
    assert not list(tmp_path.glob(".apex-*"))


def test_output_paths_cannot_be_ancestors_of_each_other(tmp_path):
    files = [
        {"path": "package", "content": "parent"},
        {"path": "package/code.py", "content": "value = 1\n"},
    ]
    with pytest.raises(ValueError, match="conflict"):
        validate_files(tmp_path, files, [f["path"] for f in files])


def test_input_budget_accounts_for_serialized_context():
    context = [{"path": "data.txt", "content": "x" * 50000}]
    with patch.object(client, "post_json") as post:
        with pytest.raises(ValueError, match="budget"):
            client.generate_files("Implement", context, ["new.py"])
    post.assert_not_called()


def test_invalid_python_gets_bounded_model_repair(tmp_path, monkeypatch):
    calls = []

    def generate(task, *args):
        calls.append(task)
        return [
            {"path": "a.py", "content": "broken(" if len(calls) == 1 else "value = 1\n"}
        ]

    monkeypatch.setattr(harness, "generate_files", generate)
    doc = harness.generate_proposal(
        tmp_path, "Implement", ["a.py"], [], tmp_path / "proposal.json", attempts=2
    )
    assert len(calls) == 2
    assert "SyntaxError" in calls[1]
    assert "Rejected line 1: broken(" in calls[1]
    assert doc["changes"][0]["content"] == "value = 1\n"
    assert not (tmp_path / "a.py").exists()


def test_duplicate_invalid_draft_stops_before_retry_budget(tmp_path, monkeypatch):
    calls = []

    def generate(task, *args):
        calls.append(task)
        return [{"path": "a.py", "content": "broken("}]

    monkeypatch.setattr(harness, "generate_files", generate)
    with pytest.raises(ValueError, match="repeated a rejected draft after 2 attempts"):
        harness.generate_proposal(
            tmp_path, "Implement", ["a.py"], [], tmp_path / "proposal.json", attempts=3
        )
    assert len(calls) == 2
    assert not (tmp_path / "proposal.json").exists()


def test_new_files_and_directories_removed_when_batch_fails(tmp_path, monkeypatch):
    from scripts import apex_implementation_io as implementation_io

    (tmp_path / "existing.py").write_text("value = 0\n")
    changes = [
        change("new/nested/code.py", "value = 1\n"),
        change("existing.py", "value = 2\n", snapshot(tmp_path / "existing.py")),
    ]
    real_replace = implementation_io.os.replace
    count = 0

    def fail_second(source, target):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("write failed")
        return real_replace(source, target)

    monkeypatch.setattr(implementation_io.os, "replace", fail_second)
    with pytest.raises(OSError, match="write failed"):
        apply_proposal(tmp_path, proposal(tmp_path, changes))
    assert not (tmp_path / "new").exists()
    assert (tmp_path / "existing.py").read_text() == "value = 0\n"


def test_rollback_failure_keeps_recovery_backup(tmp_path, monkeypatch):
    from scripts import apex_implementation_io as implementation_io

    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("value = 0\n")
    changes = [
        change(name, "value = 1\n", snapshot(tmp_path / name))
        for name in ("a.py", "b.py")
    ]
    real_replace = implementation_io.os.replace
    count = 0

    def fail_after_first(source, target):
        nonlocal count
        count += 1
        if count > 1:
            raise OSError("persistent disk failure")
        return real_replace(source, target)

    monkeypatch.setattr(implementation_io.os, "replace", fail_after_first)
    with pytest.raises(OSError, match="rollback needs recovery"):
        apply_proposal(tmp_path, proposal(tmp_path, changes))
    (backup,) = list(tmp_path.glob(".apex-backup-*"))
    assert backup.read_text() == "value = 0\n"
    assert (tmp_path / "b.py").read_text() == "value = 0\n"


def test_large_symbol_edit_leaves_unselected_bytes_intact(tmp_path, monkeypatch):
    padding = "# SENSITIVE-TO-SCOPE\r\n" * 3000
    before = (
        padding + "class Bot:\r\n    @(\r\n        staticmethod\r\n    )\r\n"
        "    async def guard():\r\n        return False\r\n\r\n    untouched = 1"
    )
    path = tmp_path / "bot.py"
    path.write_bytes(before.encode())

    def draft(task, context, allowed, *args):
        assert allowed == ["bot.py"]
        entry = context[0]
        assert entry["edit_symbol"] == "Bot.guard"
        assert "SENSITIVE-TO-SCOPE" not in entry["content"]
        assert entry["content"].startswith("    @(\r\n")
        return [
            {"path": "bot.py", "content": entry["content"].replace("False", "True")}
        ]

    monkeypatch.setattr(harness, "generate_files", draft)
    candidate = harness.generate_proposal(
        tmp_path,
        "Fix guard",
        ["bot.py"],
        [],
        tmp_path / "proposal.json",
        symbols={"bot.py": "Bot.guard"},
    )
    assert path.read_bytes() == before.encode()
    harness.apply_proposal(tmp_path, candidate)
    assert path.read_bytes() == before.replace("False", "True").encode()


@pytest.mark.parametrize(
    "replacement",
    [
        "    def wrong(self): pass",
        "    async def guard(self): pass",
        "    def guard(self): pass\n    other = True",
        "    def guard(self): pass\nother = True",
        "def guard(self): pass",
    ],
)
def test_symbol_edit_rejects_scope_escape(tmp_path, monkeypatch, replacement):
    path = tmp_path / "bot.py"
    baseline = "class Bot:\n    def guard(self): pass\n"
    path.write_text(baseline)
    monkeypatch.setattr(
        harness,
        "generate_files",
        lambda *args: [{"path": "bot.py", "content": replacement}],
    )
    output = tmp_path / "candidate.json"
    with pytest.raises(ValueError, match="repeated a rejected draft"):
        harness.generate_proposal(
            tmp_path,
            "Fix guard",
            ["bot.py"],
            [],
            output,
            symbols={"bot.py": "Bot.guard"},
        )
    assert not output.exists()
    assert path.read_text() == baseline
