"""
Tests a run end to end over the toy color model: draft, grade, update, convergence and resume
"""

import asyncio
import json
from collections.abc import Callable
from itertools import cycle

import pytest

from evalfinity.llm import LLMError
from evalfinity.loop import Controller, LoopError
from evalfinity.state import Criterion
from tests.conftest import BLUE, RED, FakeChat, color_world, text_of


async def settle(controller: Controller) -> None:
    """Wait for the background task to finish."""
    while controller.busy:
        await asyncio.sleep(0.01)


def grade_by_color(controller: Controller) -> None:
    """The simulated human accepts blue and gives red a hard no."""
    run = controller.run
    assert run is not None
    for sample in run.round_samples():
        if sample.ready:
            blue = 'fill="red"' not in sample.text
            controller.grade(sample.id, blue, hard=not blue)


def test_round_trip_converges_on_the_hidden_rule(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller(probe=False)
        controller.start("draw a square")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading"
        assert len(run.round_samples()) == 4

        grade_by_color(controller)
        controller.submit()
        await settle(controller)
        assert [c.label for c in run.active()] == ["Must not: red fill"]
        assert (run.round, run.phase, run.stable, run.unexplained) == (2, "grading", 0, [])
        shown = [s for s in run.round_samples() if s.ready]
        assert len(shown) == 4 and all("blue" in s.text for s in shown)
        assert all(s.filtered for s in run.round_samples() if "red" in s.text)

        for _ in range(2):
            grade_by_color(controller)
            controller.submit()
            await settle(controller)
        assert (run.phase, run.stable) == ("converged", 2)
        criterion = run.active()[0]
        assert set(run.cells[criterion.id]) == {s.id for s in run.samples}
        assert criterion.history[-1]["violations"] == 0

    asyncio.run(scenario())


def test_accepting_a_broken_criterion_removes_it(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    def stubborn(role: str, messages: list, schema: dict | None) -> str:
        if role == "draft":
            return RED
        return color_world(role, messages, schema)

    async def scenario() -> None:
        controller, chat = make_controller(coarse_window=0)
        controller.start("draw")
        await settle(controller)
        grade_by_color(controller)
        chat.respond = stubborn
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None and len(run.active()) == 1

        for sample in run.round_samples():
            if sample.ready:
                controller.grade(sample.id, True)
        controller.submit()
        await settle(controller)
        assert run.active() == []
        assert [c.status for c in run.criteria] == ["removed"]

    asyncio.run(scenario())


def test_failed_judge_resumes_with_the_same_candidates(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    broken = {"on": False}

    def flaky(role: str, messages: list, schema: dict | None) -> str:
        if role == "judge" and broken["on"]:
            raise LLMError("judge call failed")
        return color_world(role, messages, schema)

    async def scenario() -> None:
        controller, chat = make_controller(flaky)
        controller.start("draw")
        await settle(controller)
        grade_by_color(controller)
        broken["on"] = True
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None
        assert (run.phase, run.resume_phase) == ("error", "updating")
        assert [c.status for c in run.criteria] == ["pending"]

        broken["on"] = False
        controller.resume()
        await settle(controller)
        assert [c.label for c in run.active()] == ["Must not: red fill"]
        assert sum(1 for role, _ in chat.calls if role == "propose") == 1

    asyncio.run(scenario())


def test_resume_keeps_earlier_changes_in_the_same_update(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    green = BLUE.replace('fill="blue"', 'fill="green"')
    drafts = cycle([RED, BLUE, green, BLUE])
    fail_fine = True

    def respond(role: str, messages: list, schema: dict | None) -> str:
        if role == "draft":
            return next(drafts)
        if role == "propose" and "Here the outputs are close variants" in text_of(messages):
            if fail_fine:
                raise LLMError("fine proposal failed")
            return '{"criteria": []}'
        return color_world(role, messages, schema)

    async def scenario() -> None:
        nonlocal fail_fine
        controller, chat = make_controller(respond, coarse_support=1)
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        run.stable = run.stable_fine = 1
        for sample in run.round_samples():
            controller.grade(sample.id, sample.text == BLUE, hard=sample.text == RED)
        controller.submit()
        await settle(controller)
        assert (run.phase, run.resume_phase) == ("error", "updating")
        assert [c.label for c in run.active("coarse")] == ["Must not: red fill"]

        fail_fine = False
        resumed = Controller(chat, controller.base, controller.run_file)
        resumed.resume()
        await settle(resumed)
        assert resumed.run is not None
        assert (resumed.run.phase, resumed.run.round, resumed.run.stable) == ("grading", 2, 0)

    asyncio.run(scenario())


def must_world(role: str, messages: list, schema: dict | None) -> str:
    """Drafts follow "Must: blue fill" when asked and alternate colors otherwise."""
    if role == "draft" and "Must: blue fill" in text_of(messages):
        return BLUE
    if role == "propose":
        return '{"criteria": [{"kind": "must", "text": "blue fill"}]}'
    if role == "judge":
        return (
            color_world(role, messages, schema)
            .replace("true", "T")
            .replace("false", "true")
            .replace("T", "false")
        )
    return color_world(role, messages, schema)


def test_probe_removes_a_criterion_the_human_does_not_hold(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller(must_world)
        controller.start("draw")
        await settle(controller)
        grade_by_color(controller)
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None
        assert [c.label for c in run.active()] == ["Must: blue fill"]
        probe = next(s for s in run.round_samples() if s.probe)
        assert probe.ready and "red" in probe.text

        for sample in run.round_samples():
            if sample.ready:
                controller.grade(sample.id, True)
        controller.submit()
        await settle(controller)
        assert run.active() == []
        assert run.criteria[0].status == "removed"

    asyncio.run(scenario())


def test_dropped_for_low_support_may_return_but_broken_may_not(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller(coarse_support=3, max_rounds=2)
        controller.start("draw")
        await settle(controller)
        grade_by_color(controller)
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None
        assert [(c.status, c.reason) for c in run.criteria] == [
            ("dropped", "explains 2 of 2 rejections")
        ]
        assert not run.criteria[0].broken

    asyncio.run(scenario())


def test_earlier_verdicts_flip_inside_the_window_only(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller(coarse_window=0, probe=False)
        controller.start("draw")
        await settle(controller)
        grade_by_color(controller)
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None and run.round == 2
        old = run.round_samples(1)[0]
        with pytest.raises(LoopError, match="outside the window"):
            controller.grade(old.id, not old.verdict)
        controller.set_settings({"coarse_window": 1})
        controller.grade(old.id, not old.verdict)
        assert any(e["kind"] == "regraded" for e in run.events)
        with pytest.raises(LoopError, match="cannot|not cleared"):
            controller.grade(old.id, None)

    asyncio.run(scenario())


def test_submit_requires_every_verdict(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller()
        controller.start("draw")
        await settle(controller)
        with pytest.raises(LoopError):
            controller.submit()

    asyncio.run(scenario())


def test_proposal_an_accepted_sample_breaks_is_dropped(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller()
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        for sample in run.round_samples():
            controller.grade(sample.id, 'fill="red"' in sample.text)
        controller.submit()
        await settle(controller)
        assert [(c.status, c.reason) for c in run.criteria] == [
            ("dropped", "an accepted sample breaks it")
        ]

    asyncio.run(scenario())


def test_stop_and_resume_drafting(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller()
        completed = asyncio.Event()
        blocked = asyncio.Event()
        original = chat.respond

        async def slow(*args: object, **kwargs: object) -> str:
            if completed.is_set():
                await blocked.wait()
            reply = await FakeChat.chat(chat, *args, **kwargs)  # type: ignore[arg-type]
            completed.set()
            return reply

        chat.chat = slow  # type: ignore[method-assign]
        controller.start("draw")
        await asyncio.wait_for(completed.wait(), timeout=2)
        await controller.stop()
        run = controller.run
        assert run is not None
        assert (run.phase, run.resume_phase) == ("stopped", "drafting")
        ids = [s.id for s in run.round_samples()]
        [first] = [s for s in run.round_samples() if s.text]
        assert len(ids) == 4

        resumed_chat = FakeChat(original)
        resumed = Controller(resumed_chat, controller.base, controller.run_file)
        resumed.resume()
        await settle(resumed)
        assert resumed.run is not None and resumed.run.phase == "grading"
        samples = resumed.run.round_samples()
        assert [s.id for s in samples] == ids
        assert [s.text for s in samples if s.id == first.id] == [first.text]
        assert all(s.ready and s.text for s in samples)
        assert [role for role, _ in resumed_chat.calls] == ["draft"] * 3

    asyncio.run(scenario())


def test_stop_before_phase_starts_records_which_work_to_resume(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller()
        controller.start("draw")
        run = controller.run
        assert run is not None
        await controller.stop()
        assert (run.phase, run.resume_phase) == ("stopped", "drafting")
        assert chat.calls == []

        controller.resume()
        await settle(controller)
        grade_by_color(controller)
        controller.submit()
        assert run.phase == "updating"
        await controller.stop()
        assert (run.phase, run.resume_phase) == ("stopped", "updating")
        assert all(s.usable for s in run.round_samples())

    asyncio.run(scenario())


def test_output_format_changes_only_for_a_new_run(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    def respond(role: str, messages: list, schema: dict | None) -> str:
        if role == "draft" and "standalone SVG" not in text_of(messages):
            return "Plain text output"
        return color_world(role, messages, schema)

    async def scenario() -> None:
        controller, _ = make_controller(respond, probe=False)
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        grade_by_color(controller)
        controller.set_settings({"output_format": "text"})
        controller.submit()
        await settle(controller)
        assert run.phase == "grading" and run.round == 2
        assert controller.run_settings.output_format == "svg"
        assert all(s.text.startswith("<svg") for s in run.round_samples() if s.ready)

        controller.start("write")
        await settle(controller)
        assert controller.run is not None and controller.run.phase == "grading"
        assert controller.run_settings.output_format == "text"
        assert {s.text for s in controller.run.round_samples()} == {"Plain text output"}

    asyncio.run(scenario())


def test_saved_run_reloads_with_interrupted_work_stopped(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller()
        controller.start("draw")
        await settle(controller)
        assert controller.run is not None
        controller.run.phase = "updating"
        controller.save()
        again = Controller(chat, controller.base, controller.run_file)
        assert again.run is not None
        assert (again.run.phase, again.run.resume_phase) == ("stopped", "updating")
        assert len(again.run.samples) == 4

    asyncio.run(scenario())


def test_failed_drafts_are_kept_out_of_grading(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller(lambda role, messages, schema: "no svg here")
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        assert run.phase == "error"
        assert run.resume_phase == "drafting"
        assert all(s.error for s in run.samples)

    asyncio.run(scenario())


def test_settings_validate_and_reset(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    controller, _ = make_controller()
    controller.set_settings({"tolerance": "0.25", "thinking": "true"})
    assert controller.settings.tolerance == 0.25 and controller.settings.thinking is True
    with pytest.raises(ValueError):
        controller.set_settings({"num_samples": 0})
    controller.set_settings({"tolerance": None})
    assert controller.settings.tolerance == controller.base.tolerance
    controller.reset_settings()
    assert controller.overrides == {}


def test_failed_proposal_stops_the_update_for_resume(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    def flaky(role: str, messages: list, schema: dict | None) -> str:
        if role == "propose":
            raise LLMError("propose call failed: Error code: 502")
        return color_world(role, messages, schema)

    async def scenario() -> None:
        controller, chat = make_controller(flaky)
        controller.start("draw")
        await settle(controller)
        grade_by_color(controller)
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None
        assert (run.phase, run.resume_phase, run.round) == ("error", "updating", 1)
        assert run.criteria == []

        chat.respond = color_world
        controller.resume()
        await settle(controller)
        assert [c.label for c in run.active()] == ["Must not: red fill"]

    asyncio.run(scenario())


def test_pins_outlive_the_window_and_hard_yes_guides_the_drafter(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller(coarse_window=0, probe=False)
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        best = next(s for s in run.round_samples() if "blue" in s.text)
        worst = next(s for s in run.round_samples() if "red" in s.text)
        grade_by_color(controller)
        controller.grade(best.id, True, hard=True)
        controller.pin(worst.id, True)
        controller.submit()
        await settle(controller)

        assert run.round == 2
        coarse_pos, coarse_neg = run.evidence("coarse", 0, 0, 0)
        assert worst.id in {s.id for s in coarse_neg} and best.id not in {s.id for s in coarse_pos}
        drafts = [text_of(m) for role, m in chat.calls if role == "draft"][-4:]
        assert all(best.text in d and worst.text not in d for d in drafts)
        with pytest.raises(LoopError, match="outside the window"):
            plain = next(s for s in run.round_samples(1) if not s.pinned)
            controller.grade(plain.id, True)
        controller.grade(worst.id, False)
        assert not worst.hard and worst.pinned

    asyncio.run(scenario())


def nitpick_world(role: str, messages: list, schema: dict | None) -> str:
    """Every draft is blue, half with a thin outline, and the proposer names the outline."""
    if role == "draft":
        nitpick_world.count += 1  # type: ignore[attr-defined]
        thin = nitpick_world.count % 2  # type: ignore[attr-defined]
        return BLUE.replace("<rect", '<rect stroke-width="1"' if thin else "<rect")
    if role == "propose":
        return '{"criteria": [{"kind": "must_not", "text": "a thin outline"}]}'
    properties: dict = schema["properties"]  # type: ignore[index]
    reply = {}
    for sample_id, inner in properties.items():
        texts = [str(p.get("text", "")) for p in messages[0]["content"]]
        start = texts.index(f"\n{sample_id}:")
        thin = 'stroke-width="1"' in texts[start + 1]
        reply[sample_id] = {key: thin for key in inner["properties"]}
    return json.dumps(reply)


nitpick_world.count = 0  # type: ignore[attr-defined]


def test_soft_nos_teach_fine_criteria_and_count_as_coarse_passes(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller(nitpick_world, probe=False)
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        for sample in run.round_samples():
            if sample.ready:
                controller.grade(sample.id, 'stroke-width="1"' not in sample.text)
        controller.submit()
        await settle(controller)
        assert [(c.level, c.label) for c in run.active()] == [("fine", "Must not: a thin outline")]
        assert run.unexplained == [] and run.stable == 1

    asyncio.run(scenario())


def test_a_ban_lifts_once_the_breaking_positive_expires(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller(probe=False, max_rounds=4)
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        for sample in run.round_samples():
            if sample.ready:
                controller.grade(sample.id, True)
        controller.submit()
        await settle(controller)
        assert run.criteria == []
        run.criteria.append(
            Criterion("c9", "must_not", "red fill", 1, status="dropped", level="fine")
        )
        run.criteria[-1].reason = "an accepted sample breaks it"
        red = next(s for s in run.round_samples(1) if "red" in s.text)
        run.cells["c9"] = {red.id: True}
        for sample in run.round_samples():
            if sample.ready:
                controller.grade(sample.id, "blue" in sample.text)
        controller.submit()
        await settle(controller)
        prompt = [text_of(m) for role, m in chat.calls if role == "propose"][-1]
        assert (
            "red fill" not in prompt.split("do not propose them again")[-1].split("The outputs")[0]
        )

    asyncio.run(scenario())


def note_world(role: str, messages: list, schema: dict | None) -> str:
    """The toy model, where a note always becomes "Must not: red fill"."""
    if role == "note":
        return '{"criteria": [{"kind": "must_not", "text": "red fill"}]}'
    return color_world(role, messages, schema)


def test_ending_converged_keeps_the_run_with_the_note_as_fine_criteria(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller(note_world)
        controller.start("draw")
        await settle(controller)
        await controller.end("converged", "red is off")
        run = controller.run
        assert run is not None
        assert run.phase == "ended" and run.ending["outcome"] == "converged"
        assert [(c.level, c.source, c.label) for c in run.active()] == [
            ("fine", "user", "Must not: red fill")
        ]
        with pytest.raises(LoopError, match="ended"):
            controller.resume()
        with pytest.raises(LoopError, match="already ended"):
            await controller.end("converged", "")

    asyncio.run(scenario())


def test_ending_diverged_starts_the_next_run_seeded_by_the_note(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller(note_world, probe=False)
        controller.start("draw")
        await settle(controller)
        await controller.end("diverged", "stop drawing red")
        await settle(controller)
        run = controller.run
        assert run is not None
        assert (run.number, run.round, run.phase) == (2, 1, "grading")
        assert [p["number"] for p in controller.past] == [1]
        assert [(c.level, c.source, c.label) for c in run.active()] == [
            ("coarse", "user", "Must not: red fill")
        ]
        shown = [s for s in run.round_samples() if s.ready]
        assert shown and all("blue" in s.text for s in shown)

        for sample in shown:
            controller.grade(sample.id, True)
        red = next(s for s in run.round_samples() if s.filtered and s.filtered != ["spare"])
        red.ready = True
        controller.grade(red.id, True)
        controller.submit()
        await settle(controller)
        assert [c.label for c in run.active()] == ["Must not: red fill"]

    asyncio.run(scenario())


def test_ending_without_a_note_asks_no_llm(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller(note_world)
        controller.start("draw")
        await settle(controller)
        calls = len(chat.calls)
        await controller.end("converged", "  ")
        assert len(chat.calls) == calls and controller.run is not None
        assert controller.run.phase == "ended"

    asyncio.run(scenario())
