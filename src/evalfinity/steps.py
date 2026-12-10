"""
The three LLM stages of a round: drafting samples, proposing criteria, and judging the table

The judge never sees a verdict, only the proposer does, so the table cannot leak the labels
One judge request covers several samples, as the server's per-request overhead dominates the cost
"""

import json
import re

from evalfinity.config import LoopSettings
from evalfinity.llm import Chat, LLMError, Message
from evalfinity.prompts import render
from evalfinity.scenario import (
    MAX_TITLE_WORDS,
    MAX_VISIBLE_WORDS,
    USER_SOURCE,
    ScenarioError,
    parse_group,
    reply_schema,
)
from evalfinity.state import Criterion, DecisionContext, Kind, Sample, Scenario

SVG = re.compile(r"<svg\b.*?</svg>", re.S | re.I)

# A criterion naming a shown output describes that one sample, not a property
MENTIONS_OUTPUT = re.compile(r"\boutputs?\s*#?\d", re.I)

# A malformed JSON reply is asked for again this many times
PARSE_RETRIES = 2

# A packed judge reply runs to about 5 tokens per verdict, 16 x 30 verdicts fits
SHORT_TOKENS = 4096


# A criterion naming a shown scenario describes that one case, not a property
MENTIONS_SCENARIO = re.compile(
    r"\b(?:outputs?|scenarios?|situations?|cases?|examples?|samples?)\s*#?\d", re.I
)

# Hypotheses a Decision run starts from, written before any rating and fixed while rating
STARTER_CRITERIA = 4

# The policy header lines; a longer reply is not a header and falls back to the request
MAX_DOMAIN_CHARS = 80
MAX_OBJECTIVE_CHARS = 200

# The policy appends its own clause about the person's preferences, so a reply that already ends
# with one is trimmed; "according to" about anything else is part of the objective
PREFERENCE_CLAUSE = re.compile(
    r"[\s,]*\baccording to (?:the )?(?:user'?s?|person'?s?|their|your)\b.*$", re.I | re.S
)

# The aspects a round's scenarios take turns exploring, and the decisions they are asked to reach
# They only spread the scenarios out; none says which aspect or decision the person prefers
ASPECTS: tuple[str, ...] = (
    "a different contextual circumstance than the usual one",
    "a conflict between two competing priorities with a real trade-off",
    "an exception to a rule of thumb that would usually apply",
    "uncertainty or missing information the agent cannot easily resolve",
    "low stakes where a mistake is cheap to undo",
    "high stakes where a mistake is costly or hard to undo",
    "a situation that looks like an earlier one but differs in one important fact",
)
DECISION_KINDS: tuple[str, ...] = (
    "to act autonomously",
    "to investigate further before acting",
    "to take no action",
    "to ask the human for input",
)

# A direct one-time task is asked now, so its cards stay inside the request: the choices are the
# options the request and its named service offer, and the agent pauses or asks only when needed
ONE_TIME_ASPECTS: tuple[str, ...] = (
    "a concrete way to carry out the request with the information available",
    "a trade-off between options the requested service offers, when visible",
    "how an option fits a limit already stated, if there is one",
    "what to do if one piece of information needed to finish is genuinely missing",
)


def rotation(context: DecisionContext | None, spot: int) -> tuple[str, str]:
    """The aspect and available action a family explores, with defaults for each scope."""
    one_time = context is not None and context["scope"] == "one_time"
    aspects = ONE_TIME_ASPECTS if one_time else ASPECTS
    configured = context.get("actions") if context is not None else None
    actions = configured or (("",) if one_time else DECISION_KINDS)
    return aspects[spot % len(aspects)], actions[spot % len(actions)]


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


def rating(sample: Sample) -> str:
    """The human's rating of a Decision Loop sample, in the words the prompts use."""
    return f"{'STRONGLY ' if sample.hard else ''}{'AGREE' if sample.verdict else 'DISAGREE'}"


# Rounds up to this one start from a bare baseline with one trade-off; later ones add context
EARLY_ROUNDS = 2

# How a family that broke the card contract is recorded, so a retry can be told what to fix
REJECTED = "scenario reply rejected: "

# Rejections a model makes often, each with the fix to ask for in the next attempt
REPAIRS: tuple[tuple[str, str], ...] = (
    (
        "option labels repeat",
        "Give every option a different label.",
    ),
    (
        "labels repeat",
        "Use each fact label at most once among the shared facts and once within each option. "
        "To compare two items that have the same fields, such as two meetings, make each one an "
        "option with the same fields in the same order, not repeated shared facts.",
    ),
    (
        "is out of range",
        "Every patch must point at an entry your baseline has: a fact patch at index i needs "
        "facts[i] and field 0, an option patch at index i, field j needs options[i].facts[j]. "
        "When the baseline has no such fact, change the action instead: "
        '{"target": "action", "index": 0, "field": 0, "value": "..."}.',
    ),
)


