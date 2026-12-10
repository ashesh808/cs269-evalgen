"""
Holds one run: its samples, criteria and the samples x criteria table of judge verdicts

A cell records whether a sample has a criterion's property, so must and must_not share one table
Criteria are never deleted, a removed or dropped one keeps its column so the table stays auditable
"""

import dataclasses
import time
from dataclasses import dataclass, field
from typing import Literal, NotRequired, TypedDict

Kind = Literal["must", "must_not"]
Level = Literal["coarse", "fine"]
Status = Literal["active", "removed", "dropped", "pending"]
Phase = Literal[
    "drafting", "grading", "updating", "finishing", "converged", "stopped", "error", "ended"
]
# starter: a Decision Loop hypothesis written before any rating; it steers which situations are
# generated and enters the policy only if the ratings confirm it when the person finishes
Source = Literal["loop", "user", "starter"]
Mode = Literal["design", "decision"]

MODES: tuple[Mode, ...] = ("design", "decision")

# Phases with work in flight, which a server restart cannot resume mid-way
BUSY: tuple[str, ...] = ("drafting", "updating", "finishing")


def decision_text(situation: str, decision: str) -> str:
    """The canonical text of a Decision Loop sample, as the judge, proposer and exports read it."""
    return f"Situation:\n{situation.strip()}\n\nDecision:\n{decision.strip()}"


class Fact(TypedDict):
    """
    One label/value fact a rater reads

    source names the enabled source (or 'Provided by you') it is a reading of; legacy cards lack it
    """

    label: str
    value: str
    source: NotRequired[str]


class Option(TypedDict):
    """One alternative, described by the same ordered metric labels as its siblings."""

    label: str
    facts: list[Fact]
    source: NotRequired[str]


class ContextSource(TypedDict):
    """One simulated source of information the agent may read, and the fields it offers."""

    name: str
    fields: list[str]


class ContextFact(TypedDict):
    """One fact the person states themselves; it reaches cards verbatim, never from a model."""

    label: str
    value: str


class DecisionContext(TypedDict):
    """
    What a Decision Loop run is about and what the agent may know and do

    scope: one_time is a direct task asked now; recurring is a standing duty the person opted into
    sources: simulated sources the generator may take readings from; [] means none
    facts: facts from existing setups or API clients, injected into every card unchanged
    actions: available action names; an empty or missing list defers to the request
    """

    scope: Literal["one_time", "recurring"]
    sources: list[ContextSource]
    facts: list[ContextFact]
    actions: NotRequired[list[str]]


class Scenario(TypedDict):
    """
    A compact hypothetical decision, as saved and as the UI reads it

    unknown and detail are empty strings when absent; detail is shown only on demand and never
    reaches the judge or proposer
    """

    title: str
    facts: list[Fact]
    options: list[Option]
    unknown: str
    action: str
    detail: str


@dataclass
class Sample:
    id: str
    round: int
    text: str = ""
    error: str | None = None
    verdict: bool | None = None
    graded_at: float | None = None
    render: str | None = None
    created_at: float = field(default_factory=time.time)
    ready: bool = False
    hard: bool = False
    pinned: bool = False
    filtered: list[str] = field(default_factory=list)
    probe: str | None = None
    situation: str = ""
    decision: str = ""
    # Structured card of a compact scenario; None for legacy prose samples
    scenario: Scenario | None = None

    @property
    def strong(self) -> bool:
        """A hard yes or a pinned yes, which no criterion may break."""
        return bool(self.verdict) and (self.hard or self.pinned)

    @property
    def usable(self) -> bool:
        """A sample counts once it was shown to the human and has a verdict."""
        return self.error is None and self.ready and self.verdict is not None


@dataclass
class Criterion:
    id: str
    kind: Kind
    text: str
    proposed_round: int
    status: Status = "active"
    level: Level = "coarse"
    source: Source = "loop"
    added_round: int | None = None
    removed_round: int | None = None
    reason: str | None = None
    probes: int = 0
    history: list[dict[str, int]] = field(default_factory=list)

    @property
    def broken(self) -> bool:
        """Whether a positive broke it, which rules it out while that positive still counts."""
        return self.status == "removed" or self.reason == "an accepted sample breaks it"

    @property
    def label(self) -> str:
        """The criterion as the drafter reads it."""
        return f"{'Must' if self.kind == 'must' else 'Must not'}: {self.text}"


