"""
Drives a run round by round: draft, take verdicts, then remove, propose, judge and add criteria

A Decision run instead keeps its starter criteria fixed, generates batch after batch as each is
rated, and infers its criteria once, from every rating, when the person is done

Background work runs as one asyncio task, so stop cancels it and run resumes the interrupted phase
Judge verdicts are cached per cell as they arrive, so a resumed update only judges what is missing
"""

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

from evalfinity.config import LoopSettings, Value, coerce, resolve
from evalfinity.llm import CallHistory, Chat, LLMError
from evalfinity.logic import (
    explains,
    follows,
    is_duplicate,
    necessary,
    unexplained,
    violations,
)
from evalfinity.render import render_png
from evalfinity.scenario import (
    GROUP_SIZE,
    ScenarioError,
    default_decision_context,
    normalize_decision_context,
    situation_text,
)
from evalfinity.state import (
    BUSY,
    MODES,
    Criterion,
    DecisionContext,
    Level,
    Mode,
    Run,
    Sample,
    decision_text,
    from_dict,
)
from evalfinity.steps import (
    DraftError,
    draft,
    generate_scenarios,
    judge,
    note_criteria,
    propose,
    scenario_feedback,
    starter_criteria,
)

# The proposer sees every accepted sample in the window, as one it misses invites a broken proposal
PROPOSE_POSITIVES = 16
PROPOSE_REJECTED = 8

LEVELS: tuple[Level, ...] = ("coarse", "fine")

# The phases that run as background work
Work = Literal["drafting", "updating", "finishing"]

# Why a finished Decision run's policy lists no criteria, by what the ratings lacked
NOTHING_RATED = "no decisions were rated"
NO_DISAGREEMENT = "no rated decision was disagreed with"
NO_AGREEMENT = "no rated decision was agreed with"
TOO_FEW_AGREED = "fewer than {} rated decisions were agreed with"
NONE_SUPPORTED = "no candidate criterion was consistent with the ratings"

# Prior agreed and disagreed decisions shown to the scenario generator, each side
DECISION_SHOWN = 6

# Rounds of generating the missing scenarios before a round is shown short
DECISION_TRIES = 3

# Batches drafted to fill a round before the drafts breaking the fewest criteria are shown anyway
FILTER_TRIES = 3

