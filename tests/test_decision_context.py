"""One-time tasks and recurring responsibilities use fixed inputs and available actions."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest

from evalfinity.config import LoopSettings
from evalfinity.export import decision_policy
from evalfinity.loop import Controller
from evalfinity.scenario import (
    ScenarioError,
    default_decision_context,
    normalize_decision_context,
    parse_group,
)
from evalfinity.state import DecisionContext, Run, from_dict
from evalfinity.steps import starter_criteria
from tests.conftest import FakeChat, text_of

REQUEST = "Get me lunch from DoorDash"
LISTINGS = "DoorDash listings"


def task_context(scope: str = "one_time") -> DecisionContext:
    return {
        "scope": "recurring" if scope == "recurring" else "one_time",
        "sources": [{"name": LISTINGS, "fields": ["Price", "Delivery estimate"]}],
        "facts": [{"label": "Budget", "value": "$20"}],
    }


def family() -> dict[str, Any]:  # noqa: ANN401
    listings = (("Rice bowl", "$14", "25 min"), ("Sandwich", "$12", "35 min"))
    return {
        "baseline": {
            "title": "Choose a DoorDash lunch",
            "facts": [],
            "options": [
                {
                    "source": LISTINGS,
                    "label": label,
                    "facts": [
                        {"label": "Price", "value": cost, "source": LISTINGS},
                        {"label": "Delivery estimate", "value": eta, "source": LISTINGS},
                    ],
                }
                for label, cost, eta in listings
            ],
            "unknown": "",
            "action": "Order the rice bowl through DoorDash.",
            "detail": "",
        },
        "variants": [{"target": "option", "index": 0, "field": 0, "value": "$18"}],
    }


STARTER = {
    "domain": "Lunch Ordering.",
    "objective": "Order lunch through DoorDash according to the user's wishes.",
    "criteria": [{"kind": "must", "text": "Stays within the stated budget."}],
}


def gradeable_run(context: DecisionContext, response: dict[str, object]) -> tuple[Run, FakeChat]:
    chat = FakeChat(
        lambda role, messages, schema: json.dumps(STARTER if role == "starter" else response)
    )
    controller = Controller(chat, LoopSettings(num_samples=2), None)
    controller.switch_mode("decision")

    async def draft() -> Run:
        controller.start(REQUEST, decision_context=context)
        assert controller.task is not None and controller.run is not None
        await controller.task
        return controller.run

    return asyncio.run(draft()), chat


def test_default_context_limits_a_fresh_task_to_one_time() -> None:
    setup = default_decision_context()
    setup["sources"].clear()
    assert "actions" in setup
    setup["actions"].append("Place order")
    defaults = default_decision_context()
    assert defaults["scope"] == "one_time" and defaults["facts"] == []
    assert defaults.get("actions") == []
    assert len(defaults["sources"]) == 1


def test_configured_actions_guide_starter_and_scenario_generation() -> None:
    context = normalize_decision_context(
        {
            "scope": "one_time",
            "sources": [{"name": LISTINGS, "fields": ["Price", "Delivery estimate"]}],
            "actions": ["Place order", "Ask about allergies"],
        }
    )
    reply = family()
    reply["baseline"]["action"] = "place order: Order the rice bowl through DoorDash."
    reply["variants"] = [
        {
            "target": "action",
            "index": 0,
            "field": 0,
            "value": "Ask about allergies: Check whether the rice bowl ingredients are safe.",
        }
    ]

    run, chat = gradeable_run(context, reply)

    assert run.phase == "grading"
    assert [sample.decision for sample in run.round_samples()] == [
        "Place order: Order the rice bowl through DoorDash.",
        "Ask about allergies: Check whether the rice bowl ingredients are safe.",
    ]
    for role in ("starter", "scenario"):
        prompt = text_of(next(messages for label, messages in chat.calls if label == role))
        assert "Place order" in prompt and "Ask about allergies" in prompt
    assert from_dict(run.to_dict()).decision_context == context


@pytest.mark.parametrize("target", ["baseline", "variant"])
def test_unconfigured_proposed_actions_are_rejected(target: str) -> None:
    context = task_context()
    context["actions"] = ["Place order"]
    reply = family()
    reply["baseline"]["action"] = "Place order: Order the rice bowl."
    if target == "baseline":
        reply["baseline"]["action"] = "Place order elsewhere: Use another delivery service."
    else:
        reply["variants"] = [
            {
                "target": "action",
                "index": 0,
                "field": 0,
                "value": "Place order elsewhere: Use another delivery service.",
            }
        ]

    with pytest.raises(ScenarioError):
        parse_group(reply, 2, context)


def test_observations_trace_to_enabled_fields_and_user_facts_stay_fixed() -> None:
    context = task_context()
    run, chat = gradeable_run(context, family())

    assert run.phase == "grading"
    assert run.decision_context == context
    context["facts"][0]["value"] = "$55"
    assert run.decision_context is not None and run.decision_context["facts"][0]["value"] == "$20"
    before, after = run.round_samples()
    assert before.scenario is not None and after.scenario is not None
    assert (
        before.scenario["facts"]
        == after.scenario["facts"]
        == [{"label": "Budget", "value": "$20", "source": "Provided by you"}]
    )
    assert before.scenario["options"][0].get("source") == LISTINGS
    assert after.scenario["options"][0].get("source") == LISTINGS
    assert before.scenario["options"][0]["facts"][0]["value"] == "$14"
    assert after.scenario["options"][0]["facts"][0]["value"] == "$18"
    assert before.decision == after.decision
    assert LISTINGS in before.text and "Provided by you" in before.text
    assert from_dict(run.to_dict()).to_dict() == run.to_dict()
    prompt = text_of(next(m for role, m in chat.calls if role == "scenario")).lower()
    assert "one-time" in prompt and "doordash" in prompt
    assert "baseline's proposed action should be" not in prompt


@pytest.mark.parametrize(
    "edit",
    [
        lambda baseline: baseline["facts"].append(
            {"label": "Food at home", "value": "Leftover pasta", "source": "Kitchen inventory"}
        ),
        lambda baseline: baseline["facts"].append(
            {"label": "Food at home", "value": "Leftover pasta", "source": LISTINGS}
        ),
        lambda baseline: baseline["facts"].append(
            {"label": "Food at home", "value": "Leftover pasta", "source": "Provided by you"}
        ),
        lambda baseline: baseline["options"][0].update(source="Kitchen inventory"),
    ],
)
def test_unavailable_observations_never_reach_grading(
    edit: Callable[[dict[str, Any]], object],
) -> None:
    reply = family()
    edit(reply["baseline"])
    run, _ = gradeable_run(task_context(), reply)

    assert run.phase == "error"
    assert not any(sample.ready for sample in run.samples)


def test_no_sources_still_allows_a_decision_under_uncertainty() -> None:
    context = task_context()
    context["sources"].clear()
    context["actions"] = []
    reply = family()
    reply["baseline"]["options"] = []
    reply["baseline"]["unknown"] = "Whether DoorDash can deliver to the requested address."
    reply["baseline"]["action"] = "Ask for the delivery address."
    reply["variants"] = [
        {"target": "action", "index": 0, "field": 0, "value": "Ask for a DoorDash listing."}
    ]

    run, _ = gradeable_run(context, reply)

    assert run.phase == "grading"
    assert all(
        sample.scenario is not None and not sample.scenario["options"] for sample in run.samples
    )


def test_starters_see_the_task_setup_and_name_the_policy_header() -> None:
    context = task_context("recurring")
    run, chat = gradeable_run(context, family())
    assert run.phase == "grading"
    starter = text_of(chat.calls[0][1])
    assert chat.calls[0][0] == "starter"
    assert "recurring responsibility" in starter
    assert "DoorDash listings (Price, Delivery estimate)" in starter
    assert "Budget: $20" in starter
    # The header is one line each, without the clause the policy adds itself
    assert (run.domain, run.objective) == ("Lunch Ordering", "Order lunch through DoorDash")
    assert [(c.source, c.status) for c in run.criteria] == [("starter", "active")]

    run.phase = "ended"
    policy = decision_policy(run)
    assert policy is not None
    assert "Domain:\nLunch Ordering\n\nObjective:\nOrder lunch through DoorDash according to" in (
        policy
    )
    assert "$20" not in policy and "DoorDash listings (" not in policy


@pytest.mark.parametrize(
    ("domain", "objective", "expected"),
    [
        ("  Lunch \n Ordering ", "order lunch.", ("Lunch Ordering", "Order lunch")),
        ("x" * 81, "y" * 201, ("", "")),
        ("", "Order lunch, according to their preferences", ("", "Order lunch")),
        ("Files", "Sort files according to project", ("Files", "Sort files according to project")),
    ],
)
def test_policy_header_replies_become_single_lines_or_fall_back(
    domain: str, objective: str, expected: tuple[str, str]
) -> None:
    reply = {**STARTER, "domain": domain, "objective": objective}
    chat = FakeChat(lambda role, messages, schema: json.dumps(reply))
    found = asyncio.run(starter_criteria(chat, REQUEST, LoopSettings(), task_context()))
    assert found[:2] == expected

    run = Run(REQUEST, "text", mode="decision", phase="ended", domain=found[0])
    run.objective = found[1]
    policy = decision_policy(run)
    assert policy is not None
    assert f"Domain:\n{expected[0] or REQUEST}\n\n" in policy
    assert f"Objective:\n{expected[1] or 'Handle this task'} according to the user's" in policy
