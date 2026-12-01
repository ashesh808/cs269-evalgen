"""
Drives a run round by round: draft, wait for verdicts, then propose, judge, add and remove criteria

Background work runs as one asyncio task, so stop cancels it and run resumes the interrupted phase
An update commits only after every judge call returns, so a stopped update leaves no half state
"""

import asyncio
import json
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Literal

from evalloop.config import LoopSettings, Value, coerce, resolve
from evalloop.llm import CallHistory, Chat, LLMError
from evalloop.scoring import converged, is_duplicate, tally, worth_judging
from evalloop.state import BUSY, Criterion, Run, Sample, from_dict
from evalloop.steps import DraftError, draft, judge, propose

MAX_PROPOSAL_SAMPLES = 16


class LoopError(RuntimeError):
    """An action does not fit the run's current phase"""


class Controller:
    """
    Owns the single run of this server, its settings overrides, and the task working on it
    """

    def __init__(
        self,
        chat: Chat,
        base: LoopSettings,
        run_file: Path | None,
        calls: CallHistory | None = None,
    ) -> None:
        self.chat = chat
        self.calls = calls
        self.base = base
        self.run_file = run_file
        self.overrides: dict[str, Value] = {}
        self.run: Run | None = None
        self.task: asyncio.Task[None] | None = None
        self._load()

    @property
    def settings(self) -> LoopSettings:
        """The effective loop settings, defaults with the overrides applied."""
        return resolve(self.base, self.overrides)

    @property
    def run_settings(self) -> LoopSettings:
        """The effective settings with the current run's output format preserved."""
        settings = self.settings
        if self.run is None:
            return settings
        return replace(settings, output_format=self.run.output_format)

    @property
    def busy(self) -> bool:
        """Whether background work is in flight."""
        return self.task is not None and not self.task.done()

    # ---------- Persistence ----------

    def _load(self) -> None:
        """Restore the saved run and overrides, marking interrupted work as stopped."""
        if self.run_file is None or not self.run_file.exists():
            return
        saved = json.loads(self.run_file.read_text())
        for name, value in saved.get("settings", {}).items():
            try:
                self.overrides[name] = coerce(name, value)
            except KeyError, ValueError:
                continue
        if saved.get("run"):
            run = from_dict(saved["run"])
            if run.phase in BUSY:
                run.resume_phase = run.phase
                run.phase = "stopped"
                run.progress = {}
            if run.resume_phase == "drafting":
                self._discard_pending_drafts(run)
            self.run = run

    def save(self) -> None:
        """Write the run and overrides atomically, so a crash never leaves half a file."""
        if self.run_file is None:
            return
        self.run_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"settings": self.overrides, "run": self.run.to_dict() if self.run else None}
        temp = self.run_file.with_suffix(".tmp")
        temp.write_text(json.dumps(payload))
        os.replace(temp, self.run_file)

    # ---------- Settings ----------

    def set_settings(self, values: dict[str, object]) -> None:
        """
        Sets or clears loop variables, a None value restoring the default

        Args:
            values: Variable name to new value.

        Raises:
            KeyError: A name is not a loop variable.
            ValueError: A value has the wrong type or lies outside its bounds.
        """
        updated = dict(self.overrides)
        for name, value in values.items():
            if value is None or value == "":
                updated.pop(name, None)
            else:
                updated[name] = coerce(name, value)
        resolve(self.base, updated)
        self.overrides = updated
        self.save()

    def reset_settings(self) -> None:
        """Drop every override."""
        self.overrides = {}
        self.save()

    # ---------- Actions ----------

    def start(self, prompt: str) -> None:
        """
        Starts a new run on the prompt, replacing any idle run

        Raises:
            LoopError: The prompt is empty or work is in flight.
        """
        if not prompt.strip():
            raise LoopError("Write a prompt first")
        if self.busy:
            raise LoopError("Stop the current work first")
        if self.calls is not None:
            self.calls.clear()
        run = Run(prompt=prompt.strip(), output_format=self.settings.output_format)
        self.run = run
        run.log("start", prompt=run.prompt, settings=self._snapshot())
        self._spawn("drafting")

    def resume(self) -> None:
        """
        Continues a stopped run, or runs one more round after convergence

        Raises:
            LoopError: There is no run, or it has nothing to resume.
        """
        run = self._require()
        if self.busy:
            raise LoopError("Already running")
        if run.phase in ("stopped", "error") and run.resume_phase == "updating":
            self._spawn("updating")
        elif run.phase in ("stopped", "error") and run.resume_phase == "drafting":
            self._spawn("drafting")
        elif run.phase == "converged":
            run.round += 1
            run.log("round", settings=self._snapshot())
            self._spawn("drafting")
        elif run.phase == "stopped":
            run.phase = run.resume_phase or "grading"
            run.resume_phase = None
            self.save()
        else:
            raise LoopError(f"Nothing to resume while {run.phase}")

    async def stop(self) -> None:
        """Cancel in-flight work and wait for it to wind down."""
        task = self.task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                if self.task is task:
                    self._stop_run(self._require())
        if self.task is task:
            self.task = None

    async def restart(self) -> None:
        """Stop any work and discard the run, keeping the settings."""
        await self.stop()
        self.run = None
        if self.calls is not None:
            self.calls.clear()
        self.save()

    def grade(self, sample_id: str, verdict: bool | None) -> None:
        """
        Records or clears the human verdict on a sample of the current round

        Raises:
            LoopError: The run is not waiting for verdicts, or the sample is not gradeable.
            KeyError: No sample has that id.
        """
        run = self._require()
        if run.phase != "grading":
            raise LoopError("Verdicts are only taken while grading")
        sample = run.sample(sample_id)
        if sample.round != run.round or sample.error is not None:
            raise LoopError("Only this round's drafted samples can be graded")
        sample.verdict = verdict
        sample.graded_at = None if verdict is None else time.time()
        self.save()

    def submit(self) -> None:
        """
        Closes grading and starts the criteria update

        Raises:
            LoopError: Not grading, or a drafted sample of this round has no verdict.
        """
        run = self._require()
        if run.phase != "grading":
            raise LoopError("Nothing to submit")
        drafted = [s for s in run.round_samples() if s.error is None]
        if any(s.verdict is None for s in drafted):
            raise LoopError("Grade every sample first")
        run.log("graded", accepted=sum(1 for s in drafted if s.verdict), total=len(drafted))
        self._spawn("updating")

    def retry_criteria(self) -> None:
        """Build criteria from earlier rounds while preserving the current drafts and grades."""
        run = self._require()
        if run.phase != "grading" or self.busy or run.criteria:
            raise LoopError("Criteria can only be retried during grading with an empty table")
        if not any(s.round < run.round and s.usable for s in run.samples):
            raise LoopError("Grade and submit a round before retrying criteria")
        run.criteria_only = True
        run.log("criteria_retry")
        self._spawn("updating")

    def set_render(self, sample_id: str, data_url: str) -> None:
        """
        Stores the browser's PNG render of an SVG sample for the proposer and judge

        Raises:
            KeyError: No sample has that id.
            ValueError: The data is not a PNG data URL.
        """
        if not data_url.startswith("data:image/png;base64,"):
            raise ValueError("render must be a PNG data URL")
        self._require().sample(sample_id).render = data_url
        self.save()

    # ---------- Background phases ----------

    def _require(self) -> Run:
        if self.run is None:
            raise LoopError("No run yet")
        return self.run

    def _snapshot(self) -> dict[str, object]:
        """The effective settings, recorded with each round for reproducibility."""
        settings = self.run_settings
        return {k: getattr(settings, k) for k in settings.__dataclass_fields__}

    @staticmethod
    def _discard_pending_drafts(run: Run) -> None:
        """Drop unfinished slots while keeping completed and failed drafts."""
        run.samples = [
            s for s in run.samples if s.round != run.round or s.text or s.error is not None
        ]

    def _stop_run(self, run: Run) -> None:
        if run.phase not in BUSY:
            return
        if run.phase == "drafting":
            self._discard_pending_drafts(run)
        run.resume_phase = run.phase
        run.phase = "stopped"
        run.progress = {}
        self.save()

    def _spawn(self, phase: Literal["drafting", "updating"]) -> None:
        """Run one background phase, turning cancellation and failures into run state."""
        run = self._require()
        work = self._draft if phase == "drafting" else self._update

        async def wrapper() -> None:
            try:
                await work()
            except asyncio.CancelledError:
                self._stop_run(run)
                raise
            except (LLMError, DraftError, LoopError) as error:
                run.resume_phase = run.phase if run.phase in BUSY else run.resume_phase
                run.phase = "error"
                run.error = str(error)
                run.progress = {}
                run.log("error", message=str(error))
                self.save()

        run.phase = phase
        run.resume_phase = None
        run.error = None
        self.task = asyncio.create_task(wrapper())

    def _progress(self, label: str, done: int, total: int) -> None:
        run = self._require()
        same = run.progress.get("label") == label
        since = run.progress.get("since") if same else time.time()
        run.progress = {"label": label, "done": done, "total": total, "since": since}

    async def _draft(self) -> None:
        """Fill the current round with num_samples drafts, keeping any already drafted."""
        run = self._require()
        settings = self.run_settings
        run.phase = "drafting"
        run.resume_phase = None
        run.samples = [
            s for s in run.samples if s.round != run.round or (s.text and s.error is None)
        ]
        missing = settings.num_samples - len(run.round_samples())
        criteria = run.active()
        done = 0
        self._progress("Drafting", 0, max(missing, 0))
        self.save()

        async def one(sample: Sample) -> None:
            nonlocal done
            try:
                sample.text = await draft(self.chat, run.prompt, criteria, settings)
            except (LLMError, DraftError) as error:
                sample.error = str(error)
            done += 1
            self._progress("Drafting", done, missing)
            self.save()

        slots = [run.new_sample() for _ in range(max(missing, 0))]
        await asyncio.gather(*(one(sample) for sample in slots))
        if not any(s.error is None for s in run.round_samples()):
            raise LoopError("Every draft failed; check the model settings and press run")
        run.phase = "grading"
        run.progress = {}
        self.save()

    async def _update(self) -> None:
        """Propose criteria, judge the table, then add, drop and remove by score."""
        run = self._require()
        settings = self.run_settings
        evidence_round = run.round - int(run.criteria_only)
        evidence = [s for s in run.samples if s.round <= evidence_round]
        eligible = [s for s in evidence if worth_judging(s, evidence_round, settings)]
        graded = [s for s in eligible if s.round == evidence_round]
        remaining = MAX_PROPOSAL_SAMPLES - len(graded)
        if not run.criteria and remaining > 0:
            earlier = [s for s in eligible if s.round < evidence_round]
            graded = earlier[-remaining:] + graded

        self._progress("Proposing criteria", 0, 1)
        self.save()
        proposals = await propose(
            self.chat, run.prompt, graded, run.criteria, settings, run.output_format
        )
        candidates: list[Criterion] = []
        for kind, text in proposals:
            if is_duplicate(kind, text, run.criteria + candidates):
                continue
            candidates.append(
                Criterion(id=run.new_criterion_id(), kind=kind, text=text, proposed_round=run.round)
            )

        cells = await self._judge_all(run, candidates, settings, eligible)

        for criterion_id, column in cells.items():
            run.cells.setdefault(criterion_id, {}).update(column)
        scores: dict[str, float] = {}
        for criterion in run.active():
            result = tally(criterion.id, evidence, run.cells, evidence_round, settings)
            criterion.scores.append({"round": run.round, **result.to_dict()})
            scores[criterion.id] = result.score
            if result.score < settings.remove_threshold:
                criterion.status = "removed"
                criterion.removed_round = run.round
                run.log("removed", criterion=criterion.id, text=criterion.label, **result.to_dict())
        for criterion in candidates:
            result = tally(criterion.id, evidence, run.cells, evidence_round, settings)
            criterion.scores.append({"round": run.round, **result.to_dict()})
            if result.score >= settings.add_threshold:
                criterion.added_round = run.round
                scores[criterion.id] = result.score
                run.log("added", criterion=criterion.id, text=criterion.label, **result.to_dict())
            else:
                criterion.status = "dropped"
                run.log("dropped", criterion=criterion.id, text=criterion.label, **result.to_dict())
            run.criteria.append(criterion)

        run.progress = {}
        if run.criteria_only:
            run.criteria_only = False
            run.phase = "grading"
            self.save()
            return
        if converged(run, scores, settings):
            run.phase = "converged"
            run.log("converged")
            self.save()
            return
        if run.round >= settings.max_rounds:
            run.phase = "converged"
            run.log("max_rounds")
            self.save()
            return
        run.round += 1
        run.log("round", settings=self._snapshot())
        await self._draft()

    async def _judge_all(
        self, run: Run, candidates: list[Criterion], settings: LoopSettings, samples: list[Sample]
    ) -> dict[str, dict[str, bool | None]]:
        """
        Fills the table cells this round needs, without writing them to the run

        Active criteria need this round's samples, and candidates need every sample worth judging
        """
        active = run.active()
        jobs: list[tuple[Sample, list[Criterion]]] = []
        for sample in samples:
            needed = list(candidates)
            if sample.round == run.round:
                needed += [c for c in active if sample.id not in run.cells.get(c.id, {})]
            if not needed:
                continue
            if settings.judge_batching == "cell":
                jobs.extend((sample, [criterion]) for criterion in needed)
            else:
                jobs.append((sample, needed))

        cells: dict[str, dict[str, bool | None]] = {}
        done = 0
        self._progress("Judging", 0, len(jobs))
        self.save()

        async def one(sample: Sample, criteria: list[Criterion]) -> None:
            nonlocal done
            try:
                verdicts = await judge(
                    self.chat, run.prompt, sample, criteria, settings, run.output_format
                )
            except LLMError as error:
                run.log("judge_failed", sample=sample.id, message=str(error))
                verdicts = {criterion.id: None for criterion in criteria}
            for criterion_id, follows in verdicts.items():
                cells.setdefault(criterion_id, {})[sample.id] = follows
            done += 1
            self._progress("Judging", done, len(jobs))

        await asyncio.gather(*(one(sample, criteria) for sample, criteria in jobs))
        return cells
