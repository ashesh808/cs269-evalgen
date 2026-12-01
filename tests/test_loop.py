"""
Tests a run end to end over the toy color model: draft, grade, update, convergence and resume
"""

import asyncio
from collections.abc import Callable

import pytest

from evalloop.llm import LLMError
from evalloop.loop import Controller, LoopError
from tests.conftest import FakeChat, color_world


async def settle(controller: Controller) -> None:
    """Wait for the background task to finish."""
    while controller.busy:
        await asyncio.sleep(0.01)


def grade_by_color(controller: Controller) -> None:
    """The simulated human accepts blue and rejects red."""
    run = controller.run
    assert run is not None
    for sample in run.round_samples():
        if sample.error is None:
            controller.grade(sample.id, 'fill="red"' not in sample.text)


def test_round_trip_converges_on_the_hidden_rule(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, _ = make_controller(min_rounds=2)
        controller.start("draw a square")
        await settle(controller)
        run = controller.run
        assert run is not None and run.phase == "grading"
        assert len(run.round_samples()) == 4

        grade_by_color(controller)
        controller.submit()
        await settle(controller)
        assert [c.label for c in run.active()] == ["Must not: red fill"]
        assert run.round == 2 and run.phase == "grading"
        assert all("blue" in s.text for s in run.round_samples())

        grade_by_color(controller)
        controller.submit()
        await settle(controller)
        assert run.phase == "converged"
        criterion = run.active()[0]
        assert criterion.score is not None and criterion.score > 0.8
        assert set(run.cells[criterion.id]) == {s.id for s in run.samples}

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


def test_low_scoring_proposal_is_dropped(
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
        assert [c.status for c in run.criteria] == ["dropped"]
        assert any(e["kind"] == "dropped" for e in run.events)

    asyncio.run(scenario())


def test_stop_and_resume_drafting(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller()
        original = chat.respond
        first_drafted = asyncio.Event()

        async def slow(*args: object, **kwargs: object) -> str:
            if first_drafted.is_set():
                await asyncio.Future()
            result = await FakeChat.chat(chat, *args, **kwargs)  # type: ignore[arg-type]
            first_drafted.set()
            return result

        chat.chat = slow  # type: ignore[method-assign]
        controller.start("draw")
        await asyncio.wait_for(first_drafted.wait(), timeout=1)
        await controller.stop()
        run = controller.run
        assert run is not None
        assert (run.phase, run.resume_phase) == ("stopped", "drafting")
        [completed] = run.round_samples()
        assert completed.text.startswith("<svg")

        controller.chat = FakeChat(original)
        controller.resume()
        await settle(controller)
        assert run.phase == "grading"
        assert len(run.round_samples()) == 4
        assert run.round_samples()[0] is completed
        assert all(s.text.startswith("<svg") for s in run.round_samples())

    asyncio.run(scenario())


def test_stop_before_drafting_task_starts(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller()
        controller.start("draw")
        await controller.stop()

        reloaded = Controller(chat, controller.base, controller.run_file)
        run = reloaded.run
        assert run is not None
        assert (run.phase, run.resume_phase) == ("stopped", "drafting")
        reloaded.resume()
        await settle(reloaded)
        assert run.phase == "grading"
        assert len(run.round_samples()) == 4
        assert all(s.text.startswith("<svg") for s in run.round_samples())

    asyncio.run(scenario())


def test_resume_drafting_replaces_saved_pending_slots(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    async def scenario() -> None:
        controller, chat = make_controller()
        controller.start("draw")
        await settle(controller)
        run = controller.run
        assert run is not None
        run.samples = run.samples[:1]
        run.phase = "drafting"
        pending_id = run.new_sample().id
        controller.save()

        reloaded = Controller(chat, controller.base, controller.run_file)
        reloaded.resume()
        await settle(reloaded)
        restored = reloaded.run
        assert restored is not None and restored.phase == "grading"
        assert len(restored.round_samples()) == 4
        assert all(s.text and s.id != pending_id for s in restored.round_samples())

    asyncio.run(scenario())


def test_output_format_override_takes_effect_on_next_run(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    def respond(role: str, messages: list, schema: dict | None) -> str:
        if role == "draft" and "standalone SVG" not in messages[0]["content"]:
            return "Plain text output"
        return color_world(role, messages, schema)

    async def scenario() -> None:
        controller, _ = make_controller(respond, min_rounds=2)
        controller.start("draw")
        await settle(controller)
        grade_by_color(controller)

        controller.set_settings({"output_format": "text"})
        controller.submit()
        await settle(controller)
        run = controller.run
        assert run is not None and run.round == 2 and run.phase == "grading"
        assert run.output_format == "svg"
        assert controller.run_settings.output_format == "svg"
        assert all(s.text.startswith("<svg") for s in run.round_samples())

        controller.start("write")
        await settle(controller)
        new_run = controller.run
        assert new_run is not None and new_run.phase == "grading"
        assert new_run.output_format == "text"
        assert all(s.text == "Plain text output" for s in new_run.round_samples())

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
    controller.set_settings({"decay": "0.5", "thinking": "true"})
    assert controller.settings.decay == 0.5 and controller.settings.thinking is True
    with pytest.raises(ValueError):
        controller.set_settings({"num_samples": 0})
    controller.set_settings({"decay": None})
    assert controller.settings.decay == controller.base.decay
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
