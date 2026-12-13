"""Offline checks for local card discovery and messaging."""
import asyncio

import pytest

from scripts.agent_cards import AgentCard, AgentRegistry
from scripts.recursive_task_scheduler import RecursiveTaskScheduler


def test_agents_can_message_each_other():
    registry = AgentRegistry()
    registry.register(AgentCard("coder", "Coder", ("code",)))
    registry.register(AgentCard("reviewer", "Reviewer", ("review",)),
                      lambda message: {"reviewed": message.payload["code"]})
    card, = registry.discover("review")
    reply = registry.send("coder", card.agent_id, "review", {"code": "pass"})
    assert (reply.sender, reply.recipient) == ("reviewer", "coder")
    assert reply.in_reply_to
    assert reply.payload == {"reviewed": "pass"}


def test_invalid_routes_never_execute_handler():
    registry = AgentRegistry()
    calls = []
    card = AgentCard("worker", "Worker", ("code",))
    registry.register(card, lambda message: calls.append(message))
    with pytest.raises(ValueError, match="already registered"):
        registry.register(card)
    with pytest.raises(ValueError, match="registered"):
        registry.send("unknown", "worker", "code", {})
    with pytest.raises(ValueError, match="advertise"):
        registry.send("worker", "worker", "review", {})
    assert registry.discover("unknown") == []
    assert calls == []


def test_scheduler_dispatches_via_cards():
    scheduler = RecursiveTaskScheduler()
    result = asyncio.run(scheduler.execute_task("Read integers", mode="deep"))
    assert len(result["dag_nodes"]) == 3
    for node in result["dag_nodes"]:
        reply = node["result"]
        assert reply["agent_card"]["skills"]
        assert reply["message_id"] != reply["in_reply_to"]
        assert reply["code"]


def test_fast_path_sends_no_messages(monkeypatch):
    scheduler = RecursiveTaskScheduler()
    def fail(*args, **kwargs):
        raise AssertionError("Unexpected specialist message")
    monkeypatch.setattr(scheduler.agents, "send", fail)
    result = asyncio.run(scheduler.execute_task("Read integers", mode="fast"))
    assert result["subagents_spawned"] == 0
