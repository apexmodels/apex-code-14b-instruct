"""Strict local tool contracts, based on an ApexCode draft and reviewed locally."""

import json

TOOLS = ("read_file", "search_code", "inspect_symbols", "finish", "blocked")
_TEXT = {"type": "string"}
_ARGUMENTS = {
    "path": _TEXT,
    "query": _TEXT,
    "summary": _TEXT,
    "reason": _TEXT,
    "paths": {"type": "array", "items": _TEXT, "maxItems": 32},
    "start": {"type": "integer", "minimum": 1},
    "count": {"type": "integer", "minimum": 1, "maximum": 200},
    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
}
ACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "version": {"type": "integer", "const": 1},
        "intent": {"type": "string", "enum": ["investigate", "finish", "blocked"]},
        "ask": _TEXT,
        "suggested_response": _TEXT,
        "action": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "tool": {"type": "string", "enum": list(TOOLS)},
                "arguments": {
                    "type": "object",
                    "properties": _ARGUMENTS,
                    "additionalProperties": False,
                },
            },
            "required": ["tool", "arguments"],
        },
    },
    "required": ["version", "intent", "ask", "suggested_response", "action"],
}


def _text(value, width=4000, empty=False):
    if (
        not isinstance(value, str)
        or "\0" in value
        or len(value) > width
        or (not empty and not value.strip())
    ):
        raise ValueError("Expected a bounded nonempty text value")
    return value


def _paths(value, nonempty=False):
    if not isinstance(value, list) or len(value) > 32 or (nonempty and not value):
        raise ValueError("Expected a bounded paths list")
    for item in value:
        _text(item, 1000)
    if len(set(value)) != len(value):
        raise ValueError("Duplicate paths")
    return value[:]


def _integer(value, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError("Integer tool argument outside its bounds")
    return value


def validate_action(value: object) -> dict:
    try:
        serialized = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("Action is not JSON data") from error
    if len(serialized.encode("utf-8")) > 16384:
        raise ValueError("Tool action exceeds 16 KiB")
    if not isinstance(value, dict) or set(value) != set(ACTION_SCHEMA["required"]):
        raise ValueError("Unexpected tool request fields")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("Unsupported tool request version")
    _text(value["ask"])
    _text(value["suggested_response"], 500, empty=True)
    action = value["action"]
    if not isinstance(action, dict) or set(action) != {"tool", "arguments"}:
        raise ValueError("Expected an action with tool and arguments")
    tool, args = action["tool"], action["arguments"]
    if not isinstance(tool, str) or tool not in TOOLS or not isinstance(args, dict):
        raise ValueError("Unknown tool or invalid arguments")
    intent = tool if tool in {"finish", "blocked"} else "investigate"
    if value["intent"] != intent:
        raise ValueError("Intent does not match the requested tool")
    fields = {
        "read_file": ({"path"}, {"path", "start", "count"}),
        "search_code": ({"query"}, {"query", "paths", "limit"}),
        "inspect_symbols": ({"paths"}, {"paths"}),
        "finish": ({"summary"}, {"summary", "paths"}),
        "blocked": ({"reason"}, {"reason"}),
    }
    required, allowed = fields[tool]
    if not required <= set(args) or not set(args) <= allowed:
        raise ValueError(f"Unexpected {tool} arguments")
    normalized = dict(args)
    if tool == "read_file":
        _text(args["path"], 1000)
        normalized.update(
            start=_integer(args.get("start", 1), 10000000),
            count=_integer(args.get("count", 100), 200),
        )
    elif tool == "search_code":
        _text(args["query"], 200)
        normalized.update(
            paths=_paths(args.get("paths", [])),
            limit=_integer(args.get("limit", 20), 50),
        )
    elif tool == "inspect_symbols":
        normalized["paths"] = _paths(args["paths"], nonempty=True)
    elif tool == "finish":
        _text(args["summary"], 2000)
        normalized["paths"] = _paths(args.get("paths", []))
    else:
        _text(args["reason"], 2000)
    return {**value, "action": {"tool": tool, "arguments": normalized}}
