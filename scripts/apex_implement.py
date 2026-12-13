"""ApexCode proposal CLI: generate, review, apply, then run selected checks.

Drafted by the local ApexCode model and hardened during supervisory review.
No generated code or model-selected command is executed by this module.
"""

import argparse
import difflib
import hashlib
import json
import re
import sqlite3
from pathlib import Path
import sys

from scripts.agent_cards import AgentCard, AgentRegistry
from scripts.apex_context import (
    ContextStore,
    compact_json,
    packet,
    validate_message,
    new_plan_steps,
)
from scripts.apex_implementation_io import (
    MAX_BYTES,
    safe_path,
    snapshot,
    validate_files,
    apply_proposal,
)
from scripts.apex_implementation_client import (
    DEFAULT_ENDPOINT,
    DEFAULT_MODEL,
    warmup,
    generate_files,
    GenerationError,
    converse_packet,
)

from scripts.apex_symbol_edit import parse_symbol_targets, project

MAX_CONTEXT_BYTES = 48000


def artifact_path(root: Path, value: Path) -> Path:
    # Keep the lexical path until safe_path has checked symlink components.
    absolute = value if value.is_absolute() else Path.cwd() / value
    return safe_path(root, str(absolute.relative_to(root)))


def implementation_registry(endpoint=DEFAULT_ENDPOINT, model=DEFAULT_MODEL):
    """Expose real model inference through the same local card/message layer."""
    registry = AgentRegistry()
    registry.register(AgentCard("supervisor", "Implementation Supervisor", ("review",)))
    registry.register(
        AgentCard("apex-code", model, ("implement_code",)),
        lambda message: {
            "intent": "propose",
            "ask": message.payload["ask"],
            "suggested_response": "Review proposed files and run selected checks.",
            "files": generate_files(
                message.payload["ask"],
                message.payload["context"],
                message.payload["allowed"],
                endpoint,
                model,
            ),
        },
    )
    registry.register(
        AgentCard("apex-planner", model, ("plan",)),
        lambda message: converse_packet(message.payload, endpoint, model),
    )
    return registry


