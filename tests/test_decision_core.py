"""
Tests the Decision Loop core: old saves, mode isolation, generation, evidence, roles and completion
"""

import asyncio
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from evalloop.config import LoopSettings
from evalloop.llm import CallLog, Message
from evalloop.loop import Controller, LoopError
from evalloop.state import Criterion, Run, Sample, decision_text, from_dict
from tests.conftest import FakeChat, Responder, judged_samples, text_of

ASK = "Asks the human first when the stakes are unclear."
TITLE = "A meeting conflicts with a review"
CASES = ["ASK the human which meeting to keep.", "PROCEED by declining the vendor invite."]
LISTINGS = "Requested service or public listings"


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


def world(cases: list[str]) -> Responder:
    """Generate paired actions. The scripted judge checks which proposed actions ask first."""
    queue = iter(cases)

    def respond(role: str, messages: list[Message], schema: dict[str, object] | None) -> str:
        if role == "scenario":
            return json.dumps(meeting_group(next(queue), next(queue)))
        if role == "propose":
            return json.dumps({"criteria": [{"kind": "must", "text": ASK}]})
        assert schema is not None
        shown = judged_samples(messages)
        properties: dict[str, dict[str, object]] = schema["properties"]  # type: ignore[assignment]
        return json.dumps(
            {
                sample_id: {key: "ASK" in shown[sample_id] for key in inner["properties"]}  # type: ignore[call-overload]
                for sample_id, inner in properties.items()
            }
        )

    return respond


def build(
    tmp_path: Path, respond: Responder, mode: str = "decision", **settings: object
) -> tuple[Controller, RoleChat]:
    chat = RoleChat(respond)
    values: dict[str, object] = {"num_samples": 2, "max_rounds": 4, "coarse_support": 1}
    base = LoopSettings(**{**values, **settings})  # type: ignore[arg-type]
    controller = Controller(chat, base, tmp_path / "run.json", CallLog(tmp_path / "calls.jsonl"))
    controller.switch_mode(mode)
    return controller, chat


async def settle(controller: Controller) -> None:
    if controller.task is not None:
        await controller.task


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


# ---------- Generation and roles ----------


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
        assert [role for role, _ in chat.calls] == ["scenario"]

        # A round that already has a criterion still shows decisions that break it
        run.criteria.append(Criterion("c1", "must", ASK, 1, added_round=1))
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
        controller, chat = build(tmp_path, lambda role, m, s: reply, num_samples=4)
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
        assert [role for role, _ in chat.calls] == ["scenario"]

        cases = [asdict(sample)["scenario"] for sample in run.round_samples()]
        expected = [deepcopy(baseline) for _ in range(4)]
        assert isinstance(expected[1]["options"], list) and isinstance(expected[2]["options"], list)
        expected[1]["options"][0]["facts"][0]["value"] = "$35"
        expected[2]["options"][0]["facts"][1]["value"] = "90 min"
        expected[3]["action"] = "Ask when the user plans to eat."
        assert cases == expected
        assert from_dict(run.to_dict()).to_dict() == run.to_dict()

    asyncio.run(scenario())


def test_next_round_shows_bounded_prior_judgments_of_both_signs(tmp_path: Path) -> None:
    controller, chat = build(tmp_path, world(CASES * 5))

    async def go() -> None:
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, lambda s: "ASK" in s.text)
        controller.submit()
        await settle(controller)
        prompt = text_of(chat.calls[-1][1])
        assert "ASK the human which meeting" in prompt
        assert '<agreed rating="AGREE">' in prompt
        assert '<disagreed rating="DISAGREE">' in prompt

    asyncio.run(go())


def test_incomplete_group_is_retried_without_showing_partial_content(tmp_path: Path) -> None:
    async def scenario() -> None:
        replies = iter(
            [
                json.dumps({**meeting_group(*CASES), "variants": []}),
                json.dumps(meeting_group(*CASES)),
            ]
        )
        controller, _ = build(tmp_path, lambda role, m, s: next(replies))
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
        controller, _ = build(tmp_path, lambda role, m, s: "{}")
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "error" and run.resume_phase == "drafting"
        assert not any(s.ready for s in run.samples)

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
        controller, _ = build(tmp_path, lambda role, m, s: json.dumps(group))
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
            max_rounds=1,
        )
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, lambda s: "ASK" in s.text)
        controller.submit()
        await settle(controller)
        seen = {
            call["role"]: (call["model"], call["thinking"], call["temperature"])
            for call in chat.settings
        }
        assert seen["scenario"] == ("m-scenario", True, 0.4)
        assert seen["propose"] == ("m-inference", False, 0.2)
        assert seen["judge"] == ("m-eval", True, 0.1)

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


