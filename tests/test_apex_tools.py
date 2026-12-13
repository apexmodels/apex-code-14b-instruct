"""Supervisor-selected negative cases for tool contracts and repository scope."""

import copy
import json

import pytest

from scripts.apex_tool_protocol import validate_action


def action(tool, arguments):
    return {
        "version": 1,
        "intent": tool if tool in {"finish", "blocked"} else "investigate",
        "ask": "Investigate the requested behavior",
        "suggested_response": "",
        "action": {"tool": tool, "arguments": arguments},
    }


def test_action_defaults_do_not_mutate_caller():
    request = action("read_file", {"path": "code.py"})
    before = copy.deepcopy(request)
    assert validate_action(request)["action"]["arguments"] == {
        "path": "code.py",
        "start": 1,
        "count": 100,
    }
    assert request == before


@pytest.mark.parametrize(
    "tool,args",
    [
        ("execute", {"command": "echo hi"}),
        ("read_file", {"path": "a.py", "count": True}),
        ("read_file", {"path": "a.py", "count": 201}),
        ("search_code", {"query": ""}),
        ("search_code", {"query": "x", "paths": ["a", "a"]}),
        ("inspect_symbols", {"paths": []}),
        ("finish", {"summary": "ok", "command": "run"}),
        ("blocked", {"reason": "\x00"}),
    ],
)
def test_invalid_tool_arguments(tool, args):
    with pytest.raises(ValueError):
        validate_action(action(tool, args))


def test_outer_schema_is_strict():
    request = action("finish", {"summary": "Done investigating"})
    for modified in (
        {**request, "version": True},
        {**request, "intent": "investigate"},
        {**request, "verified": True},
    ):
        with pytest.raises(ValueError):
            validate_action(modified)


def repo_tools(root, scopes):
    from scripts.apex_repository_tools import RepositoryTools

    return RepositoryTools(root, scopes)


def test_ranged_read_and_literal_search(tmp_path):
    path = tmp_path / "code.py"
    path.write_text("def value():\n    return '[literal]'\n")
    tools = repo_tools(tmp_path, ["code.py"])
    read = tools.dispatch(
        validate_action(
            action("read_file", {"path": "code.py", "start": 2, "count": 1})
        )
    )
    assert read["sources"][0]["path"] == "code.py"
    assert len(read["sources"][0]["sha256"]) == 64
    assert "[literal]" in json.dumps(read["data"])
    found = tools.dispatch(
        validate_action(action("search_code", {"query": "[literal]"}))
    )
    assert len(found["data"]) == 1
    assert found["data"][0]["line"] == 2
    assert found["truncated"] is False


def test_search_marks_truncation(tmp_path):
    (tmp_path / "code.py").write_text("x\nx\nx\n")
    tools = repo_tools(tmp_path, ["code.py"])
    found = tools.dispatch(
        validate_action(action("search_code", {"query": "x", "limit": 1}))
    )
    assert len(found["data"]) == 1
    assert found["truncated"] is True


def test_manifest_scope_prevents_other_files_and_symlinks(tmp_path):
    (tmp_path / "allowed.py").write_text("value = 1\n")
    (tmp_path / "secret.py").write_text("secret = 1\n")
    tools = repo_tools(tmp_path, ["allowed.py"])
    with pytest.raises(ValueError):
        tools.dispatch(validate_action(action("read_file", {"path": "secret.py"})))
    (tmp_path / "allowed.py").unlink()
    (tmp_path / "allowed.py").symlink_to(tmp_path / "secret.py")
    with pytest.raises(ValueError):
        tools.dispatch(validate_action(action("read_file", {"path": "allowed.py"})))


@pytest.mark.parametrize(
    "path", ["../outside.py", "/tmp/out.py", ".git/config", ".env", ".aws/key"]
)
def test_bad_scopes(tmp_path, path):
    with pytest.raises(ValueError):
        repo_tools(tmp_path, [path])


def test_symbol_inspection_never_imports_source(tmp_path):
    (tmp_path / "code.py").write_text(
        "raise RuntimeError('must not execute')\ndef compute(value: int) -> int:\n    return value\n"
    )
    tools = repo_tools(tmp_path, ["code.py"])
    result = tools.dispatch(
        validate_action(action("inspect_symbols", {"paths": ["code.py"]}))
    )
    assert "compute" in json.dumps(result["data"])


def test_size_and_manifest_budgets(tmp_path):
    (tmp_path / "huge.py").write_bytes(b"x" * (256 * 1024 + 1))
    tools = repo_tools(tmp_path, ["huge.py"])
    with pytest.raises(ValueError):
        tools.dispatch(validate_action(action("read_file", {"path": "huge.py"})))
    from scripts.apex_repository_tools import RepositoryTools

    (tmp_path / "other.py").write_text("pass\n")
    with pytest.raises(ValueError):
        RepositoryTools(tmp_path, ["."], max_files=1)
