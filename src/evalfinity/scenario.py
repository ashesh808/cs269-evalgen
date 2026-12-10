"""
Compact Decision Loop scenarios: validating a generated family, applying its patches, and the
canonical text the judge and proposer read

A family is one baseline card plus variants, each variant a single scalar change to the baseline.
Providers may ignore the reply schema, so everything is checked here and a bad family is rejected
whole. Optional procedural detail is for the UI only and never enters the canonical text.
"""

import copy
from typing import cast

from evalfinity.state import (
    ContextFact,
    ContextSource,
    DecisionContext,
    Fact,
    Option,
    Scenario,
)

# The source label of facts the person typed in, reserved: no generated card may cite it
USER_SOURCE = "Provided by you"
SCOPES = ("one_time", "recurring")

DEFAULT_SOURCE = "Requested service or public listings"
DEFAULT_FIELDS = ("Price", "Availability", "Estimated time")

MAX_SOURCES = 5
MAX_SOURCE_FIELDS = 8
MAX_SOURCE_WORDS = 6
MAX_CONTEXT_ACTIONS = 8
MAX_ACTION_NAME_WORDS = 6
MAX_CONTEXT_FACTS = 4
# Every person-provided fact is on every card, so together they leave room for the rest
MAX_CONTEXT_FACT_WORDS = 40

MAX_TITLE_WORDS = 10
MAX_VISIBLE_WORDS = 80
MAX_LABEL_WORDS = 5
MAX_VALUE_WORDS = 15
MAX_ACTION_WORDS = 20
MAX_UNKNOWN_WORDS = 20
MAX_DETAIL_WORDS = 40
MAX_FACTS = 6
MIN_OPTIONS, MAX_OPTIONS = 2, 4
MAX_OPTION_FACTS = 5

# Cards generated together, so a group is a baseline and up to this many minus one variants
GROUP_SIZE = 4

TARGETS = ("fact", "option", "unknown", "action")
SCENARIO_KEYS = {"title", "facts", "options", "unknown", "action", "detail"}
PATCH_KEYS = {"target", "index", "field", "value"}


class ScenarioError(ValueError):
    """A generated scenario or family broke the contract."""


def _words(text: str) -> int:
    return len(text.split())


def _text(value: object, name: str, limit: int, required: bool = True) -> str:
    if not isinstance(value, str):
        raise ScenarioError(f"{name} must be a string")
    text = " ".join(value.split())
    if required and not text:
        raise ScenarioError(f"{name} is empty")
    if _words(text) > limit:
        raise ScenarioError(f"{name} is over {limit} words")
    return text


def default_decision_context() -> DecisionContext:
    """A direct one-time task with one simulated public source and task-dependent actions."""
    return {
        "scope": "one_time",
        "sources": [{"name": DEFAULT_SOURCE, "fields": list(DEFAULT_FIELDS)}],
        "facts": [],
        "actions": [],
    }