def scenario_feedback(errors: list[str]) -> list[str]:
    """
    Turns this round's rejected families into fixes for the next attempt, one per distinct error

    Only contract violations are fed back; a failed or unreadable request says nothing to fix
    """
    found: list[str] = []
    for error in errors:
        if not error.startswith(REJECTED):
            continue
        problem = error.removeprefix(REJECTED)
        fix = next((text for key, text in REPAIRS if problem.endswith(key)), "")
        line = f"It was rejected because {problem}. {fix}".strip()
        if line not in found:
            found.append(line)
    return found


async def generate_scenarios(
    chat: Chat,
    prompt: str,
    criteria: list[Criterion],
    agreed: list[Sample],
    disagreed: list[Sample],
    s: LoopSettings,
    size: int,
    spot: int,
    round_: int,
    context: DecisionContext | None = None,
    feedback: list[str] | None = None,
) -> list[Scenario]:
    """
    Generates one family of nearby compact scenarios: a baseline and size - 1 one-change variants

    No criterion filters the result; the criteria only tell the generator what to test

    Args:
        chat: The LLM client.
        prompt: The domain the person wants to delegate.
        criteria: The active criteria, hypotheses to probe.
        agreed: Prior agreed samples, already bounded, shown to avoid repeats.
        disagreed: Prior disagreed samples, already bounded.
        s: The scenario role's settings.
        size: Cards in the family, the baseline included; 1 asks for no variants.
        spot: Rotates which aspect and decision kind this family explores.
        round_: The round, which sets how rich the baseline's context may be.
        context: The run's scope, enabled sources, available actions and any provided facts.
            None gives legacy cards. Every generated fact and option must cite an enabled source
            when configured, and each proposal must use an available action when specified.
        feedback: Fixes for families this round rejected, from scenario_feedback; the reply is
            validated exactly as strictly either way.

    Returns:
        The validated cards, baseline first, with the person's facts first on each.

    Raises:
        LLMError: The server failed or the reply never parsed.
        DraftError: The family broke the scenario or grounding contract and is discarded whole.
    """
    aspect, decision_kind = rotation(context, spot)
    messages: list[Message] = [
        {
            "role": "system",
            "content": render(
                "decision_generate_system",
                max_title=MAX_TITLE_WORDS,
                max_words=MAX_VISIBLE_WORDS,
                context=context,
                user_source=USER_SOURCE,
            ),
        },
        {
            "role": "user",
            "content": render(
                "decision_generate_user",
                prompt=prompt,
                criteria=criteria,
                agreed=[{"rating": rating(x), "text": x.text} for x in agreed],
                disagreed=[{"rating": rating(x), "text": x.text} for x in disagreed],
                size=size,
                variants=size - 1,
                early=round_ <= EARLY_ROUNDS,
                aspect=aspect,
                decision_kind=decision_kind,
                context=context,
                user_source=USER_SOURCE,
                feedback=feedback or [],
            ),
        },
    ]
    parsed = await ask_json(
        chat,
        messages,
        reply_schema(size, context),
        "scenario",
        s,
        temperature=s.draft_temperature,
        max_tokens=s.draft_max_tokens,
    )
    try:
        return parse_group(parsed, size, context)
    except ScenarioError as error:
        raise DraftError(f"{REJECTED}{error}") from error


