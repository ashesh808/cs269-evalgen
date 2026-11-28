"""
Tests the per-criterion score, its two error weights, the decay, and the stop rule
"""

from evalloop.config import LoopSettings
from evalloop.scoring import converged, is_duplicate, tally
from evalloop.state import Criterion, Run, Sample


def graded(sid: str, round_: int, verdict: bool) -> Sample:
    return Sample(id=sid, round=round_, text="x", verdict=verdict)


def test_perfect_agreement_scores_high_but_below_one() -> None:
    samples = [graded("a", 1, True), graded("b", 1, False)]
    cells = {"c": {"a": True, "b": False}}
    result = tally("c", samples, cells, 1, LoopSettings())
    assert result.agree == 2
    assert 0.5 < result.score < 1


def test_no_evidence_scores_half() -> None:
    assert tally("c", [graded("a", 1, True)], {}, 1, LoopSettings()).score == 0.5


def test_accepted_violation_costs_more_than_rejected_follow() -> None:
    settings = LoopSettings(accept_violation_weight=2.0, reject_follow_weight=1.0)
    violation = tally("c", [graded("a", 1, True)], {"c": {"a": False}}, 1, settings)
    follow = tally("c", [graded("a", 1, False)], {"c": {"a": True}}, 1, settings)
    assert violation.accept_violation == 1 and follow.reject_follow == 1
    assert violation.score < follow.score


def test_decay_lets_recent_verdicts_dominate() -> None:
    samples = [graded("old", 1, True), graded("new", 5, True)]
    cells = {"c": {"old": False, "new": True}}
    fast = tally("c", samples, cells, 5, LoopSettings(decay=0.5))
    never = tally("c", samples, cells, 5, LoopSettings(decay=1.0))
    assert fast.score > never.score
    assert fast.accept_violation == 0.5**4


def test_ungraded_failed_and_unjudged_samples_are_skipped() -> None:
    samples = [
        Sample(id="u", round=1, text="x"),
        Sample(id="f", round=1, error="boom", verdict=True),
        graded("j", 1, True),
    ]
    cells = {"c": {"u": False, "f": False, "j": None}}
    result = tally("c", samples, cells, 1, LoopSettings())
    assert (result.agree, result.accept_violation, result.reject_follow) == (0, 0, 0)


def test_converged_needs_min_rounds_and_every_score_above_threshold() -> None:
    run = Run(prompt="p", output_format="svg", round=2)
    run.criteria = [Criterion("c1", "must", "a", 1), Criterion("c2", "must_not", "b", 1)]
    settings = LoopSettings(min_rounds=2, stop_threshold=0.8)
    assert converged(run, {"c1": 0.9, "c2": 0.85}, settings)
    assert not converged(run, {"c1": 0.9, "c2": 0.8}, settings)
    run.round = 1
    assert not converged(run, {"c1": 0.9, "c2": 0.85}, settings)


def test_converged_never_with_no_active_criteria() -> None:
    assert not converged(Run(prompt="p", output_format="svg", round=5), {}, LoopSettings())


def test_duplicates_ignore_case_and_punctuation_but_not_kind() -> None:
    existing = [Criterion("c1", "must", "A round, orange outline.", 1, status="dropped")]
    assert is_duplicate("must", "a round orange outline", existing)
    assert not is_duplicate("must_not", "a round orange outline", existing)