def generate_proposal(
    root: Path,
    task: str,
    files: list[str],
    contexts: list[str],
    output: Path,
    endpoint=DEFAULT_ENDPOINT,
    model=DEFAULT_MODEL,
    attempts: int = 3,
    memory: dict | None = None,
    symbols: dict[str, str] | None = None,
    repair: dict | None = None,
) -> dict:
    root = Path(root).resolve(strict=True)
    if type(attempts) is not int or not 1 <= attempts <= 5:
        raise ValueError("Attempts must be between 1 and 5")
    if not task.strip() or not files or len(set(files)) != len(files):
        raise ValueError("Require a task and unique editable file paths")
    symbols = parse_symbol_targets(
        [f"{p}:{s}" for p, s in (symbols or {}).items()], files
    )
    for name in files + contexts:
        safe_path(root, name)
    # Include applicable repository instructions as references, without a scan.
    instructions = []
    for name in files:
        parent = Path(name).parent
        for directory in [Path(".")] + list(reversed(parent.parents)) + [parent]:
            candidate = directory / "AGENTS.md"
            relative = str(candidate)
            if safe_path(root, relative).exists() and relative not in instructions:
                instructions.append(relative)
    references = list(dict.fromkeys(files + contexts + instructions))
    out = artifact_path(root, Path(output))
    if out.exists() or out in [safe_path(root, name) for name in references]:
        raise ValueError("Proposal output must be new and distinct from all inputs")

    originals, hashes, context = {}, {}, []
    size = len(task.encode("utf-8"))
    original_bytes = 0
    for name in references:
        path = safe_path(root, name)
        if not path.exists():
            if name not in files or name in symbols:
                raise ValueError(f"Missing reference file: {name}")
            data = None
        else:
            limit = (
                max(0, MAX_BYTES - original_bytes)
                if name in symbols
                else MAX_CONTEXT_BYTES
            )
            with path.open("rb") as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                if name in symbols:
                    raise ValueError(
                        "Symbol edit originals exceed the proposal size budget"
                    )
                raise ValueError(
                    f"Context exceeds the input limit for {name}; select a smaller input or use --edit-symbol"
                )
            if name in files:
                original_bytes += len(data)
        content = data.decode("utf-8") if data is not None else None
        excerpt = project(content, symbols[name]) if name in symbols else content
        size += len(excerpt.encode("utf-8")) if excerpt is not None else 0
        if size > MAX_CONTEXT_BYTES:
            raise ValueError(
                "Context exceeds 48000 bytes; select fewer files or use --edit-symbol"
            )
        if name in files:
            originals[name] = content or ""
            hashes[name] = (
                hashlib.sha256(data).hexdigest() if data is not None else None
            )
        context.append(
            {
                "path": name,
                "content": excerpt,
                "editable": name in files,
                **({"edit_symbol": symbols[name]} if name in symbols else {}),
                "instructions": name in instructions,
            }
        )
    if size > MAX_CONTEXT_BYTES:
        raise ValueError("Task exceeds context limit")

    if memory:
        context.append({"planning_memory": memory})
    if repair:
        context.append({"repair_context": repair})
    registry = implementation_registry(endpoint, model)
    (card,) = registry.discover("implement_code")
    feedback = ""
    rejected = set()
    for attempt in range(attempts):
        try:
            reply = registry.send(
                "supervisor",
                card.agent_id,
                "implement_code",
                {
                    "intent": "implement",
                    "ask": task + feedback,
                    "context": context,
                    "allowed": files,
                },
            )
        except GenerationError as error:
            failure = error
        else:
            try:
                batch = reply.payload["files"]
                generated = validate_files(
                    root,
                    batch,
                    files,
                    symbols=symbols,
                    originals=originals,
                )
            except (ValueError, SyntaxError) as error:
                failure = error
                fingerprint = hashlib.sha256(
                    json.dumps(batch, sort_keys=True).encode()
                ).hexdigest()
                if fingerprint in rejected:
                    raise ValueError(
                        f"ApexCode repeated a rejected draft after {attempt + 1} attempts: {failure}"
                    ) from failure
                rejected.add(fingerprint)
            else:
                break
        feedback = (
            "\n[Previous proposal failed validation]\n"
            + type(failure).__name__
            + ": "
            + str(failure)[:1200]
            + "\nReturn corrected source for the original ask and the same edit scope."
        )
        if isinstance(failure, SyntaxError):
            if failure.text:
                feedback += (
                    f"\nRejected line {failure.lineno}: {failure.text.strip()[:240]}"
                )
            feedback += "\nCheck indentation, matching delimiters, and that every definition is complete."
        print(f"ApexCode attempt {attempt + 1} rejected: {failure}", file=sys.stderr)
    else:
        raise ValueError(f"No valid proposal after {attempts} attempts: {failure}")
    for name in files:
        if snapshot(safe_path(root, name)) != hashes[name]:
            raise ValueError(f"Source changed during generation: {name}")
    proposal = {
        "version": 1,
        "root": str(root),
        "model": model,
        "task": task,
        "changes": [
            {**file, "base_sha256": hashes[file["path"]]} for file in generated
        ],
    }
    serialized = json.dumps(proposal, indent=2, ensure_ascii=False)
    if len(serialized.encode("utf-8")) + 1 > MAX_BYTES:
        raise ValueError("Proposal artifact exceeds size limit")
    # Revalidate the destination after the potentially long model request.
    out = artifact_path(root, Path(output))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as stream:
        stream.write(serialized + "\n")
    for file in generated:
        before = originals[file["path"]].splitlines(keepends=True)
        after = file["content"].splitlines(keepends=True)
        diff = "".join(
            difflib.unified_diff(
                before,
                after,
                fromfile="a/" + file["path"],
                tofile="b/" + file["path"],
            )
        )
        print(diff, end="" if not diff or diff.endswith("\n") else "\n")
    return proposal


