"""Audit receipts contain observed metadata without source or prompt contents."""

import json

import pytest

from scripts.apex_model_audit import (
    capture_model_calls,
    record_model_call,
    model_deadline,
    request_timeout,
)


def test_nested_captures_restore_outer_and_omit_source():
    payload = {"model": "apex-coder-14b", "prompt": "PRIVATE_SOURCE"}
    with capture_model_calls() as outer:
        record_model_call("/api/chat", payload, {"prompt_eval_count": 4})
        with capture_model_calls() as inner:
            record_model_call("/api/chat", payload, {"eval_count": 3})
        record_model_call("/api/chat", payload, {})
    assert len(outer) == 2
    assert len(inner) == 1
    assert "PRIVATE_SOURCE" not in json.dumps(outer)
    assert outer[0]["prompt_tokens"] == 4
    assert outer[0]["output_tokens"] is None


def test_invalid_counters_are_not_invented():
    with capture_model_calls() as calls:
        record_model_call(
            "/api/chat",
            {"model": "apex-coder-14b"},
            {"prompt_eval_count": True, "eval_count": -3, "total_duration": "12"},
        )
    assert all(
        calls[0][key] is None
        for key in ("prompt_tokens", "output_tokens", "elapsed_ns")
    )


def test_deadline_is_enforced_and_restored():
    with model_deadline(-1):
        with pytest.raises(ValueError, match="budget"):
            request_timeout(300)
    assert request_timeout(300) == 300


@pytest.mark.parametrize("returned_model", [None, "another-model"])
def test_model_identity_is_required_and_cannot_silently_change(returned_model):
    import io
    from unittest.mock import patch
    from scripts import apex_implementation_client as client

    response = {"done": True, "done_reason": "stop", "model": returned_model}
    with patch.object(
        client.urllib.request,
        "urlopen",
        return_value=io.BytesIO(json.dumps(response).encode()),
    ):
        with pytest.raises(ValueError, match="identity"):
            client.post_json(
                client.DEFAULT_ENDPOINT, "/api/chat", {"model": "apex-coder-14b"}
            )
