"""Persistent read-only investigation and audited proposals.

Built from ApexCode loop/CLI drafts with supervisory corrections and tests.
This controller never executes generated code, applies changes, or attests tests.
"""

from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

from scripts.agent_cards import AgentCard, AgentRegistry
from scripts.apex_context import ContextStore, compact_json, packet, validate_message
from scripts.apex_implement import artifact_path, generate_proposal
from scripts.apex_implementation_client import (
    investigate_action,
    GenerationError,
    converse_packet,
)
from scripts.apex_implementation_io import safe_path, snapshot
from scripts.apex_model_audit import capture_model_calls, model_deadline
from scripts.apex_repository_tools import RepositoryTools
from scripts.apex_tool_protocol import validate_action


def _digest(value):
    return hashlib.sha256(compact_json(value).encode()).hexdigest()


class _Run:
    def __init__(self, store, session, policy):
        self.store, self.session, self.policy = store, session, policy
        self.conn = store.conn
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS apex_runs (
                root TEXT,id TEXT,policy TEXT,state TEXT,revision INTEGER,
                PRIMARY KEY(root,id));
            CREATE TABLE IF NOT EXISTS apex_observations (
                root TEXT,id TEXT,call_id TEXT,request TEXT,result TEXT,
                PRIMARY KEY(root,id,call_id));
        """)
        row = self.conn.execute(
            "SELECT policy,state,revision FROM apex_runs WHERE root=? AND id=?",
            (store.root, session),
        ).fetchone()
        if row and row[0] != policy:
            raise ValueError("Investigation scope/task changed; choose a new session")
        self.revision = row[2] if row else None
        self.state = (
            json.loads(row[1])
            if row
            else {
                "run_id": uuid4().hex,
                "status": "investigating",
                "steps": 0,
                "spent_sec": 0,
                "seen": [],
                "observations": [],
                "sources": {},
                "pending": None,
                "model_calls": [],
                "covered_paths": [],
                "summary": "",
                "selected": [],
                "investigated": False,
            }
        )

    def save(self, observation=None):
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            if observation:
                call_id, request, result = observation
                result = {**result, "observed_at": time.time()}
                self.conn.execute(
                    "INSERT OR IGNORE INTO apex_observations VALUES(?,?,?,?,?)",
                    (
                        self.store.root,
                        self.session,
                        call_id,
                        compact_json(request),
                        compact_json(result),
                    ),
                )
            if self.revision is None:
                self.conn.execute(
                    "INSERT INTO apex_runs VALUES(?,?,?,?,?)",
                    (
                        self.store.root,
                        self.session,
                        self.policy,
                        compact_json(self.state),
                        0,
                    ),
                )
                next_revision = 0
            else:
                changed = self.conn.execute(
                    "UPDATE apex_runs SET state=?,revision=revision+1 "
                    "WHERE root=? AND id=? AND revision=?",
                    (
                        compact_json(self.state),
                        self.store.root,
                        self.session,
                        self.revision,
                    ),
                )
                if changed.rowcount != 1:
                    raise ValueError(
                        "Concurrent investigation update; resume latest checkpoint"
                    )
                next_revision = self.revision + 1
        self.revision = next_revision

    def previews(self):
        result = []
        for call_id in self.state["observations"][-3:]:
            row = self.conn.execute(
                "SELECT request,result FROM apex_observations WHERE root=? AND id=? AND call_id=?",
                (self.store.root, self.session, call_id),
            ).fetchone()
            request, observation = map(json.loads, row)
            preview = {
                "evidence_ref": call_id,
                "tool": request["action"]["tool"],
                "status": observation["status"],
                "truncated": observation.get("truncated", False),
            }
            data = compact_json(observation.get("data", observation.get("error", "")))
            # Byte-bound previews even when non-ASCII source expands in JSON.
            while len(compact_json({**preview, "data_preview": data}).encode()) > 4096:
                data = data[: max(0, len(data) - 128)]
                preview["truncated"] = True
            result.append({**preview, "data_preview": data})
        return result


def _fresh(root, run, context_store, session, revision):
    if context_store.load(session)["revision"] != revision:
        raise ValueError("Planning context changed; start a new investigation session")
    for name, digest in list(run["baseline"].items()) + list(run["sources"].items()):
        if snapshot(safe_path(root, name)) != digest:
            raise ValueError(
                f"Stale evidence/source: {name}; reinvestigate in a new session"
            )


def _investigate(
    root, tools, store, session, memory, record, endpoint, model, max_steps
):
    run = record.state
    while not run["investigated"]:
        _fresh(root, run, store, session, run["context_revision"])
        if run["spent_sec"] >= 900:
            raise ValueError("Investigation time budget exhausted")
        pending = run["pending"]
        started = time.monotonic()
        if pending is None:
            if run["steps"] >= max_steps:
                raise ValueError(
                    "Investigation step budget exhausted; resume with a larger budget"
                )
            outgoing = {
                **memory,
                "available_paths": list(tools.paths[:64]),
                "total_paths": len(tools.paths),
                "editable_paths": run["editable"],
                "observations": record.previews(),
                "completed_source_reads": run.get("covered_paths", []),
                "unread_paths": [
                    p for p in tools.paths if p not in run.get("covered_paths", [])
                ][:64],
                "allowed_tools": (
                    ["finish", "blocked"]
                    if set(tools.paths) <= set(run.get("covered_paths", []))
                    else [
                        "read_file",
                        "search_code",
                        "inspect_symbols",
                        "finish",
                        "blocked",
                    ]
                ),
            }
            registry = AgentRegistry()
            registry.register(AgentCard("supervisor", "Codex Supervisor", ("review",)))
            registry.register(
                AgentCard("apex-investigator", model, ("investigate",)),
                lambda message: investigate_action(
                    message.payload,
                    endpoint,
                    model,
                    timeout=min(120, max(1, 900 - run["spent_sec"])),
                ),
            )
            failure = None
            run["steps"] += 1
            try:
                reply = registry.send(
                    "supervisor", "apex-investigator", "investigate", outgoing
                )
            except GenerationError as error:
                failure = error
            else:
                # Transport, identity and input-budget errors fail fast; only
                # invalid model-authored actions receive structural feedback.
                try:
                    request = validate_action(reply.payload)
                    if request["action"]["tool"] not in outgoing["allowed_tools"]:
                        raise ValueError(
                            "Tool is not available in the current investigation state"
                        )
                except ValueError as error:
                    failure = error
            if failure is not None:
                request = {"action": {"tool": "invalid"}}
                result = {"status": "error", "error": str(failure)[:1000]}
                call_id = uuid4().hex
                run["observations"].append(call_id)
                run["spent_sec"] += time.monotonic() - started
                record.save((call_id, request, result))
                continue
            tool, args = request["action"]["tool"], request["action"]["arguments"]
            if tool == "blocked":
                raise ValueError(args["reason"])
            if tool == "finish":
                if tools.paths and not run["sources"]:
                    raise ValueError(
                        "Investigation finished without observing existing source"
                    )
                if not set(args["paths"]) <= set(tools.paths):
                    raise ValueError(
                        "Finish selected files outside the permitted manifest"
                    )
                run.update(
                    summary=args["summary"], selected=args["paths"], investigated=True
                )
                run["spent_sec"] += time.monotonic() - started
                record.save()
                break
            fingerprint = _digest(request["action"])
            if fingerprint in run["seen"]:
                raise ValueError("Repeated identical tool action without new evidence")
            run["seen"].append(fingerprint)
            pending = {"call_id": uuid4().hex, "request": request}
            run["pending"] = pending
            record.save()  # Read-only pending actions can safely replay after interruption.
        request = pending["request"]
        try:
            result = {"status": "ok", **tools.dispatch(request)}
            if request["action"]["tool"] == "read_file" and not result["truncated"]:
                args = request["action"]["arguments"]
                if (
                    args["start"] == 1
                    and args["count"] >= result["data"]["total_lines"]
                ):
                    covered = run.setdefault("covered_paths", [])
                    if args["path"] not in covered:
                        covered.append(args["path"])
            for source in result["sources"]:
                old = run["sources"].get(source["path"])
                if old is not None and old != source["sha256"]:
                    raise ValueError("Stale evidence changed during investigation")
                run["sources"][source["path"]] = source["sha256"]
        except (OSError, ValueError, SyntaxError) as error:
            result = {
                "status": "error",
                "error": str(error)[:1000],
                "sources": [],
                "truncated": False,
            }
        run["observations"].append(pending["call_id"])
        run["pending"] = None
        run["spent_sec"] += time.monotonic() - started
        record.save((pending["call_id"], request, result))


def run_work(
    root,
    task,
    files,
    scopes,
    contexts,
    important,
    output,
    session,
    state_path,
    endpoint,
    model,
    max_steps=16,
    mode="investigate",
    symbols=None,
):
    """Return an audited proposal or a blocker; never silently substitute a model."""
    if type(max_steps) is not int or not 1 <= max_steps <= 32:
        raise ValueError("max_steps must be between 1 and 32")
    root = Path(root).resolve(strict=True)
    if mode not in {"auto", "direct", "investigate"}:
        raise ValueError("Unknown work mode")
    if not isinstance(task, str) or not task.strip() or len(task) > 4000:
        raise ValueError("Provide a nonempty task of at most 4000 characters")
    if not files or len(set(files)) != len(files):
        raise ValueError("Provide unique editable files")
    for name in files + contexts:
        safe_path(root, name)
    selected_scopes = list(
        dict.fromkeys(
            scopes + contexts + [p for p in files if safe_path(root, p).exists()]
        )
    )
    tools = RepositoryTools(root, selected_scopes)
    if mode == "auto":
        mode = (
            "direct"
            if len(files) <= 2 and not any(tools._scope(p).is_dir() for p in scopes)
            else "investigate"
        )
    for name in files:
        tools._scope(
            name
        )  # Apply the same protected-path policy to new editable files.
    out = artifact_path(root, Path(output))
    receipt_path = artifact_path(root, Path(str(out) + ".receipt.json"))
    database = (
        artifact_path(root, Path(state_path))
        if state_path
        else safe_path(root, "scratch/apex-work.sqlite")
    )
    protected_artifacts = {out, receipt_path, database}
    if len(protected_artifacts) != 3 or any(
        safe_path(root, p) in protected_artifacts for p in files + contexts
    ):
        raise ValueError(
            "State/proposal/receipt must be distinct from each other and all inputs"
        )
    if database in {safe_path(root, p) for p in tools.paths}:
        raise ValueError("State database cannot be part of the investigation manifest")
    if out.exists() or receipt_path.exists():
        raise ValueError(
            "Use a new proposal/receipt output path; existing artifacts are never overwritten"
        )
    policy = _digest(
        {
            "root": str(root),
            "task": task,
            "files": files,
            "paths": tools.paths,
            "contexts": contexts,
            "important": important,
            "endpoint": endpoint,
            "model": model,
            "mode": mode,
            **({"symbols": symbols} if symbols else {}),
        }
    )
    baseline = {p: snapshot(safe_path(root, p)) for p in files}
    session = (
        session or "work-" + _digest({"policy": policy, "baseline": baseline})[:12]
    )
    result = {
        "status": "blocked",
        "intent": "blocked",
        "ask": task,
        "session": session,
        "state": str(database),
        "mode": mode,
    }
    with ContextStore(database, root) as store:
        state = store.load(session)
        if not state["goal"]:
            state = store.update(
                session,
                {"intent": "implement", "ask": task, "important": important},
                {
                    "intent": "ack",
                    "ask": task,
                    "suggested_response": "",
                    "summary": "",
                    "important": [],
                    "background": [],
                    "plan": (
                        ["Draft the scoped change", "Run supervisor-selected checks"]
                        if mode == "direct"
                        else []
                    ),
                },
                0,
            )
        memory = packet(
            state, {"intent": "implement", "ask": task, "important": important}
        )
        record = _Run(store, session, policy)
        run = record.state
        if "baseline" not in run:
            run.update(
                baseline=baseline,
                editable=files,
                context_revision=state["revision"],
            )
        invocation_start = time.monotonic()
        prior_spent = run["spent_sec"]
        with capture_model_calls() as calls, model_deadline(max(0, 900 - prior_spent)):
            prior_calls = list(run["model_calls"])
            try:
                if mode == "investigate" and not state["plan"] and not run["steps"]:
                    planned = converse_packet(memory, endpoint, model)
                    validate_message(planned, response=True)
                    state = store.update(
                        session,
                        {"intent": "plan", "ask": task, "important": important},
                        planned,
                        state["revision"],
                    )
                    run["context_revision"] = state["revision"]
                    memory = packet(
                        state,
                        {"intent": "implement", "ask": task, "important": important},
                    )
                    record.save()
                if mode == "direct" and not run["investigated"]:
                    for name in list(dict.fromkeys(files + contexts)):
                        if (
                            name in (symbols or {})
                            or not safe_path(root, name).exists()
                        ):
                            continue
                        request = validate_action(
                            {
                                "version": 1,
                                "intent": "investigate",
                                "ask": task,
                                "suggested_response": "Read explicit source context",
                                "action": {
                                    "tool": "read_file",
                                    "arguments": {"path": name},
                                },
                            }
                        )
                        observation = {"status": "ok", **tools.dispatch(request)}
                        for source in observation["sources"]:
                            run["sources"][source["path"]] = source["sha256"]
                        call_id = uuid4().hex
                        run["observations"].append(call_id)
                        record.save((call_id, request, observation))
                    run.update(
                        investigated=True,
                        selected=contexts,
                        summary="Direct generation from explicitly selected files; no model-driven investigation was performed.",
                    )
                    record.save()
                elif not run["investigated"]:
                    _investigate(
                        root,
                        tools,
                        store,
                        session,
                        memory,
                        record,
                        endpoint,
                        model,
                        max_steps,
                    )
                _fresh(root, run, store, session, run["context_revision"])
                references = list(
                    dict.fromkeys(
                        contexts + (run["selected"] or list(run["sources"])[:8])
                    )
                )
                references = [p for p in references if p not in files]
                generation_calls_before = len(calls)
                diff = io.StringIO()
                with redirect_stdout(diff):
                    generate_proposal(
                        root,
                        task,
                        files,
                        references,
                        out,
                        endpoint,
                        model,
                        memory={
                            **memory,
                            "investigation_summary": run["summary"],
                            "evidence_refs": run["observations"],
                        },
                        symbols=symbols,
                    )
                _fresh(root, run, store, session, run["context_revision"])
                if not any(
                    call["route"] == "/api/chat"
                    for call in calls[generation_calls_before:]
                ):
                    raise ValueError(
                        "No model generation call recorded; refusing an unaudited success claim"
                    )
                run["status"] = "proposed"
                run["candidate"] = {"path": str(out), "sha256": snapshot(out)}
                result.update(
                    status="proposed",
                    intent="propose",
                    run_id=run["run_id"],
                    suggested_response="Review the proposal and run supervisor-selected checks.",
                    proposal=str(out),
                    receipt=str(receipt_path),
                    proposal_sha256=snapshot(out),
                    elapsed_sec=prior_spent + time.monotonic() - invocation_start,
                    model=model,
                    endpoint=endpoint,
                    evidence_refs=run["observations"],
                    model_calls=prior_calls + calls,
                )
                if symbols:
                    result["edit_symbols"] = dict(symbols)
                with receipt_path.open("x", encoding="utf-8") as stream:
                    stream.write(compact_json(result) + "\n")
                if diff.getvalue():
                    print(diff.getvalue(), file=sys.stderr, end="")
            except (OSError, ValueError, SyntaxError) as error:
                run["status"] = "blocked"
                result.update(
                    suggested_response=str(error),
                    run_id=run["run_id"],
                    model_calls=prior_calls + calls,
                )
            finally:
                run["spent_sec"] = prior_spent + time.monotonic() - invocation_start
                run["model_calls"] = prior_calls + calls
                record.save()
    return result


def checkpoint_verification(root, result):
    """Persist host-observed check status separately from model summaries."""
    if not result.get("state"):
        return
    root = Path(root).resolve(strict=True)
    with ContextStore(Path(result["state"]), root) as store:
        row = store.conn.execute(
            "SELECT policy FROM apex_runs WHERE root=? AND id=?",
            (str(root), result["session"]),
        ).fetchone()
        if row is None:
            raise ValueError("Missing investigation checkpoint")
        record = _Run(store, result["session"], row[0])
        if record.state["run_id"] != result["run_id"]:
            raise ValueError("Investigation changed during verification")
        _fresh(
            root,
            record.state,
            store,
            result["session"],
            record.state["context_revision"],
        )
        proposal = safe_path(root, str(Path(result["proposal"]).relative_to(root)))
        if snapshot(proposal) != result["proposal_sha256"]:
            raise ValueError("Candidate changed during verification")
        if result["status"] == "ready_to_apply":
            report_path = safe_path(
                root, str(Path(result["verification"]).relative_to(root))
            )
            with report_path.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError("Verification report exceeds byte budget")
            report = json.loads(raw)
            if not isinstance(report, dict):
                raise ValueError("Verification report must be an object")
            checks = report.get("checks")
            if (
                report.get("status") != "ready_to_apply"
                or report.get("proposal_sha256") != result["proposal_sha256"]
                or not isinstance(checks, list)
                or not checks
                or any(
                    not isinstance(c, dict)
                    or c.get("status") != "passed"
                    or c.get("exit_code") != 0
                    or c.get("reason")
                    for c in checks
                )
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", report.get("image_id", ""))
                or not re.fullmatch(r"[0-9a-f]{64}", report.get("snapshot_sha256", ""))
            ):
                raise ValueError(
                    "Missing successful checks bound to the exact proposal"
                )
        record.state.update(
            status=result["status"],
            candidate={"path": str(proposal), "sha256": result["proposal_sha256"]},
            verification=result.get("verification"),
            model_calls=result["model_calls"],
        )
        record.save()
