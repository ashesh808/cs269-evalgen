"""
Tests reply extraction, how samples are shown to the LLM, and judge reply parsing
"""

import asyncio
import json

import pytest

from evalfinity.config import LoopSettings
from evalfinity.llm import LLMError, Message
from evalfinity.state import Criterion, Sample
from evalfinity.steps import DraftError, extract, judge, propose, sample_parts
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
    reply = {"s1": {"c1": True, "c2": "yes"}, "s2": {"c1": False}}
    chat = FakeChat(lambda role, messages, schema: json.dumps(reply))
    criteria = [Criterion("c1", "must", "a", 1), Criterion("c2", "must", "b", 1)]
    samples = [Sample(id="s1", round=1, text=RED), Sample(id="s2", round=1, text=RED)]
    cells = asyncio.run(judge(chat, "p", samples, criteria, LoopSettings(), "svg"))
    assert cells == {"c1": {"s1": True, "s2": False}, "c2": {"s1": None, "s2": None}}


def test_judge_packs_samples_then_properties() -> None:
    chat = FakeChat(lambda role, messages, schema: json.dumps({}))
    samples = [Sample(id="s1", round=1, text=RED), Sample(id="s2", round=1, text=RED)]
    criteria = [Criterion("c1", "must_not", "a red fill", 1)]
    asyncio.run(judge(chat, "p", samples, criteria, LoopSettings(), "svg"))
    parts = chat.calls[0][1][0]["content"]
    texts = [str(p.get("text", "")) for p in parts]
    assert texts.index("\ns1:") < texts.index("\ns2:") < len(texts) - 1
    assert "c1: a red fill" in texts[-1] and "Must not" not in texts[-1]


def test_judge_retries_malformed_json_then_fails() -> None:
    chat = FakeChat(lambda role, messages, schema: "not json")
    samples = [Sample(id="s1", round=1, text=RED)]
    with pytest.raises(LLMError):
        asyncio.run(
            judge(chat, "p", samples, [Criterion("c1", "must", "a", 1)], LoopSettings(), "svg")
        )
    assert len(chat.calls) == 3


def test_propose_caps_count_and_shows_verdicts() -> None:
    reply = {"criteria": [{"kind": "must", "text": f"thing {i}"} for i in range(5)]}
    chat = FakeChat(lambda role, messages, schema: json.dumps(reply))
    positives = [Sample(id="s1", round=1, text=RED, verdict=True)]
    rejected = [Sample(id="s2", round=1, text=RED, verdict=False)]
    settings = LoopSettings(num_new_criteria=2)
    found = asyncio.run(propose(chat, "p", positives, rejected, [], settings, "svg"))
    assert found == [("must", "thing 0"), ("must", "thing 1")]
    messages: list[Message] = chat.calls[0][1]
    texts = [str(p.get("text")) for p in messages[0]["content"]]
    assert "\nOutput 1: YES" in texts and "\nOutput 2: NO" in texts
    assert "what kind of design" in texts[0]
    asyncio.run(propose(chat, "p", positives, rejected, [], settings, "svg", "fine"))
    assert "which details they want" in str(chat.calls[1][1][0]["content"][0]["text"])
