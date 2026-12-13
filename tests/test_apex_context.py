"""Context checkpoints preserve pinned intent while omitting archived background."""

import json

import pytest

from scripts.apex_context import ContextStore, compact_json, packet, validate_message
from scripts import apex_implement as harness


def response(**overrides):
    return {
        "intent": "plan",
        "ask": "Implement core behavior",
        "suggested_response": "Review the plan",
        "summary": "Core behavior remains pending",
        "important": ["Model-inferred note"],
        "background": ["Model tangent"],
        "plan": ["Implement behavior", "Verify edge cases"],
        **overrides,
    }


def test_checkpoint_survives_reopen_and_keeps_original_goal(tmp_path):
    db = tmp_path / "state.sqlite"
    first = {
        "intent": "plan",
        "ask": "Build persistent context",
        "important": ["Use JSON"],
        "background": ["tangent " * 100],
    }
    with ContextStore(db, tmp_path) as store:
        state = store.update("one", first, response(), 0)
        assert state["revision"] == 1
    with ContextStore(db, tmp_path) as store:
        previous = store.load("one")
        updated = store.update(
            "one",
            {"intent": "continue", "ask": "Verify the next step", "complete": [1]},
            response(plan=[]),
            previous["revision"],
        )
        assert updated["goal"] == first["ask"]
        assert updated["important"] == ["Use JSON"]
        assert updated["plan"][0]["status"] == "done"
        assert updated["plan"][1]["status"] == "pending"
        assert updated["revision"] == 2
        assert store.load("different")["goal"] == ""


def test_background_is_archived_but_never_replayed(tmp_path):
    message = {
        "intent": "plan",
        "ask": "Core ask",
        "important": ["Pinned fact"],
        "background": ["UNIMPORTANT_TANGENT" * 1000],
    }
    # Keep per-item validation bounded while exercising substantial archived data.
    message["background"] = ["UNIMPORTANT_TANGENT" * 50 for _ in range(40)]
    with ContextStore(tmp_path / "state.sqlite", tmp_path) as store:
        state = store.update("one", message, response(background=["MODEL_TANGENT"]), 0)
        outgoing = packet(state, {"intent": "continue", "ask": "Next"})
        serialized = compact_json(outgoing)
        assert "UNIMPORTANT_TANGENT" not in serialized
        assert "MODEL_TANGENT" not in serialized
        assert "Pinned fact" in serialized
        (archive,) = store.conn.execute("SELECT message FROM events").fetchone()
        assert "UNIMPORTANT_TANGENT" in archive
        assert len(serialized.encode()) < len(archive.encode()) // 10


def test_revision_conflict_does_not_overwrite_state(tmp_path):
    with ContextStore(tmp_path / "state.sqlite", tmp_path) as store:
        store.update("one", {"intent": "plan", "ask": "Original"}, response(), 0)
        with pytest.raises(ValueError, match="changed during"):
            store.update("one", {"intent": "plan", "ask": "Wrong"}, response(), 0)
        assert store.load("one")["goal"] == "Original"
        assert store.conn.execute("SELECT count(*) FROM events").fetchone()[0] == 1


def test_steps_stay_stable_and_only_supervisor_completes_them(tmp_path):
    with ContextStore(tmp_path / "state.sqlite", tmp_path) as store:
        state = store.update("one", {"intent": "plan", "ask": "Goal"}, response(), 0)
        state = store.update(
            "one",
            {"intent": "continue", "ask": "Progress", "complete": [1]},
            response(plan=["Implement behavior"]),
            state["revision"],
        )
        assert [(s["id"], s["status"]) for s in state["plan"]] == [
            (1, "done"),
            (2, "pending"),
        ]
        with pytest.raises(ValueError, match="Unknown completed"):
            store.update(
                "one",
                {"intent": "continue", "ask": "Done", "complete": [99]},
                response(plan=[]),
                state["revision"],
            )
        assert store.load("one")["revision"] == 2


def test_model_cannot_set_step_status():
    with pytest.raises(ValueError):
        validate_message(
            response(plan=[{"ask": "Step", "status": "done"}]), response=True
        )


@pytest.mark.parametrize(
    "message",
    [
        {},
        {"intent": "plan", "ask": ""},
        {"intent": "plan", "ask": "Ask", "complete": [True]},
        {"intent": "plan", "ask": "Ask", "important": "not a list"},
        {"intent": "plan", "ask": "Ask", "shell": "unexpected"},
    ],
)
def test_invalid_conversation_rejected(message):
    with pytest.raises(ValueError):
        validate_message(message)


