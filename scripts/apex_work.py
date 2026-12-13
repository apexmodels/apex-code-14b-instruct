#!/usr/bin/env python3

import sys
from pathlib import Path
import argparse
import json
import sqlite3

# Compute the absolute path to the root directory
root_dir = Path(__file__).resolve().parents[1]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from scripts.apex_investigation import run_work, checkpoint_verification  # noqa: E402
from scripts.apex_context import compact_json  # noqa: E402
from scripts.apex_check_runner import validate_profile, verify_and_repair, same_input  # noqa: E402
from scripts.apex_implement import artifact_path  # noqa: E402
from scripts.apex_repository_tools import RepositoryTools  # noqa: E402
from scripts.apex_symbol_edit import parse_symbol_targets  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ApexCode CLI entry point")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Root directory")
    parser.add_argument("--task", required=True, help="Task to perform")
    parser.add_argument("--file", action="append", required=True, help="Editable paths")
    parser.add_argument(
        "--edit-symbol",
        action="append",
        default=[],
        metavar="FILE:NAME",
        help="Send only one qualified Python definition per selected file",
    )
    parser.add_argument("--scope", action="append", default=[], help="Scopes")
    parser.add_argument("--context", action="append", default=[], help="Contexts")
    parser.add_argument(
        "--important", action="append", default=[], help="Important items"
    )
    parser.add_argument("--output", type=Path, required=True, help="Output path")
    parser.add_argument("--session", help="Session identifier")
    parser.add_argument("--state", type=Path, help="State path")
    parser.add_argument(
        "--endpoint", default="http://127.0.0.1:11434", help="Endpoint URL"
    )
    parser.add_argument("--model", default="apex-coder-14b", help="Model name")
    parser.add_argument("--max-steps", type=int, default=16, help="Maximum steps")
    parser.add_argument(
        "--mode",
        choices=("auto", "direct", "investigate"),
        default="auto",
        help="Auto uses one-call drafting for small explicit file scopes; directories trigger investigation",
    )

    parser.add_argument(
        "--check-profile", type=Path, help="Supervisor-defined isolated checks"
    )
    parser.add_argument(
        "--max-repairs",
        type=int,
        default=2,
        help="Functional repair passes, zero to three",
    )

    args = parser.parse_args(argv)

    try:
        profile = None
        root = args.root.resolve(strict=True)
        symbols = parse_symbol_targets(args.edit_symbol, args.file)
        if args.check_profile:
            profile_path = artifact_path(root, args.check_profile)
            if any(
                same_input(root, path, str(profile_path.relative_to(root)))
                for path in args.file
            ):
                raise ValueError("The model cannot edit its verification profile")
            with profile_path.open("rb") as stream:
                data = stream.read(65537)
            if len(data) > 65536:
                raise ValueError("Check profile exceeds byte budget")
            profile = validate_profile(json.loads(data))
            if any(
                same_input(root, path, protected)
                for path in args.file
                for protected in profile["files"]
            ):
                raise ValueError("Editable files cannot replace acceptance checks")
        result = run_work(
            root=args.root,
            task=args.task,
            files=args.file,
            scopes=args.scope,
            contexts=args.context,
            important=args.important,
            output=args.output,
            session=args.session,
            state_path=args.state,
            endpoint=args.endpoint,
            model=args.model,
            max_steps=args.max_steps,
            mode=args.mode,
            symbols=symbols,
        )

        if result["status"] == "proposed" and profile is not None:
            scopes = list(
                dict.fromkeys(
                    args.scope
                    + args.context
                    + [p for p in args.file if (root / p).exists()]
                )
            )
            sources = RepositoryTools(root, scopes).paths
            result = verify_and_repair(
                root,
                result,
                profile,
                sources,
                args.file,
                args.context,
                args.endpoint,
                args.model,
                args.max_repairs,
                symbols=symbols,
                requirements=args.important,
            )
            checkpoint_verification(root, result)
        print(compact_json(result))
        return 0 if result["status"] in {"proposed", "ready_to_apply"} else 1

    except (OSError, ValueError, TypeError, sqlite3.Error) as e:
        print(
            compact_json(
                {"intent": "blocked", "ask": args.task, "suggested_response": str(e)}
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