def normalize_decision_context(raw: object) -> DecisionContext:
    """
    Validates a decision context and returns a fresh normalised copy; the input is never reused

    Names, labels and values have their whitespace collapsed; names and labels are unique
    ignoring case. Empty sources and facts mean none are enabled or provided. With no action
    names, the generator follows the request. Older contexts may omit actions.

    Raises:
        ScenarioError: The shape, scope, a count or a word limit is wrong, a name repeats, or a
            source uses the reserved person-provided label.
    """
    required = {"scope", "sources"}
    allowed = required | {"facts", "actions"}
    if not isinstance(raw, dict) or not required <= raw.keys() <= allowed:
        raise ScenarioError("context needs scope and sources, with optional actions and facts")
    scope = raw["scope"]
    if scope not in SCOPES:
        raise ScenarioError("context scope must be one_time or recurring")
    sources_raw, facts_raw = raw["sources"], raw.get("facts", [])
    if not isinstance(sources_raw, list) or len(sources_raw) > MAX_SOURCES:
        raise ScenarioError(f"context needs a list of at most {MAX_SOURCES} sources")
    sources: list[ContextSource] = []
    for item in sources_raw:
        if not isinstance(item, dict) or set(item) != {"name", "fields"}:
            raise ScenarioError("a source needs exactly a name and fields")
        name = _text(item["name"], "source name", MAX_SOURCE_WORDS)
        fields = item["fields"]
        if not isinstance(fields, list) or not 1 <= len(fields) <= MAX_SOURCE_FIELDS:
            raise ScenarioError(f"source {name} needs 1 to {MAX_SOURCE_FIELDS} fields")
        labels = [_text(f, f"{name} field", MAX_LABEL_WORDS) for f in fields]
        if len({f.casefold() for f in labels}) != len(labels):
            raise ScenarioError(f"source {name} repeats a field")
        sources.append({"name": name, "fields": labels})
    names = [s["name"].casefold() for s in sources]
    if len(set(names)) != len(names):
        raise ScenarioError("source names repeat")
    if USER_SOURCE.casefold() in names:
        raise ScenarioError(f"'{USER_SOURCE}' is reserved for facts the person provides")
    if not isinstance(facts_raw, list) or len(facts_raw) > MAX_CONTEXT_FACTS:
        raise ScenarioError(f"context needs a list of at most {MAX_CONTEXT_FACTS} facts")
    facts: list[ContextFact] = []
    for item in facts_raw:
        if not isinstance(item, dict) or set(item) != {"label", "value"}:
            raise ScenarioError("a provided fact needs exactly a label and a value")
        facts.append(
            {
                "label": _text(item["label"], "fact label", MAX_LABEL_WORDS),
                "value": _text(item["value"], "fact value", MAX_VALUE_WORDS),
            }
        )
    if len({f["label"].casefold() for f in facts}) != len(facts):
        raise ScenarioError("provided fact labels repeat")
    if sum(_words(f"{f['label']} {f['value']}") for f in facts) > MAX_CONTEXT_FACT_WORDS:
        raise ScenarioError(f"provided facts are over {MAX_CONTEXT_FACT_WORDS} words together")
    context = DecisionContext(scope=scope, sources=sources, facts=facts)
    if "actions" in raw:
        actions_raw = raw["actions"]
        if not isinstance(actions_raw, list) or len(actions_raw) > MAX_CONTEXT_ACTIONS:
            raise ScenarioError(f"context needs a list of at most {MAX_CONTEXT_ACTIONS} actions")
        actions = [_text(item, "action name", MAX_ACTION_NAME_WORDS) for item in actions_raw]
        if any(":" in name for name in actions):
            raise ScenarioError("action names cannot contain colons")
        if len({name.casefold() for name in actions}) != len(actions):
            raise ScenarioError("action names repeat")
        context["actions"] = actions
    return context


def _user_facts(context: DecisionContext | None) -> list[Fact]:
    """The person's facts as card facts, verbatim and attributed to the reserved source."""
    if context is None:
        return []
    return [
        {"label": f["label"], "value": f["value"], "source": USER_SOURCE} for f in context["facts"]
    ]


def _source(raw: object, grounding: dict[str, ContextSource], where: str) -> ContextSource:
    """The enabled source a generated item names, matched ignoring case."""
    if not isinstance(raw, str) or " ".join(raw.split()).casefold() not in grounding:
        raise ScenarioError(f"{where} cites a source that is not enabled")
    return grounding[" ".join(raw.split()).casefold()]


