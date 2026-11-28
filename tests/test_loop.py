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
    gate = asyncio.Event()

    async def scenario() -> None:
        controller, chat = make_controller()
        original = chat.respond

        async def slow(*args: object, **kwargs: object) -> str:
            await gate.wait()
            return await FakeChat.chat(chat, *args, **kwargs)  # type: ignore[arg-type]

        chat.chat = slow  # type: ignore[method-assign]
        controller.start("draw")
        await asyncio.sleep(0.05)
        await controller.stop()
        run = controller.run
        assert run is not None
        assert (run.phase, run.resume_phase) == ("stopped", "drafting")

        chat.chat = FakeChat(original).chat  # type: ignore[method-assign]
        controller.chat = chat
        controller.resume()
        await settle(controller)
        assert run.phase == "grading"
        assert len([s for s in run.round_samples() if s.error is None]) == 4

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