@dataclass
class Run:
    prompt: str
    output_format: str
    number: int = 1
    round: int = 1
    phase: Phase = "drafting"
    resume_phase: Phase | None = None
    samples: list[Sample] = field(default_factory=list)
    criteria: list[Criterion] = field(default_factory=list)
    cells: dict[str, dict[str, bool | None]] = field(default_factory=dict)
    events: list[dict[str, object]] = field(default_factory=list)
    progress: dict[str, object] = field(default_factory=dict)
    error: str | None = None
    stable: int = 0
    stable_fine: int = 0
    ending: dict[str, object] = field(default_factory=dict)
    unexplained: list[str] = field(default_factory=list)
    nitpicks: list[str] = field(default_factory=list)
    next_sample: int = 0
    next_criterion: int = 0
    created_at: float = field(default_factory=time.time)
    mode: Mode = "design"
    # Fixed for the run's lifetime; None for design runs and for Decision runs saved before it
    decision_context: DecisionContext | None = None
    # A Decision run's policy header, written with its starter criteria; empty for older runs
    domain: str = ""
    objective: str = ""

    def round_samples(self, round_: int | None = None) -> list[Sample]:
        """
        Lists the samples drafted in one round

        Args:
            round_: The round, the current one when None.

        Returns:
            The samples in draft order.
        """
        target = self.round if round_ is None else round_
        return [sample for sample in self.samples if sample.round == target]

    def evidence(
        self, level: Level, k_coarse: int, k_fine: int, k_yes: int
    ) -> tuple[list[Sample], list[Sample]]:
        """
        Splits the graded samples into one level's positives and negatives, each inside its window

        At the coarse level only a hard no is negative, since a soft no says the design is the
        right kind; the fine level ignores hard nos, as the coarse level explains them
        A standard only tightens, so at the fine level every yes, hard or soft, expires first; a
        hard yes is the best so far, not the best for good, and only a pin never expires
        A Decision Loop has one level and no such split: every agreement is a positive and every
        disagreement, soft or hard, a negative, both inside the same k_coarse window and both kept
        by a pin, since preferences need not tighten over rounds

        Args:
            level: coarse or fine.
            k_coarse: Rounds any coarse verdict still counts.
            k_fine: Rounds a soft no still counts at the fine level.
            k_yes: Rounds a yes or hard yes still counts at the fine level.

        Returns:
            The positives and the negatives, newest first.
        """

        def keep(sample: Sample, k: int) -> bool:
            return sample.pinned or sample.round >= self.round - k

        graded = sorted(
            (s for s in self.samples if s.usable),
            key=lambda s: (s.round, s.created_at),
            reverse=True,
        )
        if self.mode == "decision":
            positives = [s for s in graded if s.verdict and keep(s, k_coarse)]
            negatives = [s for s in graded if not s.verdict and keep(s, k_coarse)]
            return positives, negatives
        if level == "coarse":
            positives = [s for s in graded if (s.verdict or not s.hard) and keep(s, k_coarse)]
            negatives = [s for s in graded if not s.verdict and s.hard and keep(s, k_coarse)]
            return positives, negatives
        positives = [s for s in graded if s.verdict and keep(s, k_yes)]
        negatives = [s for s in graded if not s.verdict and not s.hard and keep(s, k_fine)]
        return positives, negatives

    def judgments(self) -> tuple[list[Sample], list[Sample]]:
        """
        Every rated Decision Loop sample of the run, regardless of round or window

        A shown sample without a rating, and anything never shown, is left out

        Returns:
            The agreed and the disagreed samples, newest first.
        """
        graded = sorted(
            (s for s in self.samples if s.usable),
            key=lambda s: (s.round, s.created_at),
            reverse=True,
        )
        return [s for s in graded if s.verdict], [s for s in graded if not s.verdict]

    def active(self, level: Level | None = None) -> list[Criterion]:
        """The criteria the drafter currently follows, of one level or both."""
        return [
            c for c in self.criteria if c.status == "active" and (level is None or c.level == level)
        ]

    def sample(self, sample_id: str) -> Sample:
        """
        Finds a sample by id

        Raises:
            KeyError: No sample has that id.
        """
        for sample in self.samples:
            if sample.id == sample_id:
                return sample
        raise KeyError(sample_id)

    def new_sample(self) -> Sample:
        """Create an empty sample in the current round with the next free id."""
        self.next_sample += 1
        sample = Sample(id=f"s{self.next_sample}", round=self.round)
        self.samples.append(sample)
        return sample

    def new_criterion_id(self) -> str:
        """Reserve the next free criterion id."""
        self.next_criterion += 1
        return f"c{self.next_criterion}"

    def log(self, kind: str, **detail: object) -> None:
        """
        Appends one event to the run's history

        Args:
            kind: What happened, such as added, removed or round.
            detail: Whatever describes it.
        """
        self.events.append({"time": time.time(), "round": self.round, "kind": kind, **detail})

    def to_dict(self, renders: bool = True) -> dict[str, object]:
        """
        Serializes the run to plain JSON types

        Args:
            renders: Whether to include the PNG renders, which dominate the size.

        Returns:
            The run as a dict.
        """
        data = dataclasses.asdict(self)
        for sample, raw in zip(self.samples, data["samples"], strict=True):
            raw["usable"] = sample.usable
            if not renders:
                raw["render"] = None
                raw["has_render"] = sample.render is not None
        return data


def from_dict(data: dict[str, object]) -> Run:
    """
    Rebuilds a run saved with Run.to_dict

    Args:
        data: The saved dict.

    Returns:
        The run, with derived keys dropped.
    """
    raw = dict(data)
    sample_keys = {f.name for f in dataclasses.fields(Sample)}
    criterion_keys = {f.name for f in dataclasses.fields(Criterion)}
    samples = []
    for item in raw.pop("samples", []):  # type: ignore[union-attr]
        sample = Sample(**{k: v for k, v in item.items() if k in sample_keys})
        if not isinstance(sample.scenario, dict):
            sample.scenario = None
        # Runs saved before filtering showed every clean draft, and a pin there was a hard verdict
        if "ready" not in item:
            sample.ready = sample.error is None and bool(sample.text)
        if "hard" not in item:
            sample.hard = sample.pinned
        samples.append(sample)
    criteria = [
        Criterion(**{k: v for k, v in item.items() if k in criterion_keys})
        for item in raw.pop("criteria", [])  # type: ignore[union-attr]
    ]
    run_keys = {f.name for f in dataclasses.fields(Run)}
    fields = {k: v for k, v in raw.items() if k in run_keys}
    if fields.get("mode") not in MODES:
        fields["mode"] = "design"
    if not isinstance(fields.get("decision_context"), dict):
        fields["decision_context"] = None
    for name in ("domain", "objective"):
        if not isinstance(fields.get(name), str):
            fields[name] = ""
    return Run(**fields, samples=samples, criteria=criteria)  # type: ignore[arg-type]
