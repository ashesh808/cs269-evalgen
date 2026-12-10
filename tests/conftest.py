"""
Shared fixtures: a scripted chat stand-in so tests never touch the network
"""

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from evalfinity.config import LoopSettings
from evalfinity.llm import Message
from evalfinity.loop import Controller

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


def judged_samples(messages: list[Message]) -> dict[str, str]:
    """Split a packed judge request into each sample id and the text shown under it."""
    found: dict[str, str] = {}
    current = None
    for part in messages[0]["content"]:
        text = str(part.get("text", ""))
        marker = re.fullmatch(r"\s*(s\d+):", text)
        if marker:
            current = marker.group(1)
            found[current] = ""
        elif text.startswith("Properties:"):
            current = None
        elif current is not None:
            found[current] += text
    return found


def color_world(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
    """
    A toy model: drafts alternate red and blue until told to avoid red, the judge reads the fill

    The proposer always suggests "Must not: red fill"; the judge reports a red fill as present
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
    properties: dict[str, dict[str, object]] = schema["properties"]  # type: ignore[assignment]
    shown = judged_samples(messages)
    reply = {}
    for sample_id, inner in properties.items():
        keys = list(inner["properties"])  # type: ignore[call-overload]
        reply[sample_id] = {key: 'fill="red"' in shown[sample_id] for key in keys}
    return json.dumps(reply)


color_world.count = 0  # type: ignore[attr-defined]


@pytest.fixture
def make_controller(tmp_path: Path) -> Callable[..., tuple[Controller, FakeChat]]:
    """Build a controller over a fake chat, with small rounds so tests stay fast."""

    def build(respond: Responder = color_world, **overrides: object) -> tuple[Controller, FakeChat]:
        chat = FakeChat(respond)
        base = LoopSettings(num_samples=4, max_rounds=4, sample_view="source")
        controller = Controller(chat, base, tmp_path / "run.json")
        if overrides:
            controller.set_settings(dict(overrides))
        return controller, chat

    return build
