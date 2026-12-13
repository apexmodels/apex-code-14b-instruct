"""Model invocation metadata; ApexCode draft corrected during supervisory review."""

import contextvars
from contextlib import contextmanager
import hashlib
import json
import time

_deadline = contextvars.ContextVar("apex_model_deadline", default=None)

_calls = contextvars.ContextVar("apex_model_calls", default=None)


@contextmanager
def capture_model_calls():
    calls = []
    token = _calls.set(calls)
    try:
        yield calls
    finally:
        _calls.reset(token)


def record_model_call(route: str, payload: dict, response: dict) -> None:
    calls = _calls.get()
    if calls is None:
        return

    def counter(key):
        value = response.get(key)
        return value if type(value) is int and value >= 0 else None

    calls.append(
        {
            "route": route,
            "model": response.get("model"),
            "requested_model": payload.get("model"),
            "request_sha256": hashlib.sha256(
                json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest(),
            "prompt_tokens": counter("prompt_eval_count"),
            "output_tokens": counter("eval_count"),
            "elapsed_ns": counter("total_duration"),
            "done_reason": response.get("done_reason"),
            "timestamp": time.time(),
        }
    )


@contextmanager
def model_deadline(seconds):
    token = _deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


def request_timeout(default):
    deadline = _deadline.get()
    if deadline is None:
        return default
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("Model wall-time budget exhausted")
    return min(default, remaining)
