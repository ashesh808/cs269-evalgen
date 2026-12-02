# Decision Loop algorithm

Decision Loop learns a policy for a task from ratings on hypothetical decisions. A sample describes
a situation and one proposed action. The user rates the action in that situation. Each round uses
the ratings to revise a single set of decision criteria, then generates further cases to test them.

## Model

A criterion describes a property of a decision in context. A `must` requires the property and a
`must_not` prohibits it. The evaluation model checks each property independently using the scenario
and the proposed action. It never sees the user's rating. Optional action details displayed in the
card are excluded from the text used to learn or judge criteria.

```text
follows(sample, criterion):
    present = judge_table[criterion, sample]
    if present is unknown: return unknown
    if criterion.kind == "must": return present
    return not present

predicted_acceptance(sample, criteria):
    return no criterion has follows(sample, criterion) == false
```

A missing judgment contributes neither a violation nor support for a criterion. The inference
model proposes criteria from rated examples. The controller decides which ones enter the policy
using the evaluation model's judgments and the rules below.

## Evidence

Both kinds of Yes are positive evidence, and both kinds of No are negative evidence. An agreement
and a disagreement stay in the same evidence window. Pinned ratings remain in evidence when the
window moves. The setting is called `coarse_window` in the code and **Evidence window** in Decision
Loop. A setting of five includes the current round and the previous five rounds.

| Rating | How it counts |
| --- | --- |
| Hard Yes | Positive. Any criterion it violates fails the acceptance check. |
| Yes | Positive. Violations count against the configured tolerance. A criterion must hold on every pinned Yes. |
| No | Negative. A criterion explains it when the decision violates that criterion. |
| Hard No | Negative. It is prioritized in the examples sent to the models and counts once toward support. |

```text
evidence(round):
    window = scored samples where pinned or sample.round >= round - coarse_window
    return (Yes and Hard Yes samples, No and Hard No samples), newest first

compatible_with_acceptances(criterion, positives):
    breaks = positives where follows(sample, criterion) == false
    return breaks contains no Hard Yes or pinned Yes
       and count(breaks) <= tolerance * count(positives)

unexplained(criteria, negatives):
    return negatives where predicted_acceptance(sample, criteria) is true
```

## One round

### 1. Generate the cards

The scenario model receives the task, active criteria, and up to six examples from each side of the
evidence window. Pinned or strong ratings take priority within those examples. It returns families
of up to four cards. Each family consists of a baseline and patches that change one value at a time
relative to that baseline. For example, one card can change the delivery price while keeping the
options and proposed order fixed.

The controller validates the whole family, including a 10-word title limit, an 80-word visible
scenario limit, matching metrics for comparable options, and distinct patches. Invalid families
can be retried. Cards that violate active criteria remain available for rating so the user can
confirm or challenge those criteria. The first two rounds prompt for a simple trade-off. Later
rounds can test how several pieces of context interact.

### 2. Collect ratings and update the criteria

The update starts after the user rates all visible cards in the round and submits them.

```text
update(round):
    positives, negatives = evidence(round)
    fill missing judgments for active criteria on positives and negatives

    remove learned criteria incompatible with the current positives
    targets = unexplained(active_criteria, negatives)

    if count(positives) >= min_positives and targets is not empty:
        candidates = pending candidates, if resuming
        if no pending candidates and count(targets) >= coarse_support:
            candidates = propose from bounded examples of positives and targets
            discard duplicates of active, pending, or currently banned criteria
        for criterion in candidates:
            judge positives in newest-first chunks
            drop the criterion if the acceptance check fails at any chunk
            if it survives:
                judge the original targets
                admit it if it breaks at least coarse_support targets, otherwise drop it

    update criterion history and recompute unexplained negatives
    quiet = no original targets and no criterion added or removed this round
    stable = stable + 1 if quiet else 0
```

`coarse_support` is **Minimum disagreements** in the Decision Loop settings. Every surviving
candidate is scored against the same targets from before admission, so admitting one does not
reduce the measured support of another. With defaults, a new criterion needs at least one
agreement in evidence and must explain at least two disagreements. The set can stay empty when
ratings are one-sided, evidence is sparse, or candidates fail the checks.

A removed or dropped criterion contradicted by positive evidence is barred from being proposed
again while the cached judgments still contradict it under the current window and tolerance.
Candidates are saved as pending so a resumed update can finish judging them. Judgments are cached
by sample and criterion.

## Ending a run

The run converges when there is at least one active criterion and the configured number of quiet
rounds has passed. Otherwise it can end at the round limit or when the user finishes manually. The
manual finish keeps the criteria already learned and saves any closing note separately. The policy
export contains active criteria and the reason the run ended. It records preferences for the task.
External actions require their own authorization.

## Task setup

In builds with **Task setup**, the run fixes a one-time or recurring scope, the fields available
from each simulated source, and facts supplied by the user. The generator separates scope from
input access. A one-time request explores how to carry out the given task. A recurring responsibility
also explores whether to act on each occasion. Code validates source and field labels and keeps
user-supplied facts fixed across variants. The prompts guide the model to base actions on those
inputs and treat unavailable information as unknown. The same evidence and update rules apply.

## Implementation

- [Scenario validation and controlled variations](../src/evalloop/scenario.py)
- [Generation, inference, and evaluation calls](../src/evalloop/steps.py)
- [Evidence selection](../src/evalloop/state.py) and [criterion checks](../src/evalloop/logic.py)
- [Round updates and stopping](../src/evalloop/loop.py) and [policy export](../src/evalloop/export.py)
