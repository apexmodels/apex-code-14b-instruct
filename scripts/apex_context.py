"""Checkpointed planning memory, based on an ApexCode draft reviewed locally.

Pinned user requirements and the original goal remain verbatim. Model summaries
and notes are fallible context; background and full turns stay in the archive.
"""

import json
from pathlib import Path
import re
import sqlite3

from scripts.apex_implementation_io import safe_path


def compact_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _texts(value, limit=256, width=2000):
    if (
        not isinstance(value, list)
        or len(value) > limit
        or any(not isinstance(v, str) or not v.strip() or len(v) > width for v in value)
    ):
        raise ValueError("Expected a bounded list of nonempty strings")
    return value


def validate_message(message: dict, response=False) -> dict:
    required = {"intent", "ask"}
    allowed = required | {"suggested_response", "important", "background"}
    if response:
        required |= {"suggested_response", "summary", "important", "background", "plan"}
        allowed = required
    else:
        allowed |= {"complete"}
    if (
        not isinstance(message, dict)
        or not required <= set(message)
        or not set(message) <= allowed
    ):
        raise ValueError("Invalid conversation fields; require intent and ask")
    for key in ("intent", "ask", "suggested_response", "summary"):
        if key in message:
            value = message[key]
            limit = {
                "intent": 40,
                "ask": 4000,
                "suggested_response": 1600,
                "summary": 1600,
            }[key]
            if (
                not isinstance(value, str)
                or len(value) > limit
                or (key in {"intent", "ask"} and not value.strip())
            ):
                raise ValueError(f"Invalid or oversized {key}")
    for key in ("important", "background"):
        _texts(message.get(key, []))
    if response:
        _texts(message["plan"], limit=12, width=400)
    complete = message.get("complete", [])
    if not isinstance(complete, list) or any(
        type(v) is not int or v < 1 for v in complete
    ):
        raise ValueError("Complete must contain positive step IDs")
    return message


def _empty():
    return {
        "goal": "",
        "important": [],
        "notes": [],
        "summary": "",
        "plan": [],
        "recent": [],
        "revision": 0,
        "background_count": 0,
    }


def packet(state: dict, message: dict) -> dict:
    """Select only core context; never serialize archive/background into prompts."""
    validate_message(message)
    result = {
        "intent": message["intent"],
        "ask": message["ask"],
        "goal": state["goal"] or message["ask"],
    }
    important = list(dict.fromkeys(state["important"] + message.get("important", [])))
    if important:
        result["important"] = important
    for key in ("summary", "plan", "recent"):
        if state[key]:
            result[key] = state[key]
    notes = [value for value in state["notes"] if value not in important]
    if notes:
        result["notes"] = notes
    for key in ("suggested_response", "complete"):
        if message.get(key):
            result[key] = message[key]
    return result


def new_plan_steps(existing: list[dict], proposed: list[str]) -> list[str]:
    """Ignore exact state echoes; never accept a model-authored completion flag."""
    asks = {step["ask"] for step in existing}
    result = []
    for ask in proposed:
        if ask.lstrip().startswith(("{", "[", "```")):
            try:
                echoed = json.loads(ask)
            except ValueError:
                echoed = None
            if isinstance(echoed, dict) and any(
                echoed.get("id") == step["id"] and echoed.get("ask") == step["ask"]
                for step in existing
            ):
                continue  # Status is ignored even when the model says complete.
            raise ValueError("Plan steps must be actions, not serialized state or code")
        if ask not in asks and ask not in result:
            result.append(ask)
    return result


class ContextStore:
    def __init__(self, path: Path, root: Path):
        self.root = str(Path(root).resolve(strict=True))
        path = Path(path)
        absolute = path if path.is_absolute() else Path.cwd() / path
        self.path = safe_path(Path(self.root), str(absolute.relative_to(self.root)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=5)
        try:
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    root TEXT NOT NULL,id TEXT NOT NULL,state TEXT NOT NULL,
                    PRIMARY KEY(root,id));
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    root TEXT NOT NULL,id TEXT NOT NULL,message TEXT NOT NULL);
            """)
        except Exception:
            self.conn.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.conn.close()

    @staticmethod
    def _validate_id(session):
        if not isinstance(session, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{1,80}", session
        ):
            raise ValueError(
                "Session ID must be 1-80 letters, digits, dots, underscores, or hyphens"
            )

    def load(self, session: str) -> dict:
        self._validate_id(session)
        row = self.conn.execute(
            "SELECT state FROM sessions WHERE root=? AND id=?", (self.root, session)
        ).fetchone()
        state = json.loads(row[0]) if row else _empty()
        # Recover older checkpoints that stored a model's serialized state echo
        # as a new step. Preserve real step IDs and supervisor-set statuses.
        actual = []
        for step in state["plan"]:
            if new_plan_steps(actual, [step["ask"]]):
                actual.append(step)
        state["plan"] = actual
        return state

    def update(
        self, session: str, message: dict, response: dict, expected_revision: int
    ) -> dict:
        validate_message(message)
        validate_message(response, response=True)
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            state = self.load(session)
            if state["revision"] != expected_revision:
                raise ValueError(
                    "Session changed during inference; retry using the latest context"
                )
            if not state["goal"]:
                state["goal"] = message["ask"]
            state["important"] = list(
                dict.fromkeys(state["important"] + message.get("important", []))
            )
            _texts(state["important"])
            # Rolling, model-inferred notes are explicitly lower trust than pinned facts.
            state["notes"] = list(
                dict.fromkeys(state["notes"] + response["important"])
            )[-16:]
            state["summary"] = response["summary"]
            for ask in new_plan_steps(state["plan"], response["plan"]):
                if not any(p["ask"] == ask for p in state["plan"]):
                    state["plan"].append(
                        {
                            "id": max((p["id"] for p in state["plan"]), default=0) + 1,
                            "ask": ask,
                            "status": "pending",
                        }
                    )
            if len(state["plan"]) > 12:
                raise ValueError(
                    "Plan exceeds 12 steps; finish this session or start a scoped session"
                )
            ids = {p["id"] for p in state["plan"]}
            if not set(message.get("complete", [])) <= ids:
                raise ValueError("Unknown completed step ID")
            for step in state["plan"]:
                if step["id"] in message.get("complete", []):
                    step["status"] = "done"

            def brief(value):
                return {
                    k: value[k]
                    for k in ("intent", "ask", "suggested_response")
                    if value.get(k)
                }

            state["recent"] = (
                state["recent"]
                + [{"request": brief(message), "response": brief(response)}]
            )[-2:]
            state["background_count"] += len(message.get("background", [])) + len(
                response["background"]
            )
            state["revision"] += 1
            serialized = compact_json(state)
            if len(serialized.encode("utf-8")) > 32000:
                raise ValueError(
                    "Pinned context exceeds checkpoint budget; use a smaller scoped session"
                )
            self.conn.execute(
                "INSERT INTO sessions(root,id,state) VALUES(?,?,?) "
                "ON CONFLICT(root,id) DO UPDATE SET state=excluded.state",
                (self.root, session, serialized),
            )
            self.conn.execute(
                "INSERT INTO events(root,id,message) VALUES(?,?,?)",
                (
                    self.root,
                    session,
                    compact_json({"message": message, "response": response}),
                ),
            )
        return state
