"""Local agent discovery and addressed messaging for RecursiveMAS.

Cards describe capabilities; the registry transports messages. This is an
in-process protocol, not an implementation of the external A2A wire protocol.
"""

from dataclasses import asdict, dataclass
from typing import Any, Callable
from uuid import uuid4


@dataclass(frozen=True)
class AgentCard:
    agent_id: str
    name: str
    skills: tuple[str, ...]
    version: str = "1.0"

    def __post_init__(self):
        if not self.agent_id or not self.name or not self.skills:
            raise ValueError("Agent cards require an ID, name, and skills")
        if any(not isinstance(skill, str) or not skill for skill in self.skills):
            raise ValueError("Skills must be nonempty strings")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AgentMessage:
    message_id: str
    sender: str
    recipient: str
    skill: str
    payload: dict[str, Any]
    in_reply_to: str | None = None


class AgentRegistry:
    """Explicit registration keeps discovery separate from executable handlers."""

    def __init__(self):
        self._cards: dict[str, AgentCard] = {}
        self._handlers: dict[str, Callable[[AgentMessage], dict[str, Any]]] = {}

    def register(self, card: AgentCard, handler: Callable | None = None):
        if card.agent_id in self._cards:
            raise ValueError(f"Agent already registered: {card.agent_id}")
        self._cards[card.agent_id] = card
        if handler is not None:
            self._handlers[card.agent_id] = handler

    def discover(self, skill: str) -> list[AgentCard]:
        return [card for card in self._cards.values() if skill in card.skills]

    def send(self, sender: str, recipient: str, skill: str,
             payload: dict[str, Any]) -> AgentMessage:
        if sender not in self._cards or recipient not in self._cards:
            raise ValueError("Both sender and recipient must be registered")
        if skill not in self._cards[recipient].skills:
            raise ValueError(f"Recipient does not advertise skill: {skill}")
        if recipient not in self._handlers:
            raise ValueError(f"Recipient has no message handler: {recipient}")
        request = AgentMessage(uuid4().hex, sender, recipient, skill, payload)
        result = self._handlers[recipient](request)
        if not isinstance(result, dict):
            raise TypeError("Agent handlers must return a dictionary")
        return AgentMessage(uuid4().hex, recipient, sender, skill, result,
                            in_reply_to=request.message_id)
