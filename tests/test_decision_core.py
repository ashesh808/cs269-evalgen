"""
Tests the Decision Loop core: old saves, mode isolation, starter criteria, continuous batches,
generation, evidence, roles and the policy inferred when the person is done
"""

import asyncio
import io
import json
import re
import zipfile
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import asdict
from itertools import cycle
from pathlib import Path

import pytest

from evalfinity.config import LoopSettings
from evalfinity.export import build_zip, decision_policy
from evalfinity.llm import CallLog, LLMError, Message
from evalfinity.loop import Controller, LoopError
from evalfinity.state import Criterion, Run, Sample, decision_text, from_dict
from tests.conftest import FakeChat, Responder, judged_samples, text_of

ASK = "Asks the human first when the stakes are unclear."
# A starter hypothesis the ratings below contradict: they agree with asking, not proceeding
GUESS = "Proceeds without asking when a vendor invite conflicts with a review."
TITLE = "A meeting conflicts with a review"
CASES = ["ASK the human which meeting to keep.", "PROCEED by declining the vendor invite."]
LISTINGS = "Requested service or public listings"
DOMAIN = "Calendar Management"
OBJECTIVE = "Manage calendar conflicts"
COMPLETED = "Session status:\nCompleted — criteria inferred from human judgments."
SCOPE = (
    "Scope:\nThese criteria express inferred user preferences within the explored decision "
    "domain. They do not independently authorize external actions.\n"
)
PROPERTY = re.compile(r"^(c\d+) \[(?:requirement|prohibited)\]: (.+)$", re.M)


def meeting_group(first_action: str, second_action: str) -> dict[str, object]:
    return {
        "baseline": {
            "title": TITLE,
            "facts": [
                {"label": "Availability", "value": "Vendor meeting at noon", "source": LISTINGS}
            ],
            "options": [],
            "unknown": "Whether the vendor meeting is urgent",
            "action": first_action,
            "detail": "",
        },
        "variants": [{"target": "action", "index": 0, "field": 0, "value": second_action}],
    }


class RoleChat(FakeChat):
    """A fake chat that also keeps the model settings each call was made with."""

    def __init__(self, respond: Responder) -> None:
        super().__init__(respond)
        self.settings: list[dict[str, object]] = []

    async def chat(self, messages: list[Message], **kwargs: object) -> str:  # type: ignore[override]
        self.settings.append({k: v for k, v in kwargs.items() if k != "schema"})
        return await super().chat(messages, **kwargs)  # type: ignore[arg-type]

    def roles(self) -> list[str]:
        return [role for role, _ in self.calls]


def starter_reply(
    starters: Iterable[tuple[str, str]] = (("must", GUESS),),
    domain: str = DOMAIN,
    objective: str = OBJECTIVE,
) -> str:
    criteria = [{"kind": kind, "text": text} for kind, text in starters]
    return json.dumps({"domain": domain, "objective": objective, "criteria": criteria})


