"""
Shared fixtures: a scripted chat stand-in so tests never touch the network
"""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from evalloop.config import LoopSettings
from evalloop.llm import Message
from evalloop.loop import Controller

Responder = Callable[[str, list[Message], dict[str, object] | None], str]

SQUARE = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect fill="{}"/></svg>'
RED = SQUARE.format("red")
BLUE = SQUARE.format("blue")


def text_of(messages: list[Message]) -> str:
    """Join every text part of a request, for responders that match on content."""
    out = []
    for message in messages:
        content = message["content"]
        parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
        out.extend(str(part.get("text", "")) for part in parts)
    return "\n".join(out)


class FakeChat:
    """
    Answers each request with a function of its role, messages and schema, recording every call
    """

    def __init__(self, respond: Responder) -> None:
        self.respond = respond
        self.calls: list[tuple[str, list[Message]]] = []

    async def chat(
        self,
        messages: list[Message],
        *,
        role: str,
        model: str,
        thinking: bool,
        temperature: float,
        max_tokens: int,
        concurrency: int,
        schema: dict[str, object] | None = None,
    ) -> str:
        self.calls.append((role, messages))
        return self.respond(role, messages, schema)


def color_world(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
    """
    A toy model: drafts alternate red and blue until told to avoid red, the judge reads the fill

    The proposer always suggests "Must not: red fill", which the judge checks against the SVG text
    """
    text = text_of(messages)
    if role == "draft":
        if "Must not: red fill" in text:
            return BLUE
        color_world.count += 1  # type: ignore[attr-defined]
        return RED if color_world.count % 2 else BLUE  # type: ignore[attr-defined]
    if role == "propose":
        return json.dumps({"criteria": [{"kind": "must_not", "text": "red fill"}]})
    assert schema is not None
    keys = list(schema["properties"])  # type: ignore[call-overload]
    follows = 'fill="red"' not in text
    return json.dumps({key: follows for key in keys})


color_world.count = 0  # type: ignore[attr-defined]


@pytest.fixture
def make_controller(tmp_path: Path) -> Callable[..., tuple[Controller, FakeChat]]:
    """Build a controller over a fake chat, with small rounds so tests stay fast."""

    def build(respond: Responder = color_world, **overrides: object) -> tuple[Controller, FakeChat]:
        chat = FakeChat(respond)
        base = LoopSettings(num_samples=4, min_rounds=1, max_rounds=3)
        controller = Controller(chat, base, tmp_path / "run.json")
        if overrides:
            controller.set_settings(dict(overrides))
        return controller, chat

    return build
