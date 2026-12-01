"""
Holds one run: its samples, criteria and the samples x criteria table of judge verdicts

Criteria are never deleted, a removed or dropped one keeps its column so the table stays auditable
"""

import dataclasses
import time
from dataclasses import dataclass, field
from typing import Literal

Kind = Literal["must", "must_not"]
Status = Literal["active", "removed", "dropped"]
Phase = Literal["drafting", "grading", "updating", "converged", "stopped", "error"]

# Phases with work in flight, which a server restart cannot resume mid-way
BUSY: tuple[str, ...] = ("drafting", "updating")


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

    @property
    def usable(self) -> bool:
        """A sample counts once it drafted cleanly and has a verdict."""
        return self.error is None and self.verdict is not None


@dataclass
class Criterion:
    id: str
    kind: Kind
    text: str
    proposed_round: int
    status: Status = "active"
    added_round: int | None = None
    removed_round: int | None = None
    scores: list[dict[str, float | int]] = field(default_factory=list)

    @property
    def score(self) -> float | None:
        """The latest score, None before the first update."""
        return float(self.scores[-1]["score"]) if self.scores else None

    @property
    def label(self) -> str:
        """The criterion as the drafter and judge read it."""
        return f"{'Must' if self.kind == 'must' else 'Must not'}: {self.text}"


@dataclass
class Run:
    prompt: str
    output_format: str
    round: int = 1
    phase: Phase = "drafting"
    resume_phase: Phase | None = None
    samples: list[Sample] = field(default_factory=list)
    criteria: list[Criterion] = field(default_factory=list)
    cells: dict[str, dict[str, bool | None]] = field(default_factory=dict)
    events: list[dict[str, object]] = field(default_factory=list)
    progress: dict[str, object] = field(default_factory=dict)
    error: str | None = None
    next_sample: int = 0
    next_criterion: int = 0
    created_at: float = field(default_factory=time.time)
    criteria_only: bool = False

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

    def active(self) -> list[Criterion]:
        """The criteria the drafter currently follows."""
        return [criterion for criterion in self.criteria if criterion.status == "active"]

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
            The run as a dict, with each criterion's latest score added.
        """
        data = dataclasses.asdict(self)
        for sample, raw in zip(self.samples, data["samples"], strict=True):
            raw["usable"] = sample.usable
            if not renders:
                raw["render"] = None
                raw["has_render"] = sample.render is not None
        for criterion, raw in zip(self.criteria, data["criteria"], strict=True):
            raw["score"] = criterion.score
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
    samples = [
        Sample(**{k: v for k, v in item.items() if k in sample_keys})
        for item in raw.pop("samples", [])  # type: ignore[union-attr]
    ]
    criteria = [
        Criterion(**{k: v for k, v in item.items() if k in criterion_keys})
        for item in raw.pop("criteria", [])  # type: ignore[union-attr]
    ]
    run_keys = {f.name for f in dataclasses.fields(Run)}
    fields = {k: v for k, v in raw.items() if k in run_keys}
    return Run(**fields, samples=samples, criteria=criteria)  # type: ignore[arg-type]
