"""
The three LLM stages of a round: drafting samples, proposing criteria, and judging the table

The judge never sees a verdict, only the proposer does, so the table cannot leak the labels
One judge request covers several samples, as the server's per-request overhead dominates the cost
"""

import json
import re

from evalloop.config import LoopSettings
from evalloop.llm import Chat, LLMError, Message
from evalloop.prompts import render
from evalloop.state import Criterion, Kind, Sample

SVG = re.compile(r"<svg\b.*?</svg>", re.S | re.I)

# A criterion naming a shown output describes that one sample, not a property
MENTIONS_OUTPUT = re.compile(r"\boutputs?\s*#?\d", re.I)

# A malformed JSON reply is asked for again this many times
PARSE_RETRIES = 2

# A packed judge reply runs to about 5 tokens per verdict, 16 x 30 verdicts fits
SHORT_TOKENS = 4096


class DraftError(RuntimeError):
    """The drafter's reply held no usable output"""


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


async def draft(
    chat: Chat,
    prompt: str,
    criteria: list[Criterion],
    s: LoopSettings,
    examples: list[str] | None = None,
) -> str:
    """
    Drafts one output for the prompt under the active criteria

    Args:
        chat: The LLM client.
        prompt: The user's prompt.
        criteria: The active criteria, followed as requirements.
        examples: Outputs the person pinned as the best, shown as references.
        s: The model, temperature and output format.

    Returns:
        The SVG document or text.

    Raises:
        LLMError: The server failed.
        DraftError: The reply held no usable output.
    """
    messages: list[Message] = [
        {"role": "system", "content": render("draft_system", output_format=s.output_format)},
        {
            "role": "user",
            "content": render(
                "draft_user", prompt=prompt, criteria=criteria, examples=examples or []
            ),
        },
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
) -> dict[str, object]:
    """
    Asks for a reply following a JSON schema and parses it, retrying malformed replies

    Args:
        chat: The LLM client.
        messages: The request.
        schema: The JSON schema the reply must follow.
        role: What the call is for, for the log.
        s: The model and judge temperature.

    Returns:
        The parsed object.

    Raises:
        LLMError: The server failed, or no reply parsed as a JSON object.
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
        if isinstance(parsed, dict):
            return parsed
    raise LLMError(f"{role} reply was not a JSON object after {PARSE_RETRIES + 1} tries")


async def propose(
    chat: Chat,
    prompt: str,
    positives: list[Sample],
    rejected: list[Sample],
    criteria: list[Criterion],
    s: LoopSettings,
    output_format: str,
    level: str = "coarse",
    banned: list[Criterion] | None = None,
) -> list[tuple[Kind, str]]:
    """
    Proposes criteria that explain rejections the current criteria miss

    Args:
        chat: The LLM client.
        prompt: The user's prompt.
        positives: A few recent accepted samples, the contrast.
        rejected: The unexplained rejected samples, the target.
        criteria: Every criterion of the run, so none is proposed twice.
        s: The model, the proposal limit and the sample view.
        output_format: svg or text, as recorded on the run.
        level: coarse asks what kind of design is wanted, fine asks which details.
        banned: Criteria a positive still in the evidence breaks, never to be proposed again.

    Returns:
        Up to num_new_criteria (kind, text) pairs, possibly none.

    Raises:
        LLMError: The server failed or the reply never parsed.
    """
    current = [c for c in criteria if c.status == "active"]
    retired = banned or []
    head = render(
        "propose",
        prompt=prompt,
        limit=s.num_new_criteria,
        current=current,
        retired=retired,
        level=level,
    )
    parts: list[dict[str, object]] = [{"type": "text", "text": head}]
    for index, sample in enumerate(positives + rejected, start=1):
        verdict = f"{'HARD ' if sample.hard else ''}{'YES' if sample.verdict else 'NO'}"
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
    parsed = await ask_json(chat, [{"role": "user", "content": parts}], schema, "propose", s)
    found: list[tuple[Kind, str]] = []
    for entry in parsed.get("criteria", []) or []:  # type: ignore[union-attr]
        if not isinstance(entry, dict):
            continue
        kind, text = entry.get("kind"), str(entry.get("text", "")).strip()
        if kind in ("must", "must_not") and text and not MENTIONS_OUTPUT.search(text):
            found.append((kind, text))
    return found[: s.num_new_criteria]


def judge_messages(
    prompt: str, samples: list[Sample], criteria: list[Criterion], s: LoopSettings, fmt: str
) -> list[Message]:
    """Build one judge request: the prompt, each sample under its id, then the property list."""
    parts: list[dict[str, object]] = [{"type": "text", "text": render("judge_head", prompt=prompt)}]
    for sample in samples:
        parts.append({"type": "text", "text": f"\n{sample.id}:"})
        parts.extend(sample_parts(sample, fmt, s.sample_view))
    parts.append({"type": "text", "text": render("judge_list", criteria=criteria)})
    return [{"role": "user", "content": parts}]


async def judge(
    chat: Chat,
    prompt: str,
    samples: list[Sample],
    criteria: list[Criterion],
    s: LoopSettings,
    output_format: str,
) -> dict[str, dict[str, bool | None]]:
    """
    Asks whether each sample has each property, in one true/false call

    Every answer has its own key, as positional formats let verdicts slide out of place

    Args:
        chat: The LLM client.
        prompt: The user's prompt.
        samples: The samples, one nested object each.
        criteria: The properties to answer, one boolean key each.
        s: The model and sample view.
        output_format: svg or text, as recorded on the run.

    Returns:
        Criterion id to sample id to whether the property is present, None for a missed key.

    Raises:
        LLMError: The server failed or the reply never parsed.
    """
    inner = {
        "type": "object",
        "properties": {c.id: {"type": "boolean"} for c in criteria},
        "required": [c.id for c in criteria],
        "additionalProperties": False,
    }
    schema: dict[str, object] = {
        "type": "object",
        "properties": {sample.id: inner for sample in samples},
        "required": [sample.id for sample in samples],
        "additionalProperties": False,
    }
    messages = judge_messages(prompt, samples, criteria, s, output_format)
    parsed = await ask_json(chat, messages, schema, "judge", s)
    cells: dict[str, dict[str, bool | None]] = {c.id: {} for c in criteria}
    for sample in samples:
        answers = parsed.get(sample.id)
        answers = answers if isinstance(answers, dict) else {}
        for criterion in criteria:
            value = answers.get(criterion.id)
            cells[criterion.id][sample.id] = value if isinstance(value, bool) else None
    return cells


async def note_criteria(
    chat: Chat,
    prompt: str,
    note: str,
    outcome: str,
    rounds: int,
    criteria: list[Criterion],
    s: LoopSettings,
) -> list[tuple[Kind, str]]:
    """
    Turns the note a person wrote when ending a run by hand into criteria

    Args:
        chat: The LLM client.
        prompt: The user's prompt.
        note: Why they ended the run, in their words.
        outcome: converged when they stopped with nitpicks left, diverged when starting over.
        rounds: Rounds the run lasted, for context.
        criteria: The criteria already in use, so none is repeated.
        s: The model and judge temperature.

    Returns:
        (kind, text) pairs, possibly none.

    Raises:
        LLMError: The server failed or the reply never parsed.
    """
    head = render(
        "note",
        prompt=prompt,
        note=note,
        outcome=outcome,
        rounds=rounds,
        current=[c for c in criteria if c.status == "active"],
    )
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
        "properties": {"criteria": {"type": "array", "items": item, "maxItems": 10}},
        "required": ["criteria"],
        "additionalProperties": False,
    }
    parsed = await ask_json(chat, [{"role": "user", "content": head}], schema, "note", s)
    found: list[tuple[Kind, str]] = []
    for entry in parsed.get("criteria", []) or []:  # type: ignore[union-attr]
        if not isinstance(entry, dict):
            continue
        kind, text = entry.get("kind"), str(entry.get("text", "")).strip()
        if kind in ("must", "must_not") and text:
            found.append((kind, text))
    return found
