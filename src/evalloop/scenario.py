"""
Compact Decision Loop scenarios: validating a generated family, applying its patches, and the
canonical text the judge and proposer read

A family is one baseline card plus variants, each variant a single scalar change to the baseline.
Providers may ignore the reply schema, so everything is checked here and a bad family is rejected
whole. Optional procedural detail is for the UI only and never enters the canonical text.
"""

import copy
from typing import cast

from evalloop.state import Fact, Option, Scenario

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


def _facts(value: object, name: str, low: int, high: int) -> list[Fact]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ScenarioError(f"{name} needs {low} to {high} facts")
    facts: list[Fact] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"label", "value"}:
            raise ScenarioError(f"{name} facts need exactly a label and a value")
        label = _text(item["label"], f"{name} label", MAX_LABEL_WORDS)
        value = _text(item["value"], f"{name} value", MAX_VALUE_WORDS)
        facts.append({"label": label, "value": value})
    labels = [f["label"].casefold() for f in facts]
    if len(set(labels)) != len(labels):
        raise ScenarioError(f"{name} labels repeat")
    return facts


def build(raw: object) -> Scenario:
    """
    Checks one scenario object against the contract and returns it normalised

    Raises:
        ScenarioError: A field is missing, empty, repeated, mismatched or too long.
    """
    if not isinstance(raw, dict) or set(raw) != SCENARIO_KEYS:
        raise ScenarioError("scenario needs exactly title, facts, options, unknown, action, detail")
    options_raw = raw["options"]
    if not isinstance(options_raw, list) or (
        options_raw and not MIN_OPTIONS <= len(options_raw) <= MAX_OPTIONS
    ):
        raise ScenarioError(f"scenario needs either zero or {MIN_OPTIONS} to {MAX_OPTIONS} options")
    options: list[Option] = []
    for item in options_raw:
        if not isinstance(item, dict) or set(item) != {"label", "facts"}:
            raise ScenarioError("an option needs exactly a label and facts")
        label = _text(item["label"], "option label", MAX_LABEL_WORDS)
        facts = _facts(item["facts"], "option", 1, MAX_OPTION_FACTS)
        options.append({"label": label, "facts": facts})
    names = [o["label"].casefold() for o in options]
    if len(set(names)) != len(names):
        raise ScenarioError("option labels repeat")
    metrics = [[f["label"].casefold() for f in o["facts"]] for o in options]
    if any(m != metrics[0] for m in metrics):
        raise ScenarioError("options must share the same ordered metric labels")
    scenario: Scenario = {
        "title": _text(raw["title"], "title", MAX_TITLE_WORDS),
        "facts": _facts(raw["facts"], "scenario", 0, MAX_FACTS),
        "options": options,
        "unknown": _text(raw["unknown"], "unknown", MAX_UNKNOWN_WORDS, required=False),
        "action": _text(raw["action"], "action", MAX_ACTION_WORDS),
        "detail": _text(raw["detail"], "detail", MAX_DETAIL_WORDS, required=False),
    }
    if not (scenario["facts"] or scenario["options"] or scenario["unknown"]):
        raise ScenarioError("card needs decision-relevant context")
    if visible_words(scenario) > MAX_VISIBLE_WORDS:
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


def parse_group(raw: dict[str, object], size: int) -> list[Scenario]:
    """
    Validates a generated family and expands it into size independent scenarios

    Args:
        raw: The parsed reply, {baseline, variants}.
        size: Cards wanted, the baseline included, so size - 1 variants.

    Returns:
        The baseline first, then each variant in reply order. When any variant changes the action
        the optional detail is cleared on every card, so none keeps detail written for another.

    Raises:
        ScenarioError: The family breaks the contract; none of it is usable.
    """
    if set(raw) != {"baseline", "variants"}:
        raise ScenarioError("reply needs exactly baseline and variants")
    base = build(raw["baseline"])
    variants = raw["variants"]
    if not isinstance(variants, list) or len(variants) != size - 1:
        raise ScenarioError(f"reply needs {size - 1} variants")
    patched = [_patch(base, item) for item in variants]
    cards = [base]
    for _, patched_card in patched:
        card = build(patched_card)
        if card in cards:
            raise ScenarioError("variants repeat the same card")
        cards.append(card)
    if any(target == "action" for target, _ in patched):
        for card in cards:
            card["detail"] = ""
    return cards


def situation_text(scenario: Scenario) -> str:
    """The canonical situation of a card: title, facts, options and unknown, never the detail."""
    lines = [scenario["title"]]
    if scenario["facts"]:
        lines += ["", *(f"{f['label']}: {f['value']}" for f in scenario["facts"])]
    if scenario["options"]:
        lines += ["", "Options:"]
        for option in scenario["options"]:
            facts = "; ".join(f"{f['label']}: {f['value']}" for f in option["facts"])
            lines.append(f"- {option['label']} ({facts})")
    if scenario["unknown"]:
        lines += ["", f"Unknown: {scenario['unknown']}"]
    return "\n".join(lines)


def reply_schema(size: int) -> dict[str, object]:
    """The JSON schema asked of the provider, which validation never trusts it to follow."""
    fact = {
        "type": "object",
        "properties": {"label": {"type": "string"}, "value": {"type": "string"}},
        "required": ["label", "value"],
        "additionalProperties": False,
    }
    option = {
        "type": "object",
        "properties": {"label": {"type": "string"}, "facts": {"type": "array", "items": fact}},
        "required": ["label", "facts"],
        "additionalProperties": False,
    }
    card = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "facts": {"type": "array", "items": fact},
            "options": {"type": "array", "items": option},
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