def run_conversation(
    root,
    state_path,
    session,
    message,
    endpoint=DEFAULT_ENDPOINT,
    model=DEFAULT_MODEL,
    attempts=3,
):
    validate_message(message)
    if not 1 <= attempts <= 5:
        raise ValueError("Attempts must be between 1 and 5")
    with ContextStore(state_path, root) as store:
        state = store.load(session)
        outgoing = packet(state, message)
        registry = implementation_registry(endpoint, model)
        (card,) = registry.discover("plan")
        for attempt in range(attempts):
            try:
                reply = registry.send("supervisor", card.agent_id, "plan", outgoing)
            except GenerationError as error:
                failure = error
            else:
                try:
                    validate_message(reply.payload, response=True)
                    new_plan_steps(state["plan"], reply.payload["plan"])
                except ValueError as error:
                    failure = error
                else:
                    # Pinned requirements cannot be downgraded to background by a model.
                    result = dict(reply.payload)
                    pinned = set(state["important"] + message.get("important", []))
                    core = (
                        pinned
                        | {state["goal"], message["ask"]}
                        | set(result["important"])
                    )
                    result["background"] = [
                        v for v in result["background"] if v not in core
                    ]
                    result["important"] = [
                        v for v in result["important"] if v not in pinned
                    ]
                    result["plan"] = new_plan_steps(state["plan"], result["plan"])
                    suggestion = result["suggested_response"]
                    if len(suggestion) > 240:
                        first_sentence = re.search(r"[.!?](?:\s|$)", suggestion)
                        if first_sentence:
                            result["suggested_response"] = suggestion[
                                : first_sentence.start() + 1
                            ]
                    updated = store.update(session, message, result, state["revision"])
                    return {
                        **result,
                        "session": session,
                        "revision": updated["revision"],
                    }
            outgoing = {**outgoing, "validation_error": str(failure)[:1000]}
        raise ValueError(f"Planner failed after {attempts} attempts: {failure}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Apex Implementation CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    warmup_parser = subparsers.add_parser("warmup")
    warmup_parser.add_argument(
        "--endpoint", default=DEFAULT_ENDPOINT, help="Model endpoint URL"
    )
    warmup_parser.add_argument("--model", default=DEFAULT_MODEL, help="Model name")

    generate_parser = subparsers.add_parser("generate")
    generate_parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="Root directory"
    )
    generate_parser.add_argument(
        "--task", help="Task description (or use --session --step)"
    )
    generate_parser.add_argument(
        "--file", action="append", required=True, help="Files to process"
    )
    generate_parser.add_argument(
        "--context", action="append", default=[], help="Contexts for processing"
    )
    generate_parser.add_argument(
        "--edit-symbol", action="append", default=[], metavar="FILE:NAME"
    )
    generate_parser.add_argument(
        "--output", type=Path, required=True, help="Output file path"
    )
    generate_parser.add_argument(
        "--endpoint", default=DEFAULT_ENDPOINT, help="Model endpoint URL"
    )
    generate_parser.add_argument("--model", default=DEFAULT_MODEL, help="Model name")
    generate_parser.add_argument(
        "--attempts", type=int, default=3, help="Maximum validation attempts (1-5)"
    )

    generate_parser.add_argument("--session", help="Persisted planning session to use")
    generate_parser.add_argument("--step", type=int, help="Pending plan step ID")
    generate_parser.add_argument(
        "--state", type=Path, default=Path("scratch/apex-context.sqlite")
    )
    for name in ("converse", "context"):
        command = subparsers.add_parser(name)
        command.add_argument("--root", type=Path, default=Path.cwd())
        command.add_argument(
            "--state", type=Path, default=Path("scratch/apex-context.sqlite")
        )
        command.add_argument("--session", required=True)
        if name == "converse":
            command.add_argument(
                "--message",
                required=True,
                help="JSON with intent, ask and optional important/background/complete",
            )
            command.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
            command.add_argument("--model", default=DEFAULT_MODEL)
            command.add_argument("--attempts", type=int, default=3)

    apply_parser = subparsers.add_parser("apply")
    apply_parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="Root directory"
    )
    apply_parser.add_argument(
        "--proposal", type=Path, required=True, help="Proposal file path"
    )

    args = parser.parse_args(argv)

    try:
        if args.command == "warmup":
            warmup(args.endpoint, args.model)
            print("Warmup completed successfully.")

        elif args.command == "generate":
            memory = None
            task = args.task
            if args.step is not None and not args.session:
                raise ValueError("--step requires --session")
            if args.session:
                root = args.root.resolve(strict=True)
                state_path = artifact_path(root, args.state)
                inputs = [safe_path(root, p) for p in args.file + args.context]
                if state_path in inputs or state_path == artifact_path(
                    root, args.output
                ):
                    raise ValueError(
                        "State database must be distinct from inputs and proposal"
                    )
                with ContextStore(state_path, root) as store:
                    state = store.load(args.session)
                if not state["goal"]:
                    raise ValueError("Unknown planning session; start it with converse")
                if args.step is not None:
                    step = next(
                        (p for p in state["plan"] if p["id"] == args.step), None
                    )
                    if step is None or step["status"] != "pending":
                        raise ValueError("Choose an existing pending plan step")
                    task = task or step["ask"]
                task = task or state["goal"]
                memory = packet(state, {"intent": "implement", "ask": task})
            if not task:
                raise ValueError("Provide --task or a planning --session")
            generate_proposal(
                root=args.root.resolve(),
                task=task,
                files=args.file,
                contexts=args.context,
                output=args.output,
                endpoint=args.endpoint,
                model=args.model,
                attempts=args.attempts,
                memory=memory,
                symbols=parse_symbol_targets(args.edit_symbol, args.file),
            )
            print(f"Proposal generated and saved to {args.output}.")

        elif args.command == "converse":
            result = run_conversation(
                args.root,
                args.state,
                args.session,
                json.loads(args.message),
                args.endpoint,
                args.model,
                args.attempts,
            )
            print(compact_json(result))
        elif args.command == "context":
            with ContextStore(args.state, args.root) as store:
                state = store.load(args.session)
            if not state["goal"]:
                raise ValueError("Unknown planning session")
            print(compact_json(state))
        elif args.command == "apply":
            root = args.root.resolve(strict=True)
            proposal_path = artifact_path(root, args.proposal)
            with proposal_path.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Proposal exceeds size limit")
            proposal = json.loads(data)

            changes = apply_proposal(args.root.resolve(), proposal)
            print("Applied: " + ", ".join(changes))

    except (OSError, ValueError, SyntaxError, TypeError, sqlite3.Error) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
