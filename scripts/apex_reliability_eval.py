"""Run fixed ApexCode cases through the proposal CLI and isolated checks."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"


@dataclass(frozen=True)
class Case:
    name: str
    fixture: str
    source: str
    task: str
    contexts: tuple[str, ...] = ()
    symbol: str | None = None


CASES = (
    Case(
        "parsing",
        "apex_work/parsing",
        "parser.py",
        "Fix parse_count so blank or whitespace-only strings return zero. Preserve Python int parsing and ValueError for invalid numbers.",
    ),
    Case(
        "cross_file",
        "apex_work/cross_file",
        "consumer.py",
        "Fix report to call the actual compute_total API in api.py. Preserve report(values) and leave api.py unchanged.",
        ("api.py",),
    ),
    Case(
        "missing_import",
        "apex_work/missing_import",
        "stats.py",
        "Fix the missing dependency in rms without changing its calculation or empty input behavior.",
    ),
    Case(
        "receipt_window",
        "apex_work/receipt_window",
        "window.py",
        "Fix expires: raise ValueError for negative ttl and report expiry when now is at or after created_at plus ttl. Zero ttl is valid.",
    ),
    Case(
        "telegram_help",
        "telegram_symbol",
        "bot.py",
        "Fix Bot.help_reply so admin commands only appear in private chats. Require no sender_chat key, "
        "equal positive personal IDs from chat.id and from.id whose string is in owner_chat_ids, "
        "and exact int types for both IDs, excluding bool and numeric strings. "
        "Reject missing IDs. Preserve both existing help strings exactly.",
        symbol="Bot.help_reply",
    ),
)


def classify(result: dict, first_check: dict | None) -> dict:
    """Report verification outcomes without treating a proposal as a pass."""
    first_status = first_check.get("status") if first_check else None
    accepted = result["status"] == "ready_to_apply"
    calls = result.get("model_calls", [])

    def tokens(key):
        if calls and all(type(call.get(key)) is int for call in calls):
            return sum(call[key] for call in calls)
        return None

    return {
        "status": result["status"],
        "first_pass": accepted and first_status == "ready_to_apply",
        "accepted": accepted,
        "repaired": accepted and first_status == "failed",
        "duplicate_repair": bool(result.get("rejected_repair_receipt")),
        "model_calls": len(calls),
        "prompt_tokens": tokens("prompt_tokens"),
        "output_tokens": tokens("output_tokens"),
    }


def case_inputs(root: Path) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.iterdir())
        if path.is_file()
    }


def run_case(
    case: Case, output: Path, model: str, endpoint: str, max_repairs: int
) -> dict:
    root = output / case.name
    shutil.copytree(FIXTURES / case.fixture, root)
    if case.symbol:
        source = root / case.source
        source.write_bytes(
            b"# Outside the selected edit scope.\n" * 1800 + source.read_bytes()
        )
    baseline = case_inputs(root)
    proposal = root / "scratch/proposal.json"
    argv = [
        sys.executable,
        str(ROOT / "scripts/apex_work.py"),
        "--root",
        str(root),
        "--task",
        case.task,
        "--file",
        case.source,
        "--mode",
        "direct",
        "--model",
        model,
        "--endpoint",
        endpoint,
        "--max-repairs",
        str(max_repairs),
        "--output",
        str(proposal),
        "--check-profile",
        str(root / "checks.json"),
    ]
    for context in case.contexts:
        argv.extend(["--context", context])
    if case.symbol:
        argv.extend(["--edit-symbol", f"{case.source}:{case.symbol}"])
    started = time.monotonic()
    try:
        process = subprocess.run(argv, capture_output=True, text=True, timeout=930)
    except subprocess.TimeoutExpired as error:
        (root / "workflow.stderr.log").write_bytes(error.stderr or b"")
        result = {"status": "blocked", "suggested_response": "Evaluation timeout"}
    else:
        (root / "workflow.stderr.log").write_text(process.stderr, encoding="utf-8")
        try:
            result = json.loads(process.stdout)
            if not isinstance(result, dict) or "status" not in result:
                raise ValueError("Expected workflow result with status")
            if process.returncode and result["status"] == "ready_to_apply":
                raise ValueError("Successful result with failed workflow exit")
        except ValueError:
            result = {
                "status": "blocked",
                "suggested_response": "Workflow returned no valid result",
            }
    (root / "result.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    after = case_inputs(root)
    if any(after.get(name) != digest for name, digest in baseline.items()):
        raise RuntimeError(f"Evaluation changed inputs for {case.name}")
    first_report = Path(f"{proposal}.checks.json")
    first_check = (
        json.loads(first_report.read_text()) if first_report.is_file() else None
    )
    return {
        "case": case.name,
        "task": case.task,
        "inputs_sha256": baseline,
        "elapsed_sec": round(time.monotonic() - started, 3),
        **classify(result, first_check),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", required=True, type=Path, help="New evaluation directory"
    )
    parser.add_argument("--model", default="apex-coder-14b")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434")
    parser.add_argument("--max-repairs", type=int, choices=range(4), default=1)
    parser.add_argument(
        "--case", action="append", choices=[case.name for case in CASES]
    )
    args = parser.parse_args(argv)
    output = args.output.absolute()
    output.mkdir(parents=True, exist_ok=False)
    results = []
    for case in CASES:
        if args.case and case.name not in args.case:
            continue
        result = run_case(case, output, args.model, args.endpoint, args.max_repairs)
        results.append(result)
        print(f"{case.name}: {result['status']}", file=sys.stderr, flush=True)
    report = {
        "version": 1,
        "model": args.model,
        "max_repairs": args.max_repairs,
        "cases": results,
        "totals": {
            field: sum(case[field] for case in results)
            for field in (
                "first_pass",
                "accepted",
                "repaired",
                "duplicate_repair",
                "model_calls",
            )
        },
    }
    (output / "report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(output / "report.json")
    return 0 if report["totals"]["accepted"] == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