def test_decision_windows_are_symmetric_and_pins_never_expire() -> None:
    run = Run("p", "text", mode="decision", round=10)
    run.samples = [
        ready("old-yes", 1, True),
        ready("old-no", 1, False),
        ready("pin-yes", 1, True, pinned=True),
        ready("pin-no", 1, False, pinned=True),
        ready("new-yes", 9, True),
        ready("new-no", 9, False),
    ]

    positives, negatives = run.evidence("coarse", 2, 0, 0)

    assert {s.id for s in positives} == {"pin-yes", "new-yes"}
    assert {s.id for s in negatives} == {"pin-no", "new-no"}


def test_proposer_sees_strong_and_soft_disagreement_apart_from_agreement(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES), min_positives=1, max_rounds=1)
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        first, second = run.round_samples()
        controller.grade(first.id, True, hard=True)
        controller.grade(second.id, False, hard=False)
        controller.submit()
        await settle(controller)
        asked = text_of(next(m for role, m in chat.calls if role == "propose"))
        assert "Decision 1: STRONGLY AGREE" in asked and "Decision 2: DISAGREE" in asked
        assert "[requirement]" in text_of(next(m for role, m in chat.calls if role == "judge"))

    asyncio.run(scenario())


# ---------- Admission, retraction and completion ----------


def test_criterion_is_admitted_from_a_soft_no_then_retracted_when_contradicted(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES + [CASES[1], CASES[0]] + CASES * 2))
        controller.start("manage my calendar")
        await settle(controller)
        run = controller.run
        assert run is not None
        rate(controller, lambda s: "ASK" in s.text)
        controller.submit()
        await settle(controller)
        assert [c.text for c in run.active()] == [ASK]
        assert run.active()[0].level == "coarse" and run.round == 2
        assert any(e["kind"] == "added" for e in run.events)

        rate(controller, lambda s: True)  # the person accepts a decision that did not ask
        controller.submit()
        await settle(controller)
        assert run.active() == []
        assert run.criteria[0].status == "removed" and run.criteria[0].broken
        assert any(e["kind"] == "removed" for e in run.events)
        assert len([c for c in run.criteria if c.text == ASK]) == 1  # the ban keeps it out

    asyncio.run(scenario())


def test_all_agreement_never_converges_on_an_empty_policy(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, _ = build(tmp_path, world(CASES * 3), stable_rounds=1, max_rounds=2)
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, lambda s: True)
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading" and run.round == 2

        rate(controller, lambda s: True)
        controller.submit()
        await settle(controller)
        assert run.phase == "converged" and run.active() == []
        kinds = [e["kind"] for e in run.events]
        assert "max_rounds" in kinds and "converged" not in kinds

    asyncio.run(scenario())


def test_natural_convergence_needs_active_criteria_and_a_quiet_round(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, _ = build(tmp_path, world(CASES * 3), stable_rounds=1)
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, lambda s: "ASK" in s.text)
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading" and run.active()

        rate(controller, lambda s: "ASK" in s.text)
        controller.submit()
        await settle(controller)
        kinds = [e["kind"] for e in run.events]
        assert run.phase == "converged" and "converged" in kinds and "max_rounds" not in kinds

    asyncio.run(scenario())


def test_manual_completion_records_the_note_without_an_llm_call(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller, chat = build(tmp_path, world(CASES * 3))
        controller.start("manage my calendar")
        await settle(controller)
        rate(controller, lambda s: "ASK" in s.text)
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None
        calls, active = len(chat.calls), [c.id for c in run.active()]

        with pytest.raises(ValueError, match="completed"):
            await controller.end("diverged", "")
        await controller.end("converged", "  Enough for now.  ")

        assert len(chat.calls) == calls
        assert run.phase == "ended" and [c.id for c in run.active()] == active
        assert run.ending["note"] == "Enough for now." and run.ending["outcome"] == "converged"
        assert controller.run is run and controller.past == []
        with pytest.raises(LoopError, match="ended"):
            await controller.end("converged", "")

    asyncio.run(scenario())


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
