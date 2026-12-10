"""
The update rules over the cached table, with no LLM: necessity, unexplained rejections, support

A criterion is followed when a must property is present or a must_not property is absent
Accepted samples decide whether a criterion is necessary, rejected ones only whether it is useful
"""

from collections.abc import Mapping

from evalfinity.state import Criterion, Sample

Cells = Mapping[str, Mapping[str, bool | None]]


def has(cells: Cells, criterion: Criterion, sample: Sample) -> bool | None:
    """Whether the judge saw the property in the sample, None when unjudged or failed."""
    return cells.get(criterion.id, {}).get(sample.id)


def follows(cells: Cells, criterion: Criterion, sample: Sample) -> bool | None:
    """
    Whether the sample follows the criterion

    Args:
        cells: Criterion id to sample id to whether the property is present.
        criterion: The criterion.
        sample: The sample.

    Returns:
        True when followed, False when broken, None when the cell is missing.
    """
    present = has(cells, criterion, sample)
    if present is None:
        return None
    return present if criterion.kind == "must" else not present


def violations(cells: Cells, criterion: Criterion, positives: list[Sample]) -> int:
    """Count the accepted samples that break the criterion; a missing cell counts as no break."""
    return sum(1 for s in positives if follows(cells, criterion, s) is False)


def necessary(
    cells: Cells, criterion: Criterion, positives: list[Sample], tolerance: float
) -> bool:
    """
    Whether the accepted samples allow the criterion

    Args:
        cells: The judge table.
        criterion: The criterion.
        positives: The accepted samples in the window.
        tolerance: The share of accepted samples allowed to break it.

    Returns:
        True when no hard or pinned yes, and at most tolerance x len(positives) of them, break it.
    """
    if any(s.strong and follows(cells, criterion, s) is False for s in positives):
        return False
    return violations(cells, criterion, positives) <= tolerance * len(positives)


def predicted(cells: Cells, criteria: list[Criterion], sample: Sample) -> bool:
    """Whether the criteria accept the sample; a missing cell never rejects it."""
    return all(follows(cells, c, sample) is not False for c in criteria)


def unexplained(cells: Cells, criteria: list[Criterion], negatives: list[Sample]) -> list[Sample]:
    """The rejected samples that every criterion accepts, the counterexamples to sufficiency."""
    return [s for s in negatives if predicted(cells, criteria, s)]


def explains(cells: Cells, criterion: Criterion, targets: list[Sample]) -> list[Sample]:
    """The rejected samples the criterion rejects."""
    return [s for s in targets if follows(cells, criterion, s) is False]


def is_duplicate(kind: str, text: str, criteria: list[Criterion]) -> bool:
    """Whether a proposal repeats an existing criterion word for word, ignoring case."""

    def norm(value: str) -> str:
        return " ".join("".join(ch for ch in value.lower() if ch.isalnum() or ch.isspace()).split())

    return any(c.kind == kind and norm(c.text) == norm(text) for c in criteria)