def _facts(
    value: object,
    name: str,
    low: int,
    high: int,
    grounding: dict[str, ContextSource] | None = None,
    fixed: ContextSource | None = None,
    taken: frozenset[str] = frozenset(),
) -> list[Fact]:
    """
    Validates a list of facts

    Args:
        grounding: Enabled sources by lower-cased name; None is the legacy label/value shape,
            otherwise every fact needs a source and a label that is one of that source's fields.
        fixed: The source an option's facts must all cite.
        taken: Lower-cased labels the person already provided, which a generated fact cannot reuse.
    """
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ScenarioError(f"{name} needs {low} to {high} facts")
    keys = {"label", "value"} if grounding is None else {"label", "value", "source"}
    facts: list[Fact] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != keys:
            raise ScenarioError(f"{name} facts need exactly {', '.join(sorted(keys))}")
        label = _text(item["label"], f"{name} label", MAX_LABEL_WORDS)
        text = _text(item["value"], f"{name} value", MAX_VALUE_WORDS)
        if grounding is None:
            facts.append({"label": label, "value": text})
            continue
        source = _source(item["source"], grounding, f"{name} fact '{label}'")
        if fixed is not None and source["name"] != fixed["name"]:
            raise ScenarioError(f"{name} facts must cite the option's source")
        allowed = {f.casefold(): f for f in source["fields"]}
        if label.casefold() not in allowed:
            raise ScenarioError(f"{name} fact '{label}' is not a field of {source['name']}")
        facts.append({"label": allowed[label.casefold()], "value": text, "source": source["name"]})
    labels = [f["label"].casefold() for f in facts]
    if len(set(labels)) != len(labels):
        raise ScenarioError(f"{name} labels repeat")
    if taken & set(labels):
        raise ScenarioError(f"{name} repeats a fact the person provided")
    return facts


def build(raw: object, context: DecisionContext | None = None) -> Scenario:
    """
    Checks one scenario object against the contract and returns it normalised

    With a context the card is grounded: every generated fact and option cites an enabled source
    and a field of it, no source means no generated facts or options, and the person's own facts
    count against the card's budgets but are not part of the result (parse_group adds them).
    A configured action list limits the labels the proposed decision can use.
    Without one the legacy label/value shape is checked.

    Raises:
        ScenarioError: A field is missing, empty, repeated, mismatched, ungrounded or too long.
    """
    if not isinstance(raw, dict) or set(raw) != SCENARIO_KEYS:
        raise ScenarioError("scenario needs exactly title, facts, options, unknown, action, detail")
    grounding = None if context is None else {s["name"].casefold(): s for s in context["sources"]}
    provided = _user_facts(context)
    taken = frozenset(f["label"].casefold() for f in provided)
    options_raw = raw["options"]
    if not isinstance(options_raw, list) or (
        options_raw and not MIN_OPTIONS <= len(options_raw) <= MAX_OPTIONS
    ):
        raise ScenarioError(f"scenario needs either zero or {MIN_OPTIONS} to {MAX_OPTIONS} options")
    if grounding == {} and (options_raw or raw["facts"]):
        raise ScenarioError("no source is enabled, so there are no facts or options to generate")
    options: list[Option] = []
    for item in options_raw:
        keys = {"label", "facts"} if grounding is None else {"label", "facts", "source"}
        if not isinstance(item, dict) or set(item) != keys:
            raise ScenarioError(f"an option needs exactly {', '.join(sorted(keys))}")
        label = _text(item["label"], "option label", MAX_LABEL_WORDS)
        if grounding is None:
            facts = _facts(item["facts"], "option", 1, MAX_OPTION_FACTS)
            options.append({"label": label, "facts": facts})
            continue
        source = _source(item["source"], grounding, f"option '{label}'")
        facts = _facts(item["facts"], "option", 1, MAX_OPTION_FACTS, grounding, source)
        options.append({"label": label, "facts": facts, "source": source["name"]})
    names = [o["label"].casefold() for o in options]
    if len(set(names)) != len(names):
        raise ScenarioError("option labels repeat")
    metrics = [[f["label"].casefold() for f in o["facts"]] for o in options]
    if any(m != metrics[0] for m in metrics):
        raise ScenarioError("options must share the same ordered metric labels")
    action = _text(raw["action"], "action", MAX_ACTION_WORDS)
    actions = context.get("actions", []) if context is not None else []
    if actions:
        label, _, decision = action.partition(":")
        key, decision = label.strip().casefold(), decision.strip()
        chosen = next((name for name in actions if name.casefold() == key), None)
        if chosen is None or not decision:
            raise ScenarioError("action must use an available action name followed by a decision")
        action = _text(f"{chosen}: {decision}", "action", MAX_ACTION_WORDS)
    scenario: Scenario = {
        "title": _text(raw["title"], "title", MAX_TITLE_WORDS),
        "facts": _facts(
            raw["facts"], "scenario", 0, MAX_FACTS - len(provided), grounding, None, taken
        ),
        "options": options,
        "unknown": _text(raw["unknown"], "unknown", MAX_UNKNOWN_WORDS, required=False),
        "action": action,
        "detail": _text(raw["detail"], "detail", MAX_DETAIL_WORDS, required=False),
    }
    # With a context the request itself, or the person's facts, may be all the card needs
    if context is None and not (scenario["facts"] or scenario["options"] or scenario["unknown"]):
        raise ScenarioError("card needs decision-relevant context")
    if visible_words({**scenario, "facts": provided + scenario["facts"]}) > MAX_VISIBLE_WORDS:
        raise ScenarioError(f"card is over {MAX_VISIBLE_WORDS} visible words")
    return scenario


