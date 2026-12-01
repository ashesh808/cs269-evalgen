"""
Tests reply extraction, how samples are shown to the LLM, and judge reply parsing
"""

import asyncio
import json

import pytest

from evalloop.config import LoopSettings
from evalloop.llm import LLMError, Message
from evalloop.state import Criterion, Sample
from evalloop.steps import DraftError, extract, judge, propose, sample_parts
from tests.conftest import RED, FakeChat


def test_extract_pulls_svg_out_of_prose() -> None:
    assert extract(f"Here you go:\n```svg\n{RED}\n```", "svg") == RED


def test_extract_rejects_reply_without_svg() -> None:
    with pytest.raises(DraftError):
        extract("I cannot draw that", "svg")


def test_sample_parts_fall_back_to_source_without_render() -> None:
    sample = Sample(id="s1", round=1, text=RED)
    parts = sample_parts(sample, "svg", "image")
    assert [p["type"] for p in parts] == ["text"]
    sample.render = "data:image/png;base64,AAAA"
    assert [p["type"] for p in sample_parts(sample, "svg", "both")] == ["image_url", "text"]
    assert [p["type"] for p in sample_parts(sample, "svg", "image")] == ["image_url"]


def test_judge_marks_missing_keys_unknown() -> None:
    chat = FakeChat(lambda role, messages, schema: json.dumps({"c1": True, "c2": "yes"}))
    criteria = [Criterion("c1", "must", "a", 1), Criterion("c2", "must", "b", 1)]
    sample = Sample(id="s1", round=1, text=RED)
    verdicts = asyncio.run(judge(chat, "p", sample, criteria, LoopSettings(), "svg"))
    assert verdicts == {"c1": True, "c2": None}


def test_judge_puts_sample_before_criteria() -> None:
    chat = FakeChat(lambda role, messages, schema: json.dumps({"c1": True}))
    sample = Sample(id="s1", round=1, text=RED)
    asyncio.run(judge(chat, "p", sample, [Criterion("c1", "must", "a", 1)], LoopSettings(), "svg"))
    parts = chat.calls[0][1][0]["content"]
    assert "SVG source" in parts[1]["text"]
    assert "c1: Must: a" in parts[-1]["text"]


def test_judge_retries_malformed_json_then_fails() -> None:
    chat = FakeChat(lambda role, messages, schema: "not json")
    sample = Sample(id="s1", round=1, text=RED)
    with pytest.raises(LLMError):
        asyncio.run(
            judge(chat, "p", sample, [Criterion("c1", "must", "a", 1)], LoopSettings(), "svg")
        )
    assert len(chat.calls) == 3


def test_propose_caps_count_and_shows_verdicts() -> None:
    reply = {"criteria": [{"kind": "must", "text": f"thing {i}"} for i in range(5)]}
    chat = FakeChat(lambda role, messages, schema: json.dumps(reply))
    samples = [Sample(id="s1", round=1, text=RED, verdict=True)]
    found = asyncio.run(propose(chat, "p", samples, [], LoopSettings(num_new_criteria=2), "svg"))
    assert found == [("must", "thing 0"), ("must", "thing 1")]
    messages: list[Message] = chat.calls[0][1]
    assert any("ACCEPTED" in str(p.get("text")) for p in messages[0]["content"])


@pytest.mark.parametrize(
    ("verdicts", "guidance"),
    [
        ([True, True], "Use explicit prompt requirements visible in the accepted outputs"),
        (
            [False, False],
            "Look for explicit prompt requirements the rejected outputs repeatedly miss",
        ),
        ([True, False], "For similar outputs, consider an explicit prompt requirement"),
    ],
)
def test_propose_uses_prompt_requirements_when_verdicts_give_little_contrast(
    verdicts: list[bool], guidance: str
) -> None:
    chat = FakeChat(lambda role, messages, schema: '{"criteria":[]}')
    samples = [
        Sample(id=f"s{i}", round=1, text=RED, verdict=value) for i, value in enumerate(verdicts)
    ]
    found = asyncio.run(propose(chat, "Draw a red circle", samples, [], LoopSettings(), "svg"))
    assert found == []
    assert len(chat.calls) == 1
    head = chat.calls[0][1][0]["content"][0]["text"]
    assert f"{sum(verdicts)} accepted and {len(verdicts) - sum(verdicts)} rejected" in head
    assert guidance in head


@pytest.mark.parametrize(
    "invalid",
    [{}, {"criteria": 1}, {"criteria": None}, {"criteria": [{"kind": "must", "text": None}]}],
)
def test_propose_retries_wrong_json_shape(invalid: dict[str, object]) -> None:
    replies = iter([invalid, {"criteria": [{"kind": "must", "text": " a red circle "}]}])
    chat = FakeChat(lambda role, messages, schema: json.dumps(next(replies)))
    sample = Sample(id="s1", round=1, text=RED, verdict=True)
    result = asyncio.run(propose(chat, "Draw a red circle", [sample], [], LoopSettings(), "svg"))
    assert result == [("must", "a red circle")]
    assert len(chat.calls) == 2


def test_propose_rejects_persistently_malformed_criteria() -> None:
    chat = FakeChat(lambda role, messages, schema: '{"criteria":[{"kind":"must","text":" "}]}')
    sample = Sample(id="s1", round=1, text=RED, verdict=True)
    with pytest.raises(LLMError, match="propose reply did not match the required JSON format"):
        asyncio.run(propose(chat, "Draw a red circle", [sample], [], LoopSettings(), "svg"))
    assert len(chat.calls) == 3