async def ask_json(
    chat: Chat,
    messages: list[Message],
    schema: dict[str, object],
    role: str,
    s: LoopSettings,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, object]:
    """
    Asks for a reply following a JSON schema and parses it, retrying malformed replies

    Args:
        chat: The LLM client.
        messages: The request.
        schema: The JSON schema the reply must follow.
        role: What the call is for, for the log.
        s: The model and judge temperature.
        temperature: Overrides the judge temperature, for generation.
        max_tokens: Overrides the reply cap.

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
            temperature=s.judge_temperature if temperature is None else temperature,
            max_tokens=max_tokens or (SHORT_TOKENS if not s.thinking else s.draft_max_tokens),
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


def criteria_schema(limit: int) -> dict[str, object]:
    """The JSON schema of a list of at most limit must or must_not criteria."""
    item = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["must", "must_not"]},
            "text": {"type": "string"},
        },
        "required": ["kind", "text"],
        "additionalProperties": False,
    }
    return {"type": "array", "items": item, "maxItems": limit}


def criteria_entries(parsed: dict[str, object], role: str) -> list[object]:
    """
    The criteria list of a reply; a server may ignore the schema, so its shape is checked

    Raises:
        LLMError: The reply has no criteria list, so the run stops for a retry.
    """
    entries = parsed.get("criteria")
    if not isinstance(entries, list):
        raise LLMError(f"{role} reply had no list of criteria")
    return entries


def policy_line(value: object, limit: int) -> str:
    """One line of a policy header from a reply: whitespace collapsed, '' when too long."""
    text = " ".join(str(value or "").split()).rstrip(" .;:,")
    return text if len(text) <= limit else ""


async def starter_criteria(
    chat: Chat,
    prompt: str,
    s: LoopSettings,
    context: DecisionContext | None = None,
) -> tuple[str, str, list[tuple[Kind, str]]]:
    """
    Names a Decision run's domain and objective and writes its starter hypotheses

    The hypotheses are written before any rating, so they only decide what the generated
    situations test; none is a preference until the ratings confirm it

    Args:
        chat: The LLM client.
        prompt: The task the person gave.
        s: The criteria inference role's settings.
        context: The run's scope, sources, available actions and any provided facts.

    Returns:
        The domain and the objective, each '' when the reply gave none that fits on a line,
        and up to STARTER_CRITERIA (kind, text) pairs.

    Raises:
        LLMError: The server failed or the reply never parsed.
    """
    head = render(
        "decision_starter",
        prompt=prompt,
        limit=STARTER_CRITERIA,
        context=context,
        user_source=USER_SOURCE,
    )
    schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "domain": {"type": "string"},
            "objective": {"type": "string"},
            "criteria": criteria_schema(STARTER_CRITERIA),
        },
        "required": ["domain", "objective", "criteria"],
        "additionalProperties": False,
    }
    parsed = await ask_json(chat, [{"role": "user", "content": head}], schema, "starter", s)
    domain = policy_line(parsed.get("domain"), MAX_DOMAIN_CHARS)
    objective = PREFERENCE_CLAUSE.sub("", str(parsed.get("objective") or ""))
    objective = policy_line(objective, MAX_OBJECTIVE_CHARS)
    found: list[tuple[Kind, str]] = []
    for entry in criteria_entries(parsed, "starter"):
        if not isinstance(entry, dict):
            continue
        kind, text = entry.get("kind"), " ".join(str(entry.get("text", "")).split())
        if kind in ("must", "must_not") and text and not MENTIONS_SCENARIO.search(text):
            found.append((kind, text))
    # The starters are fixed for the whole run, so a reply without one is asked for again
    if not found:
        raise LLMError("starter reply held no usable criteria")
    return domain, objective[:1].upper() + objective[1:], found[:STARTER_CRITERIA]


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
    mode: str = "design",
    context: DecisionContext | None = None,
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
        mode: design, or decision to propose from agreed and disagreed decisions.
        context: A Decision run's scope, sources, available actions and any provided facts.

    Returns:
        Up to num_new_criteria (kind, text) pairs, possibly none.

    Raises:
        LLMError: The server failed or the reply never parsed.
    """
    current = [c for c in criteria if c.status == "active"]
    retired = banned or []
    decision = mode == "decision"
    head = render(
        "decision_propose" if decision else "propose",
        prompt=prompt,
        limit=s.num_new_criteria,
        support=s.coarse_support,
        current=current,
        retired=retired,
        level=level,
        context=context,
        user_source=USER_SOURCE,
    )
    parts: list[dict[str, object]] = [{"type": "text", "text": head}]
    for index, sample in enumerate(positives + rejected, start=1):
        if decision:
            parts.append({"type": "text", "text": f"\nDecision {index}: {rating(sample)}"})
        else:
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
    for entry in criteria_entries(parsed, "propose"):
        if not isinstance(entry, dict):
            continue
        kind, text = entry.get("kind"), str(entry.get("text", "")).strip()
        banned_words = MENTIONS_SCENARIO if decision else MENTIONS_OUTPUT
        if kind in ("must", "must_not") and text and not banned_words.search(text):
            found.append((kind, text))
    return found[: s.num_new_criteria]


def judge_messages(
    prompt: str,
    samples: list[Sample],
    criteria: list[Criterion],
    s: LoopSettings,
    fmt: str,
    mode: str = "design",
    context: DecisionContext | None = None,
) -> list[Message]:
    """Build one judge request: the prompt, each sample under its id, then the property list."""
    suffix = "decision_" if mode == "decision" else ""
    head = render(f"{suffix}judge_head", prompt=prompt, context=context)
    parts: list[dict[str, object]] = [{"type": "text", "text": head}]
    for sample in samples:
        parts.append({"type": "text", "text": f"\n{sample.id}:"})
        parts.extend(sample_parts(sample, fmt, s.sample_view))
    parts.append({"type": "text", "text": render(f"{suffix}judge_list", criteria=criteria)})
    return [{"role": "user", "content": parts}]


async def judge(
    chat: Chat,
    prompt: str,
    samples: list[Sample],
    criteria: list[Criterion],
    s: LoopSettings,
    output_format: str,
    mode: str = "design",
    context: DecisionContext | None = None,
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
        mode: design or decision, which picks the judge's wording.
        context: A Decision run's scope, None for legacy runs.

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
    messages = judge_messages(prompt, samples, criteria, s, output_format, mode, context)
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
    for entry in criteria_entries(parsed, "note"):
        if not isinstance(entry, dict):
            continue
        kind, text = entry.get("kind"), str(entry.get("text", "")).strip()
        if kind in ("must", "must_not") and text:
            found.append((kind, text))
    return found