def visible_words(scenario: Scenario) -> int:
    """Words a rater reads without expanding the detail."""
    parts = [scenario["title"], scenario["unknown"], scenario["action"]]
    parts += [f"{f['label']} {f['value']}" for f in scenario["facts"]]
    for option in scenario["options"]:
        parts.append(option["label"])
        parts += [f"{f['label']} {f['value']}" for f in option["facts"]]
    return sum(_words(p) for p in parts)


def _patch(base: Scenario, raw: object) -> tuple[str, Scenario]:
    """Apply one scalar patch to a copy of the baseline."""
    if not isinstance(raw, dict) or set(raw) != PATCH_KEYS:
        raise ScenarioError("a variant needs exactly target, index, field, value")
    target, index, field = raw["target"], raw["index"], raw["field"]
    if target not in TARGETS:
        raise ScenarioError("variant target must be fact, option, unknown or action")
    if any(not isinstance(n, int) or isinstance(n, bool) or n < 0 for n in (index, field)):
        raise ScenarioError("variant index and field must be non-negative integers")
    value = _text(raw["value"], "variant value", MAX_ACTION_WORDS)
    card = copy.deepcopy(base)
    try:
        if target == "fact":
            if field != 0:
                raise IndexError
            slot = cast("dict[str, object]", card["facts"][index])
            key = "value"
        elif target == "option":
            slot = cast("dict[str, object]", card["options"][index]["facts"][field])
            key = "value"
        else:
            if index or field:
                raise IndexError
            slot, key = cast("dict[str, object]", card), target
    except IndexError:
        raise ScenarioError(f"variant {target} {index}/{field} is out of range") from None
    if value.casefold() == str(slot[key]).casefold():
        raise ScenarioError("a variant must change its value")
    slot[key] = value
    return target, card


def parse_group(
    raw: dict[str, object], size: int, context: DecisionContext | None = None
) -> list[Scenario]:
    """
    Validates a generated family and expands it into size independent scenarios

    Args:
        raw: The parsed reply, {baseline, variants}.
        size: Cards wanted, the baseline included, so size - 1 variants.
        context: The run's decision context, None for the legacy shape. Patch coordinates count
            only the generated facts; the person's facts are then put first on every card,
            unchanged, so no variant can move or rewrite them.

    Returns:
        The baseline first, then each variant in reply order. When any variant changes the action
        the optional detail is cleared on every card, so none keeps detail written for another.

    Raises:
        ScenarioError: The family breaks the contract; none of it is usable.
    """
    if set(raw) != {"baseline", "variants"}:
        raise ScenarioError("reply needs exactly baseline and variants")
    base = build(raw["baseline"], context)
    variants = raw["variants"]
    if not isinstance(variants, list) or len(variants) != size - 1:
        raise ScenarioError(f"reply needs {size - 1} variants")
    patched = [_patch(base, item) for item in variants]
    cards = [base]
    for _, patched_card in patched:
        card = build(patched_card, context)
        if card in cards:
            raise ScenarioError("variants repeat the same card")
        cards.append(card)
    if any(target == "action" for target, _ in patched):
        for card in cards:
            card["detail"] = ""
    for card in cards:
        card["facts"] = _user_facts(context) + card["facts"]
    return cards


