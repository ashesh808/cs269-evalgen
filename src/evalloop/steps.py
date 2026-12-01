"""
The three LLM stages of a round: drafting samples, proposing criteria, and judging the table

The judge never sees a verdict, only the proposer does, so the table cannot leak the labels
Each judge request puts the sample before the criteria so later rounds reuse the cached prefix
"""

import json
import re
from collections.abc import Callable
from typing import TypedDict, cast

from evalloop.config import LoopSettings
from evalloop.llm import Chat, LLMError, Message
from evalloop.prompts import render
from evalloop.state import Criterion, Kind, Sample

SVG = re.compile(r"<svg\b.*?</svg>", re.S | re.I)

# A malformed JSON reply is asked for again this many times
PARSE_RETRIES = 2

# Proposals and verdicts are short, so their replies never need more room than this
SHORT_TOKENS = 2048


class DraftError(RuntimeError):
    """The drafter's reply held no usable output"""


class _ProposedCriterion(TypedDict):
    kind: Kind
    text: str


def extract(reply: str, output_format: str) -> str:
    """
    Pulls the output out of a drafter reply

    Args:
        reply: The reply text.
        output_format: svg or text.

    Returns:
        The SVG document, or the trimmed text.

    Raises:
        DraftError: An SVG reply holds no complete svg element.
    """
    if output_format == "text":
        return reply.strip()
    match = SVG.search(reply)
    if match is None:
        raise DraftError("reply holds no complete <svg> element")
    return match.group(0)


def sample_parts(sample: Sample, output_format: str, view: str) -> list[dict[str, object]]:
    """
    Shows one sample to the proposer or judge as message parts

    Args:
        sample: The sample.
        output_format: svg or text.
        view: For SVG, whether to show the source, the rendered image, or both.

    Returns:
        Text and image parts; the source stands in when no render has arrived yet.
    """
    if output_format == "text":
        return [{"type": "text", "text": sample.text}]
    parts: list[dict[str, object]] = []
    if view in ("image", "both") and sample.render:
        parts.append({"type": "image_url", "image_url": {"url": sample.render}})
    if view in ("source", "both") or not sample.render:
        parts.append({"type": "text", "text": f"SVG source:\n{sample.text}"})
    return parts


async def draft(chat: Chat, prompt: str, criteria: list[Criterion], s: LoopSettings) -> str:
    """
    Drafts one output for the prompt under the active criteria

    Args:
        chat: The LLM client.
        prompt: The user's prompt.
        criteria: The active criteria, followed as requirements.
        s: The model, temperature and output format.

    Returns:
        The SVG document or text.

    Raises:
        LLMError: The server failed.
        DraftError: The reply held no usable output.
    """
    messages: list[Message] = [
        {"role": "system", "content": render("draft_system", output_format=s.output_format)},
        {"role": "user", "content": render("draft_user", prompt=prompt, criteria=criteria)},
    ]
    reply = await chat.chat(
        messages,
        role="draft",
        model=s.model,
        thinking=s.thinking,
        temperature=s.draft_temperature,
        max_tokens=s.draft_max_tokens,
        concurrency=s.concurrency,
    )
    return extract(reply, s.output_format)


async def ask_json(
    chat: Chat,
    messages: list[Message],
    schema: dict[str, object],
    role: str,
    s: LoopSettings,
    *,
    validate: Callable[[dict[str, object]], bool] | None = None,
) -> dict[str, object]:
    """
    Asks for a reply following a JSON schema and parses it, retrying malformed replies

    Args:
        chat: The LLM client.
        messages: The request.
        schema: The JSON schema the reply must follow.
        role: What the call is for, for the log.
        s: The model and judge temperature.
        validate: Additional reply requirements for a stage that needs them.

    Returns:
        The parsed object.

    Raises:
        LLMError: The server failed, or no reply contained the required JSON.
    """
    for _ in range(PARSE_RETRIES + 1):
        reply = await chat.chat(
            messages,
            role=role,
            model=s.model,
            thinking=s.thinking,
            temperature=s.judge_temperature,
            max_tokens=SHORT_TOKENS if not s.thinking else s.draft_max_tokens,
            concurrency=s.concurrency,
            schema=schema,
        )
        try:
            parsed = json.loads(reply)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and (validate is None or validate(parsed)):
            return parsed
    if validate is not None:
        count = PARSE_RETRIES + 1
        raise LLMError(f"{role} reply did not match the required JSON format after {count} tries")
    raise LLMError(f"{role} reply was not a JSON object after {PARSE_RETRIES + 1} tries")