# The newest hard or pinned yeses shown to the drafter, each costs its whole source in the prompt
MAX_EXAMPLES = 3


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
        *,
        renderer: Callable[[str], Awaitable[str | None]] = render_png,
    ) -> None:
        self.chat = chat
        self.calls = calls
        self.base = base
        self.run_file = run_file
        self.renderer = renderer
        self.mode: Mode = "design"
        # The other mode's saved session: its run, overrides, past runs and call log
        self.inactive_modes: dict[str, dict[str, object]] = {}
        self.overrides: dict[str, Value] = {}
        self.run: Run | None = None
        self.past: list[dict[str, object]] = []
        self.task: asyncio.Task[None] | None = None
        self._load()

    @property
    def settings(self) -> LoopSettings:
        """The effective loop settings, defaults with the overrides applied."""
        return resolve(self.base, self.overrides)

    @property
    def run_settings(self) -> LoopSettings:
        """Effective settings with the current run's output format fixed."""
        settings = self.settings
        if self.run is None or settings.output_format == self.run.output_format:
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
        if saved.get("mode") in MODES:
            self.mode = saved["mode"]
        self.inactive_modes = {
            name: dict(snapshot)
            for name, snapshot in saved.get("inactive_modes", {}).items()
            if name in MODES and name != self.mode
        }
        self._restore(saved)

    def _restore(self, saved: dict[str, object]) -> None:
        """Take the settings, past runs and run from a saved session, discarding stale work."""
        self.overrides = {}
        for name, value in saved.get("settings", {}).items():  # type: ignore[union-attr]
            try:
                self.overrides[name] = coerce(name, value)
            except KeyError, ValueError:
                continue
        self.past = list(saved.get("past", []))  # type: ignore[call-overload]
        self.run = None
        if saved.get("run"):
            run = from_dict(saved["run"])  # type: ignore[arg-type]
            if run.phase in BUSY:
                run.resume_phase = run.phase
                run.phase = "stopped"
                run.progress = {}
            self.run = run

    def save(self) -> None:
        """Write the run and overrides atomically, so a crash never leaves half a file."""
        if self.run_file is None:
            return
        self.run_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "mode": self.mode,
            "inactive_modes": self.inactive_modes,
            "settings": self.overrides,
            "run": self.run.to_dict() if self.run else None,
            "past": self.past,
        }
        temp = self.run_file.with_suffix(".tmp")
        temp.write_text(json.dumps(payload))
        os.replace(temp, self.run_file)

    async def _checkpoint(self) -> None:
        """Save progress from a background phase."""
        self.save()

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

    def switch_mode(self, mode: str) -> None:
        """
        Makes another mode active, setting this one aside untouched

        The active mode's run, overrides, past runs and call log are saved as its snapshot, and
        the target's are restored, empty when it has none, so a mode is never overwritten

        Args:
            mode: design or decision.

        Raises:
            ValueError: The mode is neither.
            LoopError: Work is in flight.
        """
        if mode not in MODES:
            raise ValueError("mode must be design or decision")
        if mode == self.mode:
            return
        if self.busy or (self.run is not None and self.run.phase in BUSY):
            raise LoopError("Stop the current work first")
        self.inactive_modes[self.mode] = {
            "settings": dict(self.overrides),
            "run": self.run.to_dict() if self.run else None,
            "past": list(self.past),
            "calls": self.calls.read() if self.calls is not None else "",
        }
        saved = self.inactive_modes.pop(mode, {})
        self.mode = mode  # type: ignore[assignment]
        self._restore(saved)
        if self.calls is not None:
            self.calls.replace(str(saved.get("calls", "")))
        self.save()

    # ---------- Actions ----------

    def start(self, prompt: str, decision_context: DecisionContext | None = None) -> None:
        """
        Starts a new run on the prompt, replacing any idle run

        Args:
            prompt: The task or domain, always visible to the person.
            decision_context: A Decision Loop's scope, sources, available actions and any supplied
                facts, validated before anything changes. None gives the default one-time context.
                The context is fixed for the run's lifetime. Design runs take none.

        Raises:
            LoopError: Empty prompt, work in flight, or a task context for Design Loop.
            ScenarioError: The context is invalid.
        """
        if not prompt.strip():
            raise LoopError("Write a prompt first")
        if self.busy:
            raise LoopError("Stop the current work first")
        context: DecisionContext | None = None
        if self.mode == "decision":
            context = (
                default_decision_context()
                if decision_context is None
                else normalize_decision_context(decision_context)
            )
        elif decision_context is not None:
            raise LoopError("A task context only applies to a Decision Loop")
        if self.calls is not None:
            self.calls.clear()
        self.past = []
        # Decisions are text; the run's format is fixed so a later setting cannot change its samples
        output_format = "text" if self.mode == "decision" else self.settings.output_format
        run = Run(
            prompt=prompt.strip(),
            output_format=output_format,
            mode=self.mode,
            decision_context=context,
        )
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
        if run.mode == "decision" and run.phase in ("stopped", "error"):
            # A Decision run never updates criteria between batches, so an update saved by an
            # older version continues with the next batch instead
            if run.resume_phase == "finishing":
                self._spawn("finishing")
                return
            if run.resume_phase == "updating":
                self._advance(run)
                return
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
            if self._batch_rated(run):
                self._advance(run)
                return
            self.save()
        elif run.phase == "ended":
            raise LoopError("This run has ended; restart, or change the prompt, to begin again")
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
        """Stop any work and discard the run and the runs before it, keeping the settings."""
        await self.stop()
        self.run = None
        self.past = []
        if self.calls is not None:
            self.calls.clear()
        self.save()

    def grade(self, sample_id: str, verdict: bool | None, hard: bool = False) -> None:
        """
        Records the human verdict on a shown sample, or changes an earlier one

        This round's samples take verdicts while drafting or grading; an earlier sample still in
        the coarse window, or pinned, can be changed at any time outside an update
        In a Decision run every earlier rating counts and can be changed until the run finishes,
        and rating the last card of a batch starts generating the next batch

        Args:
            sample_id: The sample.
            verdict: Yes, no, or None to clear a verdict of this round.
            hard: Whether it is a hard yes or hard no.

        Raises:
            LoopError: The sample is not shown, out of reach, or an update is running.
            KeyError: No sample has that id.
        """
        run = self._require()
        sample = self._reachable(sample_id)
        current = sample.round == run.round and run.phase in ("drafting", "grading")
        if not current and verdict is None:
            raise LoopError("An earlier verdict can be changed but not cleared")
        if sample.verdict is not None and (verdict, hard) != (sample.verdict, sample.hard):
            run.log("regraded", sample=sample.id, verdict=verdict, hard=hard)
        sample.verdict = verdict
        sample.hard = hard and verdict is not None
        sample.graded_at = None if verdict is None else time.time()
        if self._batch_rated(run):
            self._advance(run)
            return
        self.save()

    def _batch_rated(self, run: Run) -> bool:
        """Whether an idle Decision run's current batch is shown in full and every card is rated."""
        if run.mode != "decision" or run.phase != "grading" or self.busy:
            return False
        shown = [s for s in run.round_samples() if s.ready]
        return bool(shown) and all(s.verdict is not None for s in shown)

    def _advance(self, run: Run) -> None:
        """Start generating a Decision run's next batch; its criteria stay as they are."""
        shown = [s for s in run.round_samples() if s.ready]
        run.log("graded", accepted=sum(1 for s in shown if s.verdict), total=len(shown))
        run.round += 1
        run.log("round", settings=self._snapshot())
        self._spawn("drafting")

    def pin(self, sample_id: str, pinned: bool) -> None:
        """
        Pins a sample so its verdict never leaves the window, or unpins it

        Raises:
            LoopError: The sample is not shown, has no verdict, or an update is running.
            KeyError: No sample has that id.
        """
        run = self._require()
        sample = run.sample(sample_id)
        if not sample.ready or run.phase == "updating" or self._closed(run):
            raise LoopError("Only shown samples of a live run, outside an update, can be pinned")
        if pinned and sample.verdict is None:
            raise LoopError("Grade the sample before pinning it")
        sample.pinned = pinned
        run.log("pinned" if pinned else "unpinned", sample=sample.id)
        self.save()

    def _reachable(self, sample_id: str) -> Sample:
        """
        Finds a sample whose verdict may change now

        Raises:
            LoopError: The sample is not shown, out of the window, or an update is running.
            KeyError: No sample has that id.
        """
        run = self._require()
        sample = run.sample(sample_id)
        if not sample.ready:
            raise LoopError("Only shown samples can be graded")
        if run.phase == "updating":
            raise LoopError("Wait for the update to finish")
        if self._closed(run):
            raise LoopError("This run has ended")
        if sample.round == run.round and run.phase not in ("drafting", "grading"):
            raise LoopError("This round's verdicts are closed")
        if run.mode == "decision":
            return sample
        oldest = run.round - self.settings.coarse_window
        if sample.round != run.round and sample.round < oldest and not sample.pinned:
            raise LoopError("That sample is outside the window, so its verdict no longer counts")
        return sample

    @staticmethod
    def _closed(run: Run) -> bool:
        """Whether a run takes no more ratings: it ended, or a Decision run is finishing."""
        finishing = run.mode == "decision" and bool(run.ending)
        return run.phase in ("finishing", "ended") or finishing

    def submit(self, round_: int | None = None) -> None:
        """
        Closes grading and starts the criteria update, or a Decision run's next batch

        A Decision run normally advances as its last card is rated; submitting covers a batch
        whose cards were all rated before generation finished. A submit for a batch that has
        already advanced, while the next batch is generating, or once the person is done,
        changes nothing

        Args:
            round_: The batch the caller saw fully rated, None for the current one.

        Raises:
            LoopError: Not grading, or a drafted sample of this round has no verdict.
        """
        run = self._require()
        if run.mode == "decision":
            stale = round_ is not None and round_ < run.round
            if stale or run.phase == "drafting" or self._closed(run):
                return
            if self._batch_rated(run):
                self._advance(run)
                return
        if run.phase != "grading" or self.busy:
            raise LoopError("Nothing to submit yet")
        drafted = [s for s in run.round_samples() if s.ready]
        if any(s.verdict is None for s in drafted):
            raise LoopError("Grade every sample first")
        run.log("graded", accepted=sum(1 for s in drafted if s.verdict), total=len(drafted))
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

    async def end(self, outcome: str, note: str) -> None:
        """
        Ends the run by hand, the outer loop's only decision

        converged keeps the run as the result, with the note turned into fine criteria for the
        nitpicks left; diverged archives it and starts the next run on the same prompt, seeded
        with the note turned into coarse criteria
        A Decision run is only ever completed: this is its I'm done, which stops the loop and
        infers the policy from the ratings so far; see _finish_decision

        Args:
            outcome: converged or diverged.
            note: Why the person ended the run, in their words, possibly empty.

        Raises:
            ValueError: The outcome is neither.
            LoopError: There is no run, or it has already ended.
            LLMError: Turning the note into criteria failed; the run is left as it was.
        """
        if outcome not in ("converged", "diverged"):
            raise ValueError("outcome must be converged or diverged")
        run = self._require()
        note = note.strip()
        if run.mode == "decision":
            await self._finish_decision(run, outcome, note)
            return
        if run.phase == "ended":
            raise LoopError("This run has already ended")
        proposals = []
        if note:
            proposals = await note_criteria(
                self.chat, run.prompt, note, outcome, run.round, run.criteria, self.settings
            )
        if self.run is not run or run.phase == "ended":
            raise LoopError("The run changed while processing its ending")
        await self.stop()
        level: Level = "fine" if outcome == "converged" else "coarse"
        made = []
        for kind, text in proposals:
            if is_duplicate(kind, text, run.active() + made):
                continue
            made.append(
                Criterion(
                    id=run.new_criterion_id(),
                    kind=kind,
                    text=text,
                    proposed_round=run.round,
                    level=level,
                    source="user",
                    added_round=run.round,
                )
            )
        run.criteria.extend(made)
        run.phase = "ended"
        run.resume_phase = None
        run.progress = {}
        run.ending = {"outcome": outcome, "note": note, "round": run.round, "time": time.time()}
        run.log("ended", outcome=outcome, note=note, criteria=[c.label for c in made])
        if outcome == "converged":
            self.save()
            return

        self.past.append(run.to_dict(renders=False))
        fresh = Run(prompt=run.prompt, output_format=run.output_format, number=run.number + 1)
        for old in made:
            fresh.criteria.append(
                Criterion(
                    id=fresh.new_criterion_id(),
                    kind=old.kind,
                    text=old.text,
                    proposed_round=1,
                    level="coarse",
                    source="user",
                    added_round=1,
                )
            )
        fresh.log(
            "start",
            prompt=fresh.prompt,
            after=run.number,
            seeded=[c.label for c in fresh.criteria],
            settings=self._snapshot(),
        )
        self.run = fresh
        self._spawn("drafting")

    async def _finish_decision(self, run: Run, outcome: str, note: str) -> None:
        """
        Stops a Decision run's loop and infers its policy from the ratings given so far

        Generation in flight is cancelled, whatever it had not shown is discarded, and the
        policy is inferred in the background. Asking again while that runs, or after it is
        done, changes nothing; after a stop or failure it resumes the inference

        Raises:
            ValueError: The outcome is not converged; a Decision run is completed, not restarted.
        """
        if outcome != "converged":
            raise ValueError("a Decision Loop can only be completed, not restarted")
        if run.phase == "ended" or (self.busy and run.phase == "finishing"):
            return
        await self.stop()
        if self.run is not run:
            raise LoopError("The run changed while finishing it")
        # A concurrent request may have finished, or started finishing, while this one waited
        if run.phase == "ended" or (self.busy and run.phase == "finishing"):
            return
        if not run.ending:
            # The note is metadata only: turning it into preferences would invent ones no
            # rating supports
            run.ending = {"outcome": outcome, "note": note, "round": run.round, "time": time.time()}
            run.log("finish", note=note)
        self._spawn("finishing")

    # ---------- Background phases ----------

    def _require(self) -> Run:
        if self.run is None:
            raise LoopError("No run yet")
        return self.run

    def _snapshot(self) -> dict[str, object]:
        """The effective settings, recorded with each round for reproducibility."""
        settings = self.run_settings
        return {k: getattr(settings, k) for k in settings.__dataclass_fields__}

    def _stop_run(self, run: Run) -> None:
        """Persist the phase to retry even if its task had not started."""
        if run.phase in BUSY:
            run.resume_phase = run.phase
            run.phase = "stopped"
            run.progress = {}
            self.save()

    def _spawn(self, phase: Work) -> None:
        """Run one background phase, turning cancellation and failures into run state."""
        run = self._require()
        work = {"drafting": self._draft, "updating": self._update, "finishing": self._finish}[phase]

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
        self.save()
        self.task = asyncio.create_task(wrapper())

    def _progress(self, label: str, done: int, total: int) -> None:
        run = self._require()
        same = run.progress.get("label") == label
        since = run.progress.get("since") if same else time.time()
        run.progress = {"label": label, "done": done, "total": total, "since": since}

    def _pick_probe(self, run: Run) -> Criterion | None:
        """The active criterion tested least often, the oldest on a tie, or None."""
        # A criterion the person stated is theirs, so it is never probed or removed
        active = [c for c in run.active() if c.source == "loop"]
        if not self.settings.probe or not active:
            return None
        return min(active, key=lambda c: (c.probes, c.added_round or 0))

    async def _draft(self) -> None:
        """
        Fill the current round with num_samples drafts that follow every active criterion

        Each batch is drafted with filter_extra spares and judged before anything is shown, and a
        draft breaking a criterion is dropped unseen; must_not criteria never reach the drafter
        """
        run = self._require()
        if run.mode == "decision":
            await self._draft_decision()
            return
        settings = self.run_settings
        run.phase = "drafting"
        run.resume_phase = None
        run.samples = [s for s in run.samples if not (s.round == run.round and s.error)]
        active = run.active()
        musts = [c for c in active if c.kind == "must"]
        shown = [s for s in run.round_samples() if s.ready]
        pending = [s for s in run.round_samples() if not s.ready and not s.filtered]
        probed = any(s.probe for s in run.round_samples())
        probe = None if probed else self._pick_probe(run)
        self._progress("Drafting", len(shown), settings.num_samples)
        await self._checkpoint()

        best = [s for s in run.samples if s.strong][-MAX_EXAMPLES:]
        examples = [s.text for s in best]
        done = total = 0

        async def one(sample: Sample) -> None:
            nonlocal done
            criteria = [c for c in musts if c.id != sample.probe]
            try:
                if not sample.text:
                    sample.text = await draft(self.chat, run.prompt, criteria, settings, examples)
            except (LLMError, DraftError) as error:
                sample.error = str(error)
            if sample.error is None and run.output_format == "svg" and sample.render is None:
                sample.render = await self.renderer(sample.text)
            done += 1
            self._progress("Drafting", done, total)
            await self._checkpoint()

        for _ in range(FILTER_TRIES):
            need = settings.num_samples - len(shown)
            if need <= 0:
                break
            batch = pending or [
                run.new_sample() for _ in range(need + (settings.filter_extra if active else 0))
            ]
            pending = []
            if probe is not None:
                batch[0].probe = probe.id
                probe.probes += 1
                run.log("probe", criterion=probe.id, text=probe.label, sample=batch[0].id)
                probe = None
            done, total = 0, len(batch)
            self._progress("Drafting", done, total)
            await self._checkpoint()
            await asyncio.gather(*(one(sample) for sample in batch))
            drafted = [s for s in batch if s.error is None]
            await self._fill(drafted, active, "Checking drafts")
            for sample in drafted:
                sample.filtered = [
                    c.id
                    for c in active
                    if c.id != sample.probe and follows(run.cells, c, sample) is False
                ]
                if not sample.filtered and len(shown) < settings.num_samples:
                    sample.ready = True
                    shown.append(sample)
                elif not sample.filtered:
                    sample.filtered = ["spare"]
            self._progress("Drafting", len(shown), settings.num_samples)
            await self._checkpoint()

        short = settings.num_samples - len(shown)
        if short > 0:
            rest = [s for s in run.round_samples() if s.error is None and s.text and not s.ready]
            rest = [s for s in rest if s.filtered != ["spare"]]
            for sample in sorted(rest, key=lambda s: len(s.filtered))[:short]:
                sample.ready = True
                shown.append(sample)
            run.log("unfiltered", count=min(short, len(rest)))
        if not shown:
            raise LoopError("Every draft failed; check the model settings and press run")
        run.log(
            "drafted",
            shown=len(shown),
            dropped=sum(1 for s in run.round_samples() if s.filtered and s.filtered != ["spare"]),
        )
        run.phase = "grading"
        run.progress = {}
        await self._checkpoint()

    async def _draft_decision(self) -> None:
        """
        Fill the current round with compact hypothetical decisions, one scenario request per family
        of up to GROUP_SIZE nearby cards

        Nothing is filtered: a decision that breaks a criterion is the evidence on whether the
        criterion is right. A family is shown, and saved, all at once when its reply validates, so
        an interrupted round resumes with whole families and never half of one. A family that fails
        validation is discarded whole as one error record, never shown, graded or exported, and its
        cards are asked for again within the retry budget
        """
        run = self._require()
        settings = self.run_settings.for_decision_role("scenario")
        run.phase = "drafting"
        run.resume_phase = None
        # What was shown stays; a failed or interrupted request is asked for again
        run.samples = [s for s in run.samples if not (s.round == run.round and not s.ready)]
        shown = [s for s in run.round_samples() if s.ready]
        # A saved context is checked again, so a hand-edited file fails here and not mid-family
        try:
            context = (
                None
                if run.decision_context is None
                else normalize_decision_context(run.decision_context)
            )
        except ScenarioError as error:
            raise LoopError(f"The saved task context is invalid: {error}") from error
        # A fresh run first writes its fixed starter criteria; a run saved before they existed
        # keeps the criteria it has
        seeded = any(event["kind"] == "seeded" for event in run.events)
        if not seeded and not run.samples and not run.criteria:
            await self._seed(run, context)
        self._progress("Generating decisions", len(shown), settings.num_samples)
        await self._checkpoint()

        # Every rating counts; pinned and strong verdicts lead within the prompt budget
        positives, negatives = run.judgments()
        agreed = sorted(positives, key=lambda s: not (s.pinned or s.strong))[:DECISION_SHOWN]
        disagreed = sorted(negatives, key=lambda s: not (s.pinned or s.hard))[:DECISION_SHOWN]
        criteria = run.active()
        total = settings.num_samples
        done = 0

        async def one(group: list[Sample], spot: int) -> None:
            nonlocal done
            try:
                cards = await generate_scenarios(
                    self.chat,
                    run.prompt,
                    criteria,
                    agreed,
                    disagreed,
                    settings,
                    len(group),
                    spot,
                    run.round,
                    context,
                    feedback,
                )
            except (LLMError, DraftError) as error:
                # The family is discarded whole; one error record stays, the rest are unreserved
                group[0].error = str(error)
                run.samples = [s for s in run.samples if s not in group[1:]]
            else:
                # No await until every card is ready, so a family is never shown in part
                for sample, card in zip(group, cards, strict=True):
                    sample.scenario = card
                    sample.situation = situation_text(card)
                    sample.decision = card["action"]
                    sample.text = decision_text(sample.situation, sample.decision)
                    sample.ready = True
                done += len(group)
            self._progress("Generating decisions", len(shown) + done, total)
            await self._checkpoint()

        feedback: list[str] = []
        for attempt in range(DECISION_TRIES):
            need = total - len(shown)
            if need <= 0:
                break
            # A retry is told why this round's earlier families were rejected, within the budget
            feedback = scenario_feedback([s.error for s in run.round_samples() if s.error])
            # Samples are reserved in deterministic order, GROUP_SIZE cards to a family
            groups = [
                [run.new_sample() for _ in range(min(GROUP_SIZE, need - start))]
                for start in range(0, need, GROUP_SIZE)
            ]
            done = 0
            await self._checkpoint()
            await asyncio.gather(
                *(
                    one(group, (len(shown) + i * GROUP_SIZE) // GROUP_SIZE + run.round + attempt)
                    for i, group in enumerate(groups)
                )
            )
            shown.extend(s for group in groups for s in group if s.ready)

        if not shown:
            raise LoopError("Every decision failed; check the model settings and press run")
        run.log("drafted", shown=len(shown), dropped=0)
        run.phase = "grading"
        run.progress = {}
        await self._checkpoint()

    async def _seed(self, run: Run, context: DecisionContext | None) -> None:
        """
        Writes a fresh Decision run's policy header and its starter criteria, once

        The starters stay fixed while the person rates: they only steer which situations are
        generated, and enter the policy only if the ratings confirm them at the finish

        Raises:
            LLMError: The request failed; the run stops for a retry with nothing written.
        """
        self._progress("Preparing starter criteria", 0, 1)
        await self._checkpoint()
        settings = self.run_settings.for_decision_role("inference")
        domain, objective, proposals = await starter_criteria(
            self.chat, run.prompt, settings, context
        )
        if run.samples or run.criteria:
            raise LoopError("The run changed while preparing its starter criteria")
        run.domain, run.objective = domain, objective
        for kind, text in proposals:
            if is_duplicate(kind, text, run.criteria):
                continue
            run.criteria.append(
                Criterion(
                    id=run.new_criterion_id(),
                    kind=kind,
                    text=text,
                    proposed_round=run.round,
                    source="starter",
                    added_round=run.round,
                )
            )
        labels = [c.label for c in run.criteria]
        run.log("seeded", domain=domain, objective=objective, criteria=labels)

    async def _renders(self, samples: list[Sample]) -> None:
        """Render any SVG sample still missing a PNG; one that fails is shown as source."""
        run = self._require()
        if run.output_format != "svg" or self.settings.sample_view == "source":
            return
        missing = [s for s in samples if s.render is None and s.error is None and s.text]
        renders = await asyncio.gather(*(self.renderer(s.text) for s in missing))
        for sample, png in zip(missing, renders, strict=True):
            sample.render = png

    async def _fill(
        self, samples: list[Sample], criteria: list[Criterion], label: str, progress: bool = True
    ) -> None:
        """
        Judges every missing cell between the samples and criteria, judge_chunk samples per call

        Raises:
            LLMError: A judge call failed; cells already judged stay cached.
        """
        run = self._require()
        settings = self.settings
        if run.mode == "decision":
            settings = settings.for_decision_role("evaluation")

        def missing(sample: Sample) -> list[Criterion]:
            return [c for c in criteria if run.cells.get(c.id, {}).get(sample.id) is None]

        todo = [s for s in samples if missing(s)]
        if not todo:
            return
        await self._renders(todo)
        size = settings.judge_chunk
        chunks = [todo[i : i + size] for i in range(0, len(todo), size)]
        done = 0
        if progress:
            self._progress(label, 0, len(chunks))
            await self._checkpoint()

        async def one(chunk: list[Sample]) -> None:
            nonlocal done
            needed = [c for c in criteria if any(c in missing(s) for s in chunk)]
            cells = await judge(
                self.chat,
                run.prompt,
                chunk,
                needed,
                settings,
                run.output_format,
                run.mode,
                run.decision_context,
            )
            for criterion_id, column in cells.items():
                run.cells.setdefault(criterion_id, {}).update(column)
            done += 1
            if progress:
                self._progress(label, done, len(chunks))
            await self._checkpoint()

        results = await asyncio.gather(*(one(chunk) for chunk in chunks), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def _update(self) -> None:
        """
        Runs the update once per level: remove broken criteria, then propose for and admit
        criteria that explain the rejections the level's criteria still miss
        """
        run = self._require()
        if run.mode == "decision":
            # Only a job saved by an older version gets here: a Decision run keeps its criteria
            # fixed between batches, so it goes on to the next one
            run.round += 1
            run.log("round", settings=self._snapshot())
            await self._draft()
            return
        settings = self.run_settings
        run.phase = "updating"
        run.resume_phase = None
        levels = LEVELS
        evidence = {
            level: run.evidence(
                level, settings.coarse_window, settings.fine_window, settings.yes_window
            )
            for level in levels
        }
        seen = {s.id: s for pos, neg in evidence.values() for s in pos + neg}
        await self._fill(list(seen.values()), run.active(), "Judging the window")

        changed: dict[Level, bool] = {}
        targets: dict[Level, list[Sample]] = {}
        for level in levels:
            positives, negatives = evidence[level]
            self._remove(run, level, positives)
            # A hard no is the coarse level's to explain, so fine criteria never count for it
            scope = run.active("coarse") if level == "coarse" else run.active()
            targets[level] = unexplained(run.cells, scope, negatives)
            if targets[level] and len(positives) >= settings.min_positives:
                await self._admit(run, level, positives, targets[level])
            # Resuming this update may start with its coarse changes already persisted.
            changed[level] = any(
                criterion.level == level
                and criterion.source == "loop"
                and run.round in (criterion.added_round, criterion.removed_round)
                for criterion in run.criteria
            )
        for level in levels:
            positives, negatives = evidence[level]
            for criterion in run.active(level):
                criterion.history.append(
                    {
                        "round": run.round,
                        "violations": violations(run.cells, criterion, positives),
                        "positives": len(positives),
                        "explains": len(explains(run.cells, criterion, negatives)),
                        "negatives": len(negatives),
                    }
                )
        run.unexplained = [
            s.id for s in unexplained(run.cells, run.active("coarse"), evidence["coarse"][1])
        ]
        run.nitpicks = [s.id for s in unexplained(run.cells, run.active(), evidence["fine"][1])]
        quiet = not targets["coarse"] and not changed["coarse"]
        run.stable = run.stable + 1 if quiet else 0
        run.stable_fine = run.stable_fine + 1 if not changed["fine"] else 0
        run.progress = {}

        if min(run.stable, run.stable_fine) >= settings.stable_rounds:
            run.phase = "converged"
            run.log("converged", stable=run.stable, stable_fine=run.stable_fine)
            await self._checkpoint()
            return
        if run.round >= settings.max_rounds:
            run.phase = "converged"
            run.log("max_rounds")
            await self._checkpoint()
            return
        run.round += 1
        run.log("round", settings=self._snapshot())
        await self._draft()

    def _remove(self, run: Run, level: Level, positives: list[Sample]) -> list[Criterion]:
        """Step 1: remove the level's criteria that a positive in its window breaks."""
        removed = []
        for criterion in run.active(level):
            if criterion.source == "user":
                continue
            if necessary(run.cells, criterion, positives, self.settings.tolerance):
                continue
            criterion.status = "removed"
            criterion.removed_round = run.round
            removed.append(criterion)
            run.log(
                "removed",
                criterion=criterion.id,
                level=level,
                text=criterion.label,
                violations=violations(run.cells, criterion, positives),
                positives=len(positives),
            )
        return removed

    async def _admit(
        self, run: Run, level: Level, positives: list[Sample], targets: list[Sample]
    ) -> list[Criterion]:
        """
        Steps 3 to 5 for one level: propose, keep candidates no positive breaks, then admit every
        one that explains at least the level's support of the unexplained rejections

        Candidates are stored as pending first, so a resumed update judges them instead of
        asking for new ones
        """
        settings = self.settings
        decision = run.mode == "decision"
        support = settings.coarse_support if level == "coarse" else settings.fine_support
        pending = [c for c in run.criteria if c.status == "pending" and c.level == level]
        if decision and len(targets) < support and not pending:
            return []
        # A ban lasts while a positive that breaks the criterion is still in the evidence
        banned = [
            c
            for c in run.criteria
            if c.status in ("removed", "dropped")
            and c.level == level
            and c.broken
            and not necessary(run.cells, c, positives, settings.tolerance)
        ]
        if not pending:
            self._progress(
                "Proposing decision criteria" if decision else f"Proposing {level} criteria", 0, 1
            )
            await self._checkpoint()
            # Strong verdicts go first, so the limits never cut one
            shown_pos = sorted(positives, key=lambda s: not s.strong)[:PROPOSE_POSITIVES]
            negative_limit = max(PROPOSE_REJECTED, support) if decision else PROPOSE_REJECTED
            shown_neg = sorted(targets, key=lambda s: not (s.pinned or decision and s.hard))[
                :negative_limit
            ]
            await self._renders(shown_pos + shown_neg)
            proposer = settings.for_decision_role("inference") if decision else settings
            proposals = await propose(
                self.chat,
                run.prompt,
                shown_pos,
                shown_neg,
                run.criteria,
                proposer,
                run.output_format,
                level,
                banned,
                run.mode,
                run.decision_context,
            )
            for kind, text in proposals:
                live = [c for c in run.criteria if c.status in ("active", "pending")]
                if is_duplicate(kind, text, live + banned):
                    continue
                criterion = Criterion(
                    id=run.new_criterion_id(),
                    kind=kind,
                    text=text,
                    proposed_round=run.round,
                    status="pending",
                    level=level,
                )
                run.criteria.append(criterion)
                pending.append(criterion)
            run.log("proposed", level=level, criteria=[c.label for c in pending])
            await self._checkpoint()

        # 4. Necessity, newest positives first, dropping a candidate at its first break
        alive = list(pending)
        size = settings.judge_chunk
        for start in range(0, len(positives), size):
            if not alive:
                break
            await self._fill(positives[start : start + size], alive, "Checking candidates")
            judged = positives[: start + size]
            alive = [c for c in alive if necessary(run.cells, c, judged, settings.tolerance)]
        alive = [c for c in alive if necessary(run.cells, c, positives, settings.tolerance)]

        # 5. Admit every survivor with enough support, so a rival never crowds out a true one
        await self._fill(targets, alive, "Checking candidates")
        added = []
        for criterion in pending:
            hit = explains(run.cells, criterion, targets)
            if criterion not in alive:
                criterion.reason = "an accepted sample breaks it"
            elif len(hit) < support:
                criterion.reason = f"explains {len(hit)} of {len(targets)} rejections"
            else:
                criterion.status = "active"
                criterion.added_round = run.round
                added.append(criterion)
                run.log(
                    "added",
                    criterion=criterion.id,
                    level=level,
                    text=criterion.label,
                    explains=len(hit),
                )
                continue
            criterion.status = "dropped"
            run.log(
                "dropped", criterion=criterion.id, text=criterion.label, reason=criterion.reason
            )
        return added

    async def _finish(self) -> None:
        """
        Infers a Decision run's policy from every rating given so far, then ends the run

        Every rated decision counts, from earlier batches and the rated part of the current one;
        unrated ones do not. The candidates are the starter hypotheses, any criteria an older
        version learned, and new proposals from the ratings. A candidate enters the policy only
        when no agreed decision rules it out and it explains at least the support of
        disagreements, so sparse ratings give an empty policy with its reason, never a guess
        Candidates are stored as pending before they are judged, so a resumed finish judges them
        instead of asking for new ones
        """
        run = self._require()
        run.phase = "finishing"
        run.resume_phase = None
        # Cards reserved for a batch that never arrived were never shown, so they are dropped
        run.samples = [s for s in run.samples if s.ready or s.error]
        positives, negatives = run.judgments()
        reason = ""
        if not any(c.status == "pending" for c in run.criteria):
            reason = self._sparse(positives, negatives)
            if reason:
                for criterion in run.active():
                    criterion.status = "dropped"
                    criterion.reason = f"not confirmed: {reason}"
                    run.log("dropped", criterion=criterion.id, text=criterion.label, reason=reason)
            else:
                await self._propose_final(run, positives, negatives)
        candidates = [c for c in run.criteria if c.status == "pending"]
        if candidates:
            await self._admit(run, "coarse", positives, negatives)
        for criterion in candidates:
            if criterion.status == "active":
                criterion.history.append(
                    {
                        "round": run.round,
                        "violations": violations(run.cells, criterion, positives),
                        "positives": len(positives),
                        "explains": len(explains(run.cells, criterion, negatives)),
                        "negatives": len(negatives),
                    }
                )
        if not run.active() and not reason:
            reason = NONE_SUPPORTED
        run.ending.update(
            rated=len(positives) + len(negatives), agreed=len(positives), reason=reason
        )
        run.phase = "ended"
        run.progress = {}
        run.log("ended", outcome="converged", criteria=[c.label for c in run.active()])
        await self._checkpoint()

    def _sparse(self, positives: list[Sample], negatives: list[Sample]) -> str:
        """Why the ratings cannot support any criterion, or '' when they might."""
        least = self.settings.min_positives
        if not positives and not negatives:
            return NOTHING_RATED
        if not negatives:
            return NO_DISAGREEMENT
        if len(positives) < least:
            return NO_AGREEMENT if least == 1 else TOO_FEW_AGREED.format(least)
        return ""

    async def _propose_final(
        self, run: Run, positives: list[Sample], negatives: list[Sample]
    ) -> None:
        """Asks for criteria from every rating, then makes them and the live ones candidates."""
        settings = self.settings
        self._progress("Inferring decision criteria", 0, 1)
        await self._checkpoint()
        # Strong verdicts go first, so the limits never cut one
        shown_pos = sorted(positives, key=lambda s: not s.strong)[:PROPOSE_POSITIVES]
        limit = max(PROPOSE_REJECTED, settings.coarse_support)
        shown_neg = sorted(negatives, key=lambda s: not (s.pinned or s.hard))[:limit]
        proposals = await propose(
            self.chat,
            run.prompt,
            shown_pos,
            shown_neg,
            run.criteria,
            settings.for_decision_role("inference"),
            run.output_format,
            "coarse",
            [],
            run.mode,
            run.decision_context,
        )
        # No await from here on, so a resumed finish sees every candidate or none
        live = run.active()
        made = []
        for kind, text in proposals:
            if is_duplicate(kind, text, live + made):
                continue
            made.append(
                Criterion(
                    id=run.new_criterion_id(),
                    kind=kind,
                    text=text,
                    proposed_round=run.round,
                    status="pending",
                )
            )
        for criterion in live:
            criterion.status = "pending"
        run.criteria.extend(made)
        run.log("proposed", level="coarse", criteria=[c.label for c in made])
        await self._checkpoint()
