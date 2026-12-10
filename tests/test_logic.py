"""
Tests the boolean update rules on hand-built tables
"""

from evalfinity.logic import explains, follows, necessary, predicted, unexplained
from evalfinity.state import Criterion, Run, Sample

MUST = Criterion("c1", "must", "a circle", 1)
MUST_NOT = Criterion("c2", "must_not", "text", 1)


def samples(*verdicts: bool) -> list[Sample]:
    return [
        Sample(id=f"s{i}", round=1, text="x", verdict=v, ready=True) for i, v in enumerate(verdicts)
    ]


def test_follows_reads_presence_by_kind() -> None:
    s1, s2 = samples(True, True)
    cells = {"c1": {"s0": True, "s1": False}, "c2": {"s0": True}}
    assert follows(cells, MUST, s1) is True and follows(cells, MUST, s2) is False
    assert follows(cells, MUST_NOT, s1) is False and follows(cells, MUST_NOT, s2) is None


def test_necessary_allows_a_tolerance_of_breaks() -> None:
    positives = samples(True, True, True, True)
    cells = {"c1": {"s0": True, "s1": True, "s2": True, "s3": False}}
    assert not necessary(cells, MUST, positives, 0.0)
    assert necessary(cells, MUST, positives, 0.25)


def test_unexplained_keeps_rejections_every_criterion_accepts() -> None:
    negatives = samples(False, False)
    cells = {"c1": {"s0": True, "s1": False}, "c2": {"s0": False, "s1": False}}
    assert [s.id for s in unexplained(cells, [MUST, MUST_NOT], negatives)] == ["s0"]
    assert predicted(cells, [MUST, MUST_NOT], negatives[0])


def test_explains_counts_rejections_the_criterion_rejects() -> None:
    targets = samples(False, False, False)
    cells = {"c2": {"s0": True, "s1": True, "s2": False}}
    assert [s.id for s in explains(cells, MUST_NOT, targets)] == ["s0", "s1"]


def test_evidence_splits_levels_and_windows() -> None:
    run = Run(prompt="p", output_format="svg", round=3)
    kinds = {"hn": (False, True), "n": (False, False), "y": (True, False), "hy": (True, True)}
    for round_ in (1, 2, 3):
        for name, (verdict, hard) in kinds.items():
            run.samples.append(
                Sample(
                    id=f"r{round_}{name}",
                    round=round_,
                    text="x",
                    verdict=verdict,
                    hard=hard,
                    ready=True,
                )
            )
    pos, neg = run.evidence("coarse", 1, 1, 0)
    assert {s.id for s in neg} == {"r3hn", "r2hn"}
    assert {s.id for s in pos} == {f"r{r}{n}" for r in (2, 3) for n in ("n", "y", "hy")}
    pos, neg = run.evidence("fine", 2, 1, 0)
    assert {s.id for s in neg} == {"r3n", "r2n"}
    assert {s.id for s in pos} == {"r3y", "r3hy"}
    run.samples[0].pinned = True
    assert "r1hn" in {s.id for s in run.evidence("coarse", 0, 0, 0)[1]}


def test_a_hard_yes_overrides_the_tolerance() -> None:
    positives = samples(True, True, True, True)
    positives[3].pinned = True
    cells = {"c1": {"s0": True, "s1": True, "s2": True, "s3": False}}
    assert not necessary(cells, MUST, positives, 0.25)
