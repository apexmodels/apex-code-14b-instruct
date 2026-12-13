import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from scripts import apex_reliability_eval as evaluation


@pytest.mark.parametrize(
    ("initial", "final", "duplicate", "expected"),
    [
        ("ready_to_apply", "ready_to_apply", False, (True, True, False, False)),
        ("failed", "ready_to_apply", False, (False, True, True, False)),
        ("failed", "failed", True, (False, False, False, True)),
        (None, "blocked", False, (False, False, False, False)),
    ],
)
def test_score_reports_verified_acceptance_and_unknown_tokens(
    initial, final, duplicate, expected
):
    result = {
        "status": final,
        "model_calls": [
            {"prompt_tokens": 15, "output_tokens": 7},
            {"prompt_tokens": 21},
        ],
    }
    if duplicate:
        result["rejected_repair_receipt"] = "rejected.json"
    metrics = evaluation.classify(result, {"status": initial} if initial else None)
    assert (
        tuple(
            metrics[key]
            for key in ("first_pass", "accepted", "repaired", "duplicate_repair")
        )
        == expected
    )
    assert metrics["model_calls"] == 2
    assert metrics["prompt_tokens"] == 36
    assert metrics["output_tokens"] is None


def test_symbol_case_uses_explicit_file_and_immutable_profile(tmp_path, monkeypatch):
    calls = []

    def work(argv, **kwargs):
        calls.append(argv)
        root = Path(argv[argv.index("--root") + 1])
        assert (root / "bot.py").stat().st_size > 48_000
        assert argv[argv.index("--file") + 1] == "bot.py"
        assert argv[argv.index("--edit-symbol") + 1] == "bot.py:Bot.help_reply"
        assert argv[argv.index("--check-profile") + 1] == str(root / "checks.json")
        assert "--context" not in argv
        assert "acceptance.py" not in argv
        return CompletedProcess(
            argv, 1, json.dumps({"status": "blocked", "model_calls": []}), ""
        )

    monkeypatch.setattr(evaluation.subprocess, "run", work)
    case = next(case for case in evaluation.CASES if case.name == "telegram_help")
    result = evaluation.run_case(case, tmp_path, "apex-coder-14b", "unused", 1)
    assert len(calls) == 1
    assert result["status"] == "blocked"
    assert not result["accepted"]
    assert set(result["inputs_sha256"]) == {"bot.py", "acceptance.py", "checks.json"}
