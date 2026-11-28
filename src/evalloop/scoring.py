"""
Scores each criterion in (0, 1) from the human verdicts and the judge's table, with recency decay

An accepted sample breaking a criterion counts against it harder than a rejected one following it
The prior keeps every score strictly inside (0, 1) and a criterion with no evidence at 0.5
"""

from collections.abc import Mapping
from dataclasses import dataclass

from evalloop.config import LoopSettings
from evalloop.state import Criterion, Run, Sample

# New criteria skip samples weighted below this, about ten rounds back at the default decay
MIN_WEIGHT = 0.1


@dataclass(frozen=True)
class Tally:
    agree: float
    accept_violation: float
    reject_follow: float
    score: float

    def to_dict(self) -> dict[str, float]:
        """The tally as rounded JSON numbers."""
        return {
            "agree": round(self.agree, 4),
            "accept_violation": round(self.accept_violation, 4),
            "reject_follow": round(self.reject_follow, 4),
            "score": round(self.score, 4),
        }


def weight(sample: Sample, current_round: int, decay: float) -> float:
    """
    Weighs a sample by how many rounds ago it was drafted

    Args:
        sample: The sample.
        current_round: The round being scored.
        decay: The weight kept per round of age.

    Returns:
        decay to the power of the sample's age in rounds.
    """
    return decay ** max(0, current_round - sample.round)


def tally(
    criterion_id: str,
    samples: list[Sample],
    cells: Mapping[str, Mapping[str, bool | None]],
    current_round: int,
    settings: LoopSettings,
) -> Tally:
    """
    Sums the decayed agreement and the two kinds of disagreement for one criterion

    Uses score = (agree + prior) / (agree + w1 * accept_violation + w2 * reject_follow + 2 * prior)

    Args:
        criterion_id: The criterion's column in the table.
        samples: Every sample of the run, ungraded and failed ones skipped.
        cells: The table, criterion id to sample id to whether the sample follows it.
        current_round: The round being scored, for the decay.
        settings: The weights, decay and prior.

    Returns:
        The weighted counts and the score.
    """
    column = cells.get(criterion_id, {})
    agree = violation = follow = 0.0
    for sample in samples:
        follows = column.get(sample.id)
        if not sample.usable or follows is None:
            continue
        w = weight(sample, current_round, settings.decay)
        if sample.verdict == follows:
            agree += w
        elif sample.verdict:
            violation += w
        else:
            follow += w
    prior = settings.score_prior
    penalty = settings.accept_violation_weight * violation + settings.reject_follow_weight * follow
    return Tally(agree, violation, follow, (agree + prior) / (agree + penalty + 2 * prior))


def converged(run: Run, scores: dict[str, float], settings: LoopSettings) -> bool:
    """
    Decides whether the loop can stop after the current round's update

    Args:
        run: The run, after this round's additions and removals.
        scores: The latest score of each active criterion.
        settings: The minimum round count and the stop threshold.

    Returns:
        True when enough rounds ran and every active criterion scores above the threshold.
    """
    active = run.active()
    if run.round < settings.min_rounds or not active:
        return False
    return all(scores[criterion.id] > settings.stop_threshold for criterion in active)


def worth_judging(sample: Sample, current_round: int, settings: LoopSettings) -> bool:
    """
    Says whether a sample still carries enough weight to judge a new criterion on

    Args:
        sample: The sample.
        current_round: The round being scored.
        settings: The decay.

    Returns:
        True for a usable sample weighted at least MIN_WEIGHT.
    """
    return sample.usable and weight(sample, current_round, settings.decay) >= MIN_WEIGHT


def is_duplicate(kind: str, text: str, criteria: list[Criterion]) -> bool:
    """
    Says whether a proposed criterion repeats one the run already has, in any status

    Args:
        kind: must or must_not.
        text: The proposed property.
        criteria: Every criterion of the run.

    Returns:
        True when the same kind and text, ignoring case and punctuation, already exist.
    """

    def norm(value: str) -> str:
        return " ".join("".join(ch for ch in value.lower() if ch.isalnum() or ch.isspace()).split())

    return any(c.kind == kind and norm(c.text) == norm(text) for c in criteria)