def _cite(item: Fact | Option) -> str:
    source = item.get("source")
    return f" (source: {source})" if source else ""


def situation_text(scenario: Scenario) -> str:
    """
    The canonical situation of a card: title, facts, options and unknown, never the detail

    A grounded fact or option names its source, so the proposer reads each value as a reading of
    that source and not as something the agent was given; legacy cards read as before.
    """
    lines = [scenario["title"]]
    if scenario["facts"]:
        lines += ["", *(f"{f['label']}: {f['value']}{_cite(f)}" for f in scenario["facts"])]
    if scenario["options"]:
        lines += ["", "Options:"]
        for option in scenario["options"]:
            parts = [f"{f['label']}: {f['value']}" for f in option["facts"]]
            if source := option.get("source"):
                parts.insert(0, f"source: {source}")
            lines.append(f"- {option['label']} ({'; '.join(parts)})")
    if scenario["unknown"]:
        lines += ["", f"Unknown: {scenario['unknown']}"]
    return "\n".join(lines)


def reply_schema(size: int, context: DecisionContext | None = None) -> dict[str, object]:
    """
    The JSON schema asked of the provider, which validation never trusts it to follow

    With a context, facts and options carry a source limited to the enabled names and labels
    limited to the sources' fields; with no source enabled, facts and options must be empty.
    """
    fact: dict[str, object] = {
        "type": "object",
        "properties": {"label": {"type": "string"}, "value": {"type": "string"}},
        "required": ["label", "value"],
        "additionalProperties": False,
    }
    option: dict[str, object] = {
        "type": "object",
        "properties": {"label": {"type": "string"}, "facts": {"type": "array", "items": fact}},
        "required": ["label", "facts"],
        "additionalProperties": False,
    }
    facts_limit: dict[str, object] = {}
    options_limit: dict[str, object] = {}
    if context is not None and not context["sources"]:
        # An empty enum is not a valid schema, so the cards simply may hold no facts or options
        facts_limit = options_limit = {"maxItems": 0}
    elif context is not None:
        sources = context["sources"]
        labels = list(dict.fromkeys(f for s in sources for f in s["fields"]))
        names = [s["name"] for s in sources]
        fact = {
            "type": "object",
            "properties": {
                "label": {"type": "string", "enum": labels},
                "value": {"type": "string"},
                "source": {"type": "string", "enum": names},
            },
            "required": ["label", "value", "source"],
            "additionalProperties": False,
        }
        option = {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "facts": {"type": "array", "items": fact},
                "source": {"type": "string", "enum": names},
            },
            "required": ["label", "facts", "source"],
            "additionalProperties": False,
        }
    card = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "facts": {"type": "array", "items": fact, **facts_limit},
            "options": {"type": "array", "items": option, **options_limit},
            "unknown": {"type": "string"},
            "action": {"type": "string"},
            "detail": {"type": "string"},
        },
        "required": sorted(SCENARIO_KEYS),
        "additionalProperties": False,
    }
    patch = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "enum": list(TARGETS)},
            "index": {"type": "integer"},
            "field": {"type": "integer"},
            "value": {"type": "string"},
        },
        "required": sorted(PATCH_KEYS),
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "baseline": card,
            "variants": {
                "type": "array",
                "items": patch,
                "minItems": size - 1,
                "maxItems": size - 1,
            },
        },
        "required": ["baseline", "variants"],
        "additionalProperties": False,
    }