def _valid_proposals(reply: dict[str, object]) -> bool:
    """A deliberate empty list is valid. An absent or malformed list needs a retry."""
    entries = reply.get("criteria")
    return isinstance(entries, list) and all(
        isinstance(entry, dict)
        and entry.get("kind") in ("must", "must_not")
        and isinstance(text := entry.get("text"), str)
        and text.strip()
        for entry in entries
    )


async def propose(
    chat: Chat,
    prompt: str,
    samples: list[Sample],
    criteria: list[Criterion],
    s: LoopSettings,
    output_format: str,
) -> list[tuple[Kind, str]]:
    """
    Proposes new criteria that explain this round's verdicts

    Args:
        chat: The LLM client.
        prompt: The user's prompt.
        samples: This round's graded samples.
        criteria: Every criterion of the run, so none is proposed twice.
        s: The model, the proposal limit and the sample view.
        output_format: svg or text, as recorded on the run.

    Returns:
        Up to num_new_criteria (kind, text) pairs, possibly none.

    Raises:
        LLMError: The server failed or the reply never parsed.
    """
    if not samples:
        return []
    current = [c for c in criteria if c.status == "active"]
    retired = [c for c in criteria if c.status != "active"]
    accepted = sum(sample.verdict is True for sample in samples)
    head = render(
        "propose",
        prompt=prompt,
        limit=s.num_new_criteria,
        current=current,
        retired=retired,
        accepted=accepted,
        rejected=len(samples) - accepted,
    )
    parts: list[dict[str, object]] = [{"type": "text", "text": head}]
    for index, sample in enumerate(samples, start=1):
        verdict = "ACCEPTED" if sample.verdict else "REJECTED"
        parts.append({"type": "text", "text": f"\nOutput {index}: {verdict}"})
        parts.extend(sample_parts(sample, output_format, s.sample_view))
    item = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["must", "must_not"]},
            "text": {"type": "string"},
        },
        "required": ["kind", "text"],
        "additionalProperties": False,
    }
    schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "criteria": {"type": "array", "items": item, "maxItems": s.num_new_criteria},
        },
        "required": ["criteria"],
        "additionalProperties": False,
    }
    parsed = await ask_json(
        chat, [{"role": "user", "content": parts}], schema, "propose", s, validate=_valid_proposals
    )
    entries = cast("list[_ProposedCriterion]", parsed["criteria"])
    return [(entry["kind"], entry["text"].strip()) for entry in entries[: s.num_new_criteria]]


def judge_messages(
    prompt: str, sample: Sample, criteria: list[Criterion], s: LoopSettings, output_format: str
) -> list[Message]:
    """Build a judge request with the sample first and the criteria last."""
    parts: list[dict[str, object]] = [{"type": "text", "text": render("judge_head", prompt=prompt)}]
    parts.extend(sample_parts(sample, output_format, s.sample_view))
    parts.append({"type": "text", "text": render("judge_tail", criteria=criteria)})
    return [{"role": "user", "content": parts}]


async def judge(
    chat: Chat,
    prompt: str,
    sample: Sample,
    criteria: list[Criterion],
    s: LoopSettings,
    output_format: str,
) -> dict[str, bool | None]:
    """
    Asks whether one sample follows each of several criteria, in a single yes/no call

    Args:
        chat: The LLM client.
        prompt: The user's prompt.
        sample: The sample being judged.
        criteria: The criteria to answer, one boolean key each.
        s: The model and sample view.
        output_format: svg or text, as recorded on the run.

    Returns:
        Criterion id to whether the sample follows it, None for a key the reply missed.

    Raises:
        LLMError: The server failed or the reply never parsed.
    """
    schema: dict[str, object] = {
        "type": "object",
        "properties": {c.id: {"type": "boolean"} for c in criteria},
        "required": [c.id for c in criteria],
        "additionalProperties": False,
    }
    messages = judge_messages(prompt, sample, criteria, s, output_format)
    parsed = await ask_json(chat, messages, schema, "judge", s)
    verdicts: dict[str, bool | None] = {}
    for criterion in criteria:
        value = parsed.get(criterion.id)
        verdicts[criterion.id] = value if isinstance(value, bool) else None
    return verdicts
