"""One-time tasks and recurring responsibilities use a fixed set of available inputs."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest

from evalloop.config import LoopSettings
from evalloop.export import decision_policy
from evalloop.loop import Controller
from evalloop.scenario import default_decision_context
from evalloop.state import DecisionContext, Run, from_dict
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


def gradeable_run(context: DecisionContext, response: dict[str, object]) -> tuple[Run, FakeChat]:
    chat = FakeChat(lambda role, messages, schema: json.dumps(response))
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
    defaults = default_decision_context()
    assert defaults["scope"] == "one_time" and defaults["facts"] == []
    assert len(defaults["sources"]) == 1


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
    prompt = text_of(chat.calls[0][1]).lower()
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


def test_recurring_policy_exports_trigger_and_allowed_inputs() -> None:
    context = task_context("recurring")
    run, chat = gradeable_run(context, family())
    assert run.phase == "grading"
    assert "recurring" in text_of(chat.calls[0][1]).lower()
    run.phase = "ended"
    policy = decision_policy(run)
    assert policy is not None
    assert "the schedule or trigger" in policy
    assert "DoorDash listings (Price, Delivery estimate)" in policy
    assert "Treat other information as unknown" in policy
    assert "$20" not in policy