def test_conversation_uses_planner_card_and_returns_json(tmp_path, monkeypatch):
    received = []

    def plan(packet, *args):
        received.append(packet)
        return response()

    monkeypatch.setattr(harness, "converse_packet", plan)
    result = harness.run_conversation(
        tmp_path,
        tmp_path / "state.sqlite",
        "one",
        {"intent": "plan", "ask": "Core ask", "important": ["JSON only"]},
    )
    assert received[0]["ask"] == "Core ask"
    assert result["revision"] == 1
    assert json.loads(compact_json(result))["suggested_response"] == "Review the plan"


def test_generation_receives_saved_goal_and_current_step(tmp_path, monkeypatch):
    db = tmp_path / "state.sqlite"
    with ContextStore(db, tmp_path) as store:
        store.update(
            "one",
            {"intent": "plan", "ask": "Original ask", "important": ["Keep signatures"]},
            response(),
            0,
        )
    received = []

    def generate(task, context, *args):
        received.append((task, context))
        return [{"path": "new.py", "content": "value = 1\n"}]

    monkeypatch.setattr(harness, "generate_files", generate)
    assert (
        harness.main(
            [
                "generate",
                "--root",
                str(tmp_path),
                "--state",
                str(db),
                "--session",
                "one",
                "--step",
                "1",
                "--file",
                "new.py",
                "--output",
                str(tmp_path / "proposal.json"),
            ]
        )
        == 0
    )
    task, context = received[0]
    assert task == "Implement behavior"
    memory = next(c["planning_memory"] for c in context if "planning_memory" in c)
    assert memory["goal"] == "Original ask"
    assert memory["important"] == ["Keep signatures"]
    assert not (tmp_path / "new.py").exists()


def test_invalid_planner_output_is_retried_without_corrupting_checkpoint(
    tmp_path, monkeypatch
):
    calls = []

    def plan(packet, *args):
        calls.append(packet)
        return {"invalid": True} if len(calls) == 1 else response()

    monkeypatch.setattr(harness, "converse_packet", plan)
    result = harness.run_conversation(
        tmp_path,
        tmp_path / "state.sqlite",
        "one",
        {"intent": "plan", "ask": "Core ask"},
        attempts=2,
    )
    assert len(calls) == 2
    assert "validation_error" in calls[1]
    assert result["revision"] == 1


def test_recent_history_is_bounded_and_pinned_facts_never_truncated(tmp_path):
    with ContextStore(tmp_path / "state.sqlite", tmp_path) as store:
        for i in range(8):
            store.update(
                "one",
                {"intent": "continue", "ask": f"Step {i}", "important": [f"Fact {i}"]},
                response(plan=[], summary=f"At step {i}"),
                i,
            )
        state = store.load("one")
        assert len(state["recent"]) == 2
        assert state["goal"] == "Step 0"
        assert state["important"] == [f"Fact {i}" for i in range(8)]
        assert state["summary"] == "At step 7"
        assert store.conn.execute("SELECT count(*) FROM events").fetchone()[0] == 8


def test_pinned_fact_cannot_be_reclassified_as_background(tmp_path, monkeypatch):
    def plan(packet, *args):
        return response(important=["Keep API"], background=["Keep API", "A tangent"])

    monkeypatch.setattr(harness, "converse_packet", plan)
    result = harness.run_conversation(
        tmp_path,
        tmp_path / "state.sqlite",
        "one",
        {"intent": "plan", "ask": "Core ask", "important": ["Keep API"]},
    )
    assert result["important"] == []  # Pinned facts are retained once, not echoed.
    assert result["background"] == ["A tangent"]
    with ContextStore(tmp_path / "state.sqlite", tmp_path) as store:
        assert store.load("one")["important"] == ["Keep API"]


def test_serialized_plan_echo_cannot_add_steps_or_complete_them(tmp_path, monkeypatch):
    db = tmp_path / "state.sqlite"
    with ContextStore(db, tmp_path) as store:
        store.update("one", {"intent": "plan", "ask": "Goal"}, response(), 0)

    def plan(packet, *args):
        return response(
            plan=[
                json.dumps({"id": 1, "ask": "Implement behavior", "status": "complete"})
            ]
        )

    monkeypatch.setattr(harness, "converse_packet", plan)
    result = harness.run_conversation(
        tmp_path, db, "one", {"intent": "continue", "ask": "Next"}
    )
    assert result["plan"] == []
    with ContextStore(db, tmp_path) as store:
        assert len(store.load("one")["plan"]) == 2
        assert store.load("one")["plan"][0]["status"] == "pending"


def test_packet_deduplicates_pinned_facts_from_model_notes(tmp_path):
    with ContextStore(tmp_path / "state.sqlite", tmp_path) as store:
        state = store.update(
            "one",
            {"intent": "plan", "ask": "Goal", "important": ["Pinned fact"]},
            response(important=["Pinned fact", "Useful inferred note"]),
            0,
        )
        outgoing = packet(state, {"intent": "continue", "ask": "Next"})
        assert outgoing["important"] == ["Pinned fact"]
        assert outgoing["notes"] == ["Useful inferred note"]