def world(
    cases: Iterable[str],
    starters: Iterable[tuple[str, str]] = (("must", GUESS),),
    proposals: Iterable[tuple[str, str]] = (("must", ASK),),
) -> Responder:
    """
    Generates paired actions, endlessly, after a fixed starter set

    The scripted judge reads each property's text: one about asking is present in a card whose
    action asks, any other in a card whose action proceeds
    """
    queue = cycle(cases)
    first = starter_reply(starters)
    proposed = json.dumps({"criteria": [{"kind": k, "text": t} for k, t in proposals]})

    def respond(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
        if role == "starter":
            return first
        if role == "scenario":
            return json.dumps(meeting_group(next(queue), next(queue)))
        if role == "propose":
            return proposed
        assert role == "judge" and schema is not None
        shown = judged_samples(messages)
        texts = dict(PROPERTY.findall(text_of(messages)))
        properties: dict[str, dict[str, object]] = schema["properties"]  # type: ignore[assignment]
        return json.dumps(
            {
                sample_id: {
                    key: ("ASK" if texts[key].lower().startswith("ask") else "PROCEED")
                    in shown[sample_id]
                    for key in inner["properties"]  # type: ignore[union-attr]
                }
                for sample_id, inner in properties.items()
            }
        )

    return respond


def scenarios_only(reply: Callable[[], str]) -> Responder:
    """Answer the starter request with one hypothesis and every other request with reply()."""
    return lambda role, m, s: starter_reply() if role == "starter" else reply()


def build(
    tmp_path: Path, respond: Responder, mode: str = "decision", **settings: object
) -> tuple[Controller, RoleChat]:
    chat = RoleChat(respond)
    values: dict[str, object] = {"num_samples": 2, "coarse_support": 1}
    base = LoopSettings(**{**values, **settings})  # type: ignore[arg-type]
    controller = Controller(chat, base, tmp_path / "run.json", CallLog(tmp_path / "calls.jsonl"))
    controller.switch_mode(mode)
    return controller, chat


async def settle(controller: Controller) -> None:
    if controller.task is not None:
        await controller.task


def asks(sample: Sample) -> bool:
    return "ASK" in sample.text


def rate(controller: Controller, yes: Callable[[Sample], bool], hard: bool = False) -> None:
    """Grade this round: agree where `yes` holds, disagree elsewhere."""
    run = controller.run
    assert run is not None
    for sample in run.round_samples():
        if sample.ready:
            controller.grade(sample.id, yes(sample), hard=hard and not yes(sample))


def ready(
    sample_id: str, round_: int, verdict: bool, *, hard: bool = False, pinned: bool = False
) -> Sample:
    return Sample(
        id=sample_id,
        round=round_,
        text=sample_id,
        ready=True,
        verdict=verdict,
        hard=hard,
        pinned=pinned,
    )


def policy_of(controller: Controller) -> str:
    assert controller.run is not None
    policy = decision_policy(controller.run)
    assert policy is not None
    return policy


# ---------- Old saves and the model of a decision ----------


def test_runs_saved_before_modes_load_as_design() -> None:
    old = {
        "prompt": "draw",
        "output_format": "svg",
        "samples": [{"id": "s1", "round": 1, "text": "<svg/>", "verdict": True}],
    }

    run = from_dict(old)

    assert run.mode == "design"
    assert run.samples[0].situation == run.samples[0].decision == ""
    assert run.samples[0].scenario is None
    assert from_dict({**old, "mode": "bogus"}).mode == "design"
    assert from_dict(Run("p", "text", mode="decision").to_dict()).mode == "decision"


def test_local_file_without_modes_loads_as_design(tmp_path: Path) -> None:
    file = tmp_path / "run.json"
    run = Run("draw", "svg")
    file.write_text(json.dumps({"settings": {"num_samples": 3}, "run": run.to_dict(), "past": []}))

    controller = Controller(FakeChat(world([])), LoopSettings(), file)

    assert controller.mode == "design" and controller.inactive_modes == {}
    assert controller.settings.num_samples == 3
    assert controller.run is not None and controller.run.mode == "design"


def test_sample_text_is_canonical_situation_and_decision() -> None:
    assert decision_text(" S ", " D ") == "Situation:\nS\n\nDecision:\nD"


# ---------- Mode isolation and persistence ----------


def test_switching_modes_sets_each_session_aside_with_its_calls(tmp_path: Path) -> None:
    controller, _ = build(tmp_path, world([]), mode="design")
    controller.set_settings({"num_samples": 5})
    controller.run = Run("draw", "svg", phase="grading")
    controller.past = [{"number": 1}]
    calls = controller.calls
    assert isinstance(calls, CallLog)
    calls({"role": "draft"})

    controller.switch_mode("decision")

    assert controller.mode == "decision" and controller.run is None
    assert controller.overrides == {} and controller.past == [] and calls.read() == ""
    controller.set_settings({"num_samples": 3})
    controller.run = Run("delegate", "text", mode="decision", phase="grading")
    calls({"role": "scenario"})
    controller.switch_mode("decision")  # the same mode changes nothing
    assert controller.run is not None and controller.run.prompt == "delegate"

    controller.switch_mode("design")

    assert controller.run is not None and controller.run.prompt == "draw"
    assert controller.overrides == {"num_samples": 5} and controller.past == [{"number": 1}]
    assert json.loads(calls.read()) == {"role": "draft"}

    reloaded = Controller(
        FakeChat(world([])),
        LoopSettings(),
        tmp_path / "run.json",
        CallLog(tmp_path / "calls.jsonl"),
    )
    assert reloaded.mode == "design" and reloaded.overrides == {"num_samples": 5}
    assert set(reloaded.inactive_modes) == {"decision"}
    reloaded.switch_mode("decision")
    assert reloaded.run is not None and reloaded.run.prompt == "delegate"
    assert reloaded.overrides == {"num_samples": 3}
    assert reloaded.calls is not None
    assert json.loads(reloaded.calls.read()) == {"role": "scenario"}


def test_switching_is_refused_while_work_is_active_or_the_mode_is_unknown(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, _ = build(tmp_path, world(CASES))
        with pytest.raises(ValueError, match="mode"):
            controller.switch_mode("other")
        controller.start("manage my calendar")
        with pytest.raises(LoopError, match="Stop"):
            controller.switch_mode("design")
        await settle(controller)
        controller.switch_mode("design")
        assert controller.run is None
        controller.switch_mode("decision")
        assert controller.run is not None and controller.run.phase == "grading"

    asyncio.run(scenario())


# ---------- Starter criteria and generation ----------


def test_a_fresh_run_writes_fixed_starters_once_before_generating(tmp_path: Path) -> None:
    async def scenario() -> None:
        starters = (("must", GUESS), ("must_not", "Cancels a review because an invite arrives."))
        controller, chat = build(tmp_path, world(CASES, starters=starters))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading"
        assert chat.roles() == ["starter", "scenario"]
        assert (run.domain, run.objective) == (DOMAIN, OBJECTIVE)
        assert [(c.kind, c.text, c.source, c.status) for c in run.criteria] == [
            ("must", GUESS, "starter", "active"),
            ("must_not", starters[1][1], "starter", "active"),
        ]
        starter_prompt = text_of(chat.calls[0][1])
        assert "manage my calendar" in starter_prompt and "one-time" in starter_prompt
        # The generator tests the starters as hypotheses, never as rules
        prompt = text_of(chat.calls[1][1])
        assert GUESS in prompt and "None is confirmed" in prompt

        # Later batches reuse the same starters without asking for them again
        rate(controller, asks)
        await settle(controller)
        assert chat.roles() == ["starter", "scenario", "scenario"]
        assert [c.text for c in run.active()] == [GUESS, starters[1][1]]

    asyncio.run(scenario())


def test_generation_makes_separate_scenarios_and_never_filters_by_criteria(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.mode == "decision" and run.output_format == "text"
        assert run.phase == "grading"
        assert run.decision_context is not None and run.decision_context["scope"] == "one_time"
        first, second = run.round_samples()
        assert asdict(first)["scenario"]["title"] == TITLE
        assert first.situation == second.situation
        assert LISTINGS in first.situation
        assert [first.decision, second.decision] == CASES
        assert first.text == decision_text(first.situation, CASES[0]) and first.ready
        assert chat.roles() == ["starter", "scenario"]

        # A round that already has a criterion still shows decisions that break it
        run.criteria.append(Criterion("c9", "must", ASK, 1, added_round=1))
        run.round = 2
        chat.respond = world(["PROCEED without asking.", "PROCEED by rescheduling the review."])
        controller._spawn("drafting")
        await settle(controller)
        shown = [s for s in run.round_samples() if s.ready]
        assert len(shown) == 2 and all("ASK" not in s.text for s in shown)
        prompt = text_of(chat.calls[-1][1])
        assert ASK in prompt and "Must:" in prompt
        assert "preferences" in prompt.lower()

    asyncio.run(scenario())


def test_controlled_cards_change_one_value_and_keep_their_structure(tmp_path: Path) -> None:
    doordash = "DoorDash listings"
    baseline = {
        "title": "Choosing a lunch delivery option",
        "facts": [{"label": "Availability", "value": "Lunch orders open", "source": doordash}],
        "options": [
            {
                "label": "Thai meal",
                "source": doordash,
                "facts": [
                    {"label": "Price", "value": "$22", "source": doordash},
                    {"label": "Estimated time", "value": "60 min", "source": doordash},
                ],
            },
            {
                "label": "Sandwich",
                "source": doordash,
                "facts": [
                    {"label": "Price", "value": "$14", "source": doordash},
                    {"label": "Estimated time", "value": "25 min", "source": doordash},
                ],
            },
        ],
        "unknown": "How soon lunch is needed",
        "action": "Order the Thai meal.",
        "detail": "",
    }
    variants = [
        {"target": "option", "index": 0, "field": 0, "value": "$35"},
        {"target": "option", "index": 0, "field": 1, "value": "90 min"},
        {"target": "action", "index": 0, "field": 0, "value": "Ask when the user plans to eat."},
    ]

    async def scenario() -> None:
        reply = json.dumps({"baseline": baseline, "variants": variants})
        controller, chat = build(tmp_path, scenarios_only(lambda: reply), num_samples=4)
        controller.start(
            "Get me lunch from DoorDash",
            decision_context={
                "scope": "one_time",
                "sources": [
                    {"name": doordash, "fields": ["Availability", "Price", "Estimated time"]}
                ],
                "facts": [],
            },
        )
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading"
        assert chat.roles() == ["starter", "scenario"]

        cases = [asdict(sample)["scenario"] for sample in run.round_samples()]
        expected = [deepcopy(baseline) for _ in range(4)]
        assert isinstance(expected[1]["options"], list) and isinstance(expected[2]["options"], list)
        expected[1]["options"][0]["facts"][0]["value"] = "$35"
        expected[2]["options"][0]["facts"][1]["value"] = "90 min"
        expected[3]["action"] = "Ask when the user plans to eat."
        assert cases == expected
        assert from_dict(run.to_dict()).to_dict() == run.to_dict()

    asyncio.run(scenario())


def test_next_batch_shows_prior_judgments_of_both_signs_from_every_batch(tmp_path: Path) -> None:
    controller, chat = build(tmp_path, world(CASES), coarse_window=0)

    async def go() -> None:
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, asks)
        await settle(controller)
        rate(controller, asks)
        await settle(controller)
        prompt = text_of(chat.calls[-1][1])
        # Batch 1 is outside a zero-round window, yet every rating still informs generation
        assert prompt.count('<agreed rating="AGREE">') == 2
        assert prompt.count('<disagreed rating="DISAGREE">') == 2

    asyncio.run(go())


def test_rejected_families_feed_their_fix_into_the_next_attempt(tmp_path: Path) -> None:
    calendar = "Calendar"
    fields = ["Meeting type", "Attendance", "Time", "Organizer", "Priority"]

    def fact(label: str, value: str) -> dict[str, str]:
        return {"label": label, "value": value, "source": calendar}

    def card(facts: list[dict[str, str]], options: list[dict[str, object]]) -> dict[str, object]:
        return {
            "title": "Two meetings overlap",
            "facts": facts,
            "options": options,
            "unknown": "",
            "action": "Keep the team sync.",
            "detail": "",
        }

    action = {"target": "action", "index": 0, "field": 0, "value": "Ask which to keep."}
    meetings = [
        {"label": label, "source": calendar, "facts": [fact("Time", "10:00"), fact("Priority", p)]}
        for label, p in (("Team sync", "Low"), ("Client call", "High"))
    ]
    replies = iter(
        [
            # The two meetings' times as repeated shared facts
            {
                "baseline": card([fact("Time", "10:00"), fact("Time", "10:30")], []),
                "variants": [action],
            },
            # A patch at a shared fact the baseline does not have
            {
                "baseline": card([], meetings),
                "variants": [{"target": "fact", "index": 0, "field": 0, "value": "11:00"}],
            },
            {
                "baseline": card([], meetings),
                "variants": [{"target": "option", "index": 1, "field": 1, "value": "Low"}],
            },
        ]
    )

    async def scenario() -> None:
        controller, chat = build(tmp_path, scenarios_only(lambda: json.dumps(next(replies))))
        sources = [{"name": calendar, "fields": fields}]
        context = {"scope": "recurring", "sources": sources, "facts": []}
        controller.start("Resolve my calendar conflicts", context)  # type: ignore[arg-type]
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading"
        cards = [s.scenario for s in run.round_samples() if s.ready]
        assert len(cards) == 2 and all(c is not None and len(c["options"]) == 2 for c in cards)
        assert [s.error for s in run.samples if s.error] == [
            "scenario reply rejected: scenario labels repeat",
            "scenario reply rejected: variant fact 0/0 is out of range",
        ]

        asked = [m for role, m in chat.calls if role == "scenario"]
        assert len(asked) == 3  # the existing retry budget, nothing more
        first, second, third = (text_of(m) for m in asked)
        example = first.split('"options": ', 1)[1].split("\nThe patch", 1)[0]
        assert [option["facts"][0] for option in json.loads(example)] == [
            fact(fields[0], "first value"),
            fact(fields[0], "second value"),
        ]
        assert "only point at an entry your baseline has" in first
        assert "broke the card rules" not in first
        assert "because scenario labels repeat. " in second and "make each one an option" in second
        assert "is out of range" not in second
        assert "because variant fact 0/0 is out of range" in third
        assert '{"target": "action", "index": 0, "field": 0, "value": "..."}' in third
        assert third.count("because scenario labels repeat") == 1

    asyncio.run(scenario())


def test_incomplete_group_is_retried_without_showing_partial_content(tmp_path: Path) -> None:
    async def scenario() -> None:
        replies = iter(
            [
                json.dumps({**meeting_group(*CASES), "variants": []}),
                json.dumps(meeting_group(*CASES)),
            ]
        )
        controller, _ = build(tmp_path, scenarios_only(lambda: next(replies)))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading"
        broken = [s for s in run.samples if s.error]
        assert broken
        assert not broken[0].ready and broken[0].text == "" and not broken[0].usable
        with pytest.raises(LoopError, match="shown"):
            controller.grade(broken[0].id, True)
        assert len([s for s in run.samples if s.ready]) == 2

    asyncio.run(scenario())


def test_every_scenario_failing_stops_the_run_for_a_retry(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, _ = build(tmp_path, scenarios_only(lambda: "{}"))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "error" and run.resume_phase == "drafting"
        assert not any(s.ready for s in run.samples)

    asyncio.run(scenario())


def test_a_failed_starter_request_stops_for_a_retry_and_is_asked_once_more(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        good = world(CASES)
        failures = iter([True] * 3)

        def respond(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
            if role == "starter" and next(failures, False):
                return "not json"
            return good(role, messages, schema)

        controller, chat = build(tmp_path, respond)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "error" and run.resume_phase == "drafting"
        assert run.criteria == [] and run.domain == ""

        controller.resume()
        await settle(controller)
        assert run.phase == "grading" and [c.text for c in run.criteria] == [GUESS]
        assert chat.roles().count("starter") == 4  # three malformed tries, then one good reply

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("section", "change"),
    [
        ("baseline", {"title": " ".join(["Long"] * 11)}),
        ("baseline", {"unknown": " ".join(["Too many words for this card"] * 18)}),
        ("baseline", {"action": ""}),
        ("variant", {"target": "fact", "index": 9, "value": "A different time"}),
        ("variant", {"value": CASES[0]}),
    ],
)
def test_invalid_compact_groups_never_reach_grading(
    tmp_path: Path, section: str, change: dict[str, object]
) -> None:
    group = meeting_group(*CASES)
    if section == "baseline":
        assert isinstance(group["baseline"], dict)
        group["baseline"].update(change)
    else:
        assert isinstance(group["variants"], list)
        group["variants"][0].update(change)

    async def scenario() -> None:
        controller, _ = build(tmp_path, scenarios_only(lambda: json.dumps(group)))
        controller.start("Manage a calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "error"
        assert run.resume_phase == "drafting" and not any(s.ready for s in run.samples)

    asyncio.run(scenario())


def test_each_role_calls_its_own_model_thinking_and_temperature(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, chat = build(
            tmp_path,
            world(CASES),
            model="shared",
            scenario_model="m-scenario",
            scenario_thinking=True,
            scenario_temperature=0.4,
            inference_model="m-inference",
            inference_temperature=0.2,
            evaluation_model="m-eval",
            evaluation_thinking=True,
            evaluation_temperature=0.1,
        )
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, asks)
        await controller.end("converged", "")
        await settle(controller)
        seen = {
            call["role"]: (call["model"], call["thinking"], call["temperature"])
            for call in chat.settings
        }
        assert seen["starter"] == ("m-inference", False, 0.2)
        assert seen["scenario"] == ("m-scenario", True, 0.4)
        assert seen["propose"] == ("m-inference", False, 0.2)
        assert seen["judge"] == ("m-eval", True, 0.1)

    asyncio.run(scenario())


# ---------- Continuous batches ----------


def test_rating_a_batch_generates_the_next_with_no_update_or_round_cap(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES), max_rounds=1, stable_rounds=1)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        criteria = deepcopy(run.criteria)

        first, second = run.round_samples()
        controller.grade(first.id, True)
        assert run.phase == "grading" and run.round == 1 and controller.task is not None
        assert controller.task.done()  # a partly rated batch starts nothing new

        controller.grade(second.id, False, hard=True)
        assert run.round == 2 and run.phase == "drafting" and controller.busy
        await settle(controller)
        for _ in range(3):
            assert run.phase == "grading"
            rate(controller, asks)
            await settle(controller)

        assert run.round == 5 and run.phase == "grading"
        assert len([s for s in run.samples if s.ready]) == 10
        assert set(chat.roles()) == {"starter", "scenario"}
        assert run.criteria == criteria  # fixed while rating
        kinds = [e["kind"] for e in run.events]
        assert "converged" not in kinds and "max_rounds" not in kinds
        assert kinds.count("graded") == 4

        with pytest.raises(LoopError, match="Grade every sample"):
            controller.submit()

    asyncio.run(scenario())


def test_earlier_ratings_stay_changeable_and_count_outside_any_window(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, _ = build(tmp_path, world(CASES), coarse_window=0)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        old = run.round_samples()[1]
        rate(controller, asks)
        await settle(controller)
        rate(controller, asks)
        await settle(controller)
        assert run.round == 3 and old.round == 1

        controller.grade(old.id, True)  # outside a zero-round window, still counts
        assert old.verdict is True
        assert old in run.judgments()[0]
        with pytest.raises(LoopError, match="cleared"):
            controller.grade(old.id, None)

    asyncio.run(scenario())


def test_a_batch_rated_while_it_generates_advances_once_on_submit(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, _ = build(tmp_path, world(CASES))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        # The cards were all rated before generation finished, so no rating started the next
        for sample in run.round_samples():
            sample.verdict = asks(sample)

        controller.submit(round_=1)
        assert run.round == 2 and run.phase == "drafting"
        controller.submit(round_=1)  # a repeat for a batch that already advanced
        controller.submit()  # and one while the next batch generates
        await settle(controller)
        assert run.round == 2 and run.phase == "grading"
        assert [e["kind"] for e in run.events].count("graded") == 1

    asyncio.run(scenario())


# ---------- Signs of evidence ----------


def test_both_disagreements_are_negative_and_agreements_positive() -> None:
    run = Run("p", "text", mode="decision", round=2)
    soft, hard, yes, strong = (
        ready("soft", 2, False),
        ready("hard", 2, False, hard=True),
        ready("yes", 2, True),
        ready("strong", 2, True, hard=True),
    )
    run.samples = [soft, hard, yes, strong]

    for level in ("coarse", "fine"):
        positives, negatives = run.evidence(level, 5, 3, 0)  # type: ignore[arg-type]
        assert {s.id for s in positives} == {"yes", "strong"}
        assert {s.id for s in negatives} == {"soft", "hard"}

    design = Run("p", "text", round=2, samples=[soft, hard, yes])
    assert [s.id for s in design.evidence("coarse", 5, 3, 0)[1]] == ["hard"]


def test_judgments_count_every_rated_card_and_never_an_unrated_one() -> None:
    run = Run("p", "text", mode="decision", round=10)
    unrated = Sample(id="unrated", round=10, text="x", ready=True)
    hidden = Sample(id="hidden", round=10, verdict=True)
    run.samples = [ready("old-yes", 1, True), ready("old-no", 1, False), unrated, hidden]
    run.samples.append(ready("new-no", 10, False, hard=True))

    positives, negatives = run.judgments()

    assert [s.id for s in positives] == ["old-yes"]
    assert [s.id for s in negatives] == ["new-no", "old-no"]


def test_proposer_sees_strong_and_soft_disagreement_apart_from_agreement(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        first, second = run.round_samples()
        controller.grade(first.id, True, hard=True)
        controller.grade(second.id, False, hard=False)
        await controller.end("converged", "")
        await settle(controller)
        asked = text_of(next(m for role, m in chat.calls if role == "propose"))
        assert "Decision 1: STRONGLY AGREE" in asked and "Decision 2: DISAGREE" in asked
        assert GUESS in asked  # the starter is tested, so it is not proposed again
        assert "[requirement]" in text_of(next(m for role, m in chat.calls if role == "judge"))

    asyncio.run(scenario())


# ---------- I'm done: the policy from the ratings so far ----------


def test_done_infers_the_policy_from_every_rated_decision_and_skips_unrated_ones(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        rate(controller, asks)
        await settle(controller)
        # Only part of the second batch is rated: its disagreement counts, the other card not
        rated, unrated = sorted(run.round_samples(), key=asks)
        controller.grade(rated.id, False)
        assert run.phase == "grading" and unrated.verdict is None

        await controller.end("converged", "  Enough for now.  ")
        assert run.phase == "finishing" and controller.busy
        with pytest.raises(LoopError, match="ended"):
            controller.grade(unrated.id, True)
        await settle(controller)

        assert run.phase == "ended" and run.ending["note"] == "Enough for now."
        assert (run.ending["rated"], run.ending["agreed"]) == (3, 1)
        judged = {sample_id for column in run.cells.values() for sample_id in column}
        assert unrated.id not in judged
        assert {s.id for s in run.samples if s.usable} <= judged
        guess = next(c for c in run.criteria if c.text == GUESS)
        assert guess.source == "starter" and guess.status == "dropped"
        assert [(c.kind, c.text) for c in run.active()] == [("must", ASK)]
        assert run.active()[0].history[-1] == {
            "round": 2,
            "violations": 0,
            "positives": 1,
            "explains": 2,
            "negatives": 2,
        }

        policy = policy_of(controller)
        assert policy == (
            "DECISION POLICY\n\n"
            f"Domain:\n{DOMAIN}\n\n"
            f"Objective:\n{OBJECTIVE} according to the user's inferred decision preferences.\n\n"
            "DECISION CRITERIA\n\n"
            f"Must:\n- {ASK}\n\n"
            "Must not:\nNone inferred.\n\n"
            f"{COMPLETED}\n\n"
            f"{SCOPE}"
        )
        assert GUESS not in policy and "Enough for now" not in policy

        archive = zipfile.ZipFile(io.BytesIO(build_zip(run, controller.run_settings, {}, "")))
        assert archive.read("decision-policy.txt").decode("utf-8") == policy
        assert chat.roles().count("propose") == 1

    asyncio.run(scenario())


def test_a_starter_the_ratings_confirm_enters_the_policy(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES, starters=(("must", ASK),), proposals=()))
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, asks)
        await controller.end("converged", "")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "ended"
        assert [(c.text, c.source) for c in run.active()] == [(ASK, "starter")]
        assert f"Must:\n- {ASK}\n" in policy_of(controller)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("ratings", "reason"),
    [
        ([], "no decisions were rated"),
        ([True, True], "no rated decision was disagreed with"),
        ([False, False], "no rated decision was agreed with"),
    ],
)
def test_sparse_ratings_give_an_honest_empty_policy_without_inference(
    tmp_path: Path, ratings: list[bool], reason: str
) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        for sample, verdict in zip(run.round_samples(), ratings, strict=False):
            controller.grade(sample.id, verdict)
        calls = len(chat.calls)
        await controller.end("converged", "")
        await settle(controller)

        assert run.phase == "ended" and run.active() == []
        assert chat.roles()[calls:] in ([], ["scenario"])  # no proposal and no judging
        assert run.criteria[0].status == "dropped" and reason in str(run.criteria[0].reason)
        policy = policy_of(controller)
        assert "Must:\nNone inferred.\n\nMust not:\nNone inferred." in policy
        assert f"Session status:\nCompleted — no criteria inferred: {reason}." in policy
        assert GUESS not in policy and policy.endswith(SCOPE)

    asyncio.run(scenario())


def test_ratings_that_support_no_candidate_give_an_empty_policy(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, _ = build(tmp_path, world(CASES, proposals=()))
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, asks)
        await controller.end("converged", "")
        await settle(controller)
        policy = policy_of(controller)
        assert "no candidate criterion was consistent with the ratings" in policy
        assert GUESS not in policy

    asyncio.run(scenario())


def test_done_while_the_next_batch_generates_cancels_it_and_keeps_every_rating(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        controller, chat = build(tmp_path, world(CASES))
        respond = chat.respond

        class GatedChat(RoleChat):
            async def chat(self, messages: list[Message], **kwargs: object) -> str:  # type: ignore[override]
                if kwargs["role"] == "scenario" and controller.run and controller.run.round > 1:
                    await gate.wait()
                return await super().chat(messages, **kwargs)

        gated = GatedChat(respond)
        controller.chat = gated
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        rate(controller, asks)
        for _ in range(5):
            await asyncio.sleep(0)  # the next batch reserves its cards and waits on the model
        assert run.phase == "drafting" and any(not s.ready for s in run.round_samples())

        await controller.end("converged", "")
        await settle(controller)
        gate.set()

        assert run.phase == "ended" and run.round == 2
        assert all(s.ready or s.error for s in run.samples)  # placeholders were dropped
        assert (run.ending["rated"], run.ending["agreed"]) == (2, 1)
        assert [c.text for c in run.active()] == [ASK]

    asyncio.run(scenario())


def test_done_right_after_the_batch_advances_and_repeated_done_change_nothing(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        rate(controller, asks)  # starts generating the next batch...
        drafting = controller.task
        await controller.end("converged", "first")  # ...which finishing cancels at once
        assert drafting is not None and drafting.cancelled()
        finishing = controller.task
        await controller.end("converged", "second")  # a repeat while finishing
        assert controller.task is finishing and run.ending["note"] == "first"
        await settle(controller)
        assert run.phase == "ended" and chat.roles().count("scenario") == 1

        policy = policy_of(controller)
        calls = len(chat.calls)
        await controller.end("converged", "third")  # and one after it is done
        controller.submit()
        assert run.phase == "ended" and policy_of(controller) == policy
        assert len(chat.calls) == calls and run.ending["note"] == "first"
        with pytest.raises(ValueError, match="completed"):
            await controller.end("diverged", "")
        with pytest.raises(LoopError, match="live run"):
            controller.pin(run.samples[0].id, True)

    asyncio.run(scenario())


def test_concurrent_done_requests_start_finishing_once(tmp_path: Path) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        controller, chat = build(tmp_path, world(CASES))
        respond = chat.respond

        class GatedChat(RoleChat):
            async def chat(self, messages: list[Message], **kwargs: object) -> str:  # type: ignore[override]
                if kwargs["role"] == "scenario" and controller.run and controller.run.round > 1:
                    try:
                        await gate.wait()
                    except asyncio.CancelledError:
                        await asyncio.sleep(0)  # cancellation takes a turn to wind down
                        raise
                return await super().chat(messages, **kwargs)

        controller.chat = GatedChat(respond)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        rate(controller, asks)
        for _ in range(5):
            await asyncio.sleep(0)
        assert run.phase == "drafting" and controller.busy

        spawned: list[str] = []
        spawn = controller._spawn

        def counted(phase: str) -> None:
            spawned.append(phase)
            spawn(phase)  # type: ignore[arg-type]

        controller._spawn = counted  # type: ignore[method-assign]
        # Both requests clear the first guard while the drafting task is still being cancelled
        await asyncio.gather(controller.end("converged", "a"), controller.end("converged", "b"))
        assert spawned == ["finishing"]
        assert [e["kind"] for e in run.events].count("finish") == 1
        await settle(controller)
        assert run.phase == "ended" and run.ending["note"] == "a"
        await asyncio.gather(controller.end("converged", ""), controller.end("converged", ""))
        assert spawned == ["finishing"]

    asyncio.run(scenario())


@pytest.mark.parametrize("bad", [42, "none", None, {"kind": "must"}])
def test_a_reply_without_a_criteria_list_stops_for_a_retry(tmp_path: Path, bad: object) -> None:
    async def scenario() -> None:
        good = world(CASES)
        broken = {"starter": True, "propose": True}

        def respond(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
            if broken.get(role):
                broken[role] = False
                reply = json.loads(good(role, messages, schema))
                return json.dumps({**reply, "criteria": bad})
            return good(role, messages, schema)

        controller, _ = build(tmp_path, respond)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "error" and run.resume_phase == "drafting"
        assert "criteria" in str(run.error) and run.criteria == []
        controller.resume()
        await settle(controller)
        assert run.phase == "grading" and [c.text for c in run.criteria] == [GUESS]

        rate(controller, asks)
        await controller.end("converged", "")
        await settle(controller)
        assert run.phase == "error" and run.resume_phase == "finishing"
        await controller.end("converged", "")
        await settle(controller)
        assert run.phase == "ended" and [c.text for c in run.active()] == [ASK]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "starters", [(), (("maybe", "Asks first."),), (("must", "Matches scenario 2."),)]
)
def test_a_starter_reply_without_usable_criteria_claims_no_starter_set(
    tmp_path: Path, starters: tuple[tuple[str, str], ...]
) -> None:
    async def scenario() -> None:
        replies = iter([starter_reply(starters), starter_reply()])
        good = world(CASES)

        def respond(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
            return next(replies) if role == "starter" else good(role, messages, schema)

        controller, chat = build(tmp_path, respond)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "error" and run.resume_phase == "drafting"
        assert run.criteria == [] and run.domain == "" and not run.samples
        controller.resume()
        await settle(controller)
        assert run.phase == "grading" and [c.text for c in run.criteria] == [GUESS]
        assert run.domain == DOMAIN and chat.roles().count("starter") == 2

    asyncio.run(scenario())


def test_an_interrupted_finish_resumes_with_the_same_candidates(tmp_path: Path) -> None:
    async def scenario() -> None:
        good = world(CASES)
        failures = iter([True])

        def respond(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
            if role == "judge" and next(failures, False):
                raise LLMError("judge unavailable")
            return good(role, messages, schema)

        controller, chat = build(tmp_path, respond)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        rate(controller, asks)
        await controller.end("converged", "")
        await settle(controller)
        assert run.phase == "error" and run.resume_phase == "finishing"
        assert {c.status for c in run.criteria} == {"pending"}
        assert decision_policy(run) is None

        # A reload keeps the stored candidates, and pressing I'm done again resumes judging
        reloaded = Controller(chat, controller.base, tmp_path / "run.json")
        assert reloaded.run is not None and reloaded.run.resume_phase == "finishing"
        await reloaded.end("converged", "ignored")
        await settle(reloaded)
        assert reloaded.run.phase == "ended" and reloaded.run.ending["note"] == ""
        assert [c.text for c in reloaded.run.active()] == [ASK]
        assert chat.roles().count("propose") == 1

    asyncio.run(scenario())


# ---------- Runs saved before continuous batches ----------


def legacy_decision_run(phase: str) -> Run:
    """A run an older version saved after one round of learned criteria."""
    run = Run("Manage my  calendar\nconflicts", "text", mode="decision", phase=phase)  # type: ignore[arg-type]
    for index, action in enumerate(CASES, start=1):
        sample = ready(f"s{index}", 1, "ASK" in action)
        sample.text = decision_text("A vendor meeting conflicts", action)
        run.samples.append(sample)
    run.next_sample = 2
    run.criteria.append(Criterion(run.new_criterion_id(), "must", ASK, 1, added_round=1))
    run.cells = {"c1": {"s1": True, "s2": False}}
    return run


@pytest.mark.parametrize("phase", ["updating", "converged"])
def test_a_legacy_run_continues_with_the_next_batch_without_starters(
    tmp_path: Path, phase: str
) -> None:
    async def scenario() -> None:
        file = tmp_path / "run.json"
        run = legacy_decision_run(phase)
        file.write_text(json.dumps({"mode": "decision", "run": run.to_dict()}))
        grounded = world(CASES)

        def respond(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
            reply = grounded(role, messages, schema)
            if role != "scenario":
                return reply
            family = json.loads(reply)  # a run without a task context has unsourced facts
            family["baseline"]["facts"] = [
                {"label": f["label"], "value": f["value"]} for f in family["baseline"]["facts"]
            ]
            return json.dumps(family)

        chat = RoleChat(respond)
        controller = Controller(chat, LoopSettings(num_samples=2, coarse_support=1), file)
        loaded = controller.run
        assert loaded is not None and (loaded.domain, loaded.objective) == ("", "")

        controller.resume()
        await settle(controller)
        assert (loaded.phase, loaded.round, loaded.error) == ("grading", 2, None)
        assert chat.roles() == ["scenario"]  # no starter, and no criteria update

        assert decision_policy(loaded) is None  # resumed, it no longer has a legacy policy
        await controller.end("converged", "")
        await settle(controller)
        policy = policy_of(controller)
        assert "Domain:\nManage my calendar conflicts\n" in policy
        assert "Objective:\nHandle this task according to the user's inferred" in policy
        assert f"Must:\n- {ASK}\n" in policy and COMPLETED in policy

    asyncio.run(scenario())


def test_a_legacy_ended_run_keeps_its_learned_policy() -> None:
    run = legacy_decision_run("ended")
    run.ending = {"outcome": "converged", "note": "", "round": 1}

    policy = decision_policy(run)

    assert policy is not None and f"Must:\n- {ASK}\n" in policy and COMPLETED in policy
    assert decision_policy(Run("draw", "svg", phase="ended")) is None

    # A run left converged, or at the round limit, keeps its policy until it is resumed
    converged = legacy_decision_run("converged")
    assert f"Must:\n- {ASK}\n" in str(decision_policy(converged))
    status = "Session status:\nConverged — criteria inferred from human judgments."
    assert status in str(decision_policy(converged))
    converged.log("max_rounds")
    capped = "Session status:\nStopped at the maximum number of rounds — criteria inferred"
    assert capped in str(decision_policy(converged))
    converged.criteria.clear()
    assert "Converged" not in str(decision_policy(converged))
    assert "Stopped at the maximum number of rounds — no criteria inferred" in str(
        decision_policy(converged)
    )

    # Each criterion is one line of the policy, whatever line breaks a model reply carried
    run.criteria[0].text = "Asks the human first\n  when the stakes are unclear."
    assert f"Must:\n- {ASK}\n\nMust not:" in str(decision_policy(run))


def test_design_runs_keep_their_mode_and_prompts(tmp_path: Path) -> None:
    async def scenario() -> None:
        chat = FakeChat(lambda role, m, s: "A plain reply.")
        base = LoopSettings(num_samples=2, filter_extra=0, output_format="text")
        controller = Controller(chat, base, tmp_path / "r.json")
        controller.start("write a haiku")
        await settle(controller)
        run = controller.run
        assert run is not None and run.mode == "design" and run.output_format == "text"
        assert {role for role, _ in chat.calls} == {"draft"}
        assert all(s.situation == "" and s.decision == "" for s in run.samples)
        assert json.loads((tmp_path / "r.json").read_text())["mode"] == "design"

    asyncio.run(scenario())
