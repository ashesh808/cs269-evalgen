# Decision Loop algorithm

Decision Loop learns a policy for a task from ratings on hypothetical decisions. A sample describes
a situation and one proposed action. At the start of a run, the inference model names the domain,
writes an objective, and generates up to four starter criteria from the task. The same starter
criteria guide scenario generation throughout grading.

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
```

A missing judgment contributes neither a violation nor support for a criterion. The inference
model proposes criteria from rated examples. The controller decides which ones enter the policy
using the evaluation model's judgments and the rules below.

## Evidence

Both kinds of Yes are positive evidence, and both kinds of No are negative evidence. The final
policy uses the latest rating on each graded decision from the whole run, including any ratings
from the current batch. Users can revise earlier ratings in the table.

| Rating | How it counts |
| --- | --- |
| Hard Yes | Positive. Any criterion it violates fails the acceptance check. |
| Yes | Positive. Violations count against the configured tolerance. A criterion must hold on every pinned Yes. |
| No | Negative. A criterion explains it when the decision violates that criterion. |
| Hard No | Negative. It is prioritized in the examples sent to the models and counts once toward support. |

```text
compatible_with_acceptances(criterion, positives):
    breaks = positives where follows(sample, criterion) == false
    return breaks contains no Hard Yes or pinned Yes
       and count(breaks) <= tolerance * count(positives)
```

## Generate and rate each batch

The scenario model receives the task, the starter criteria, and up to six earlier examples from
each side of the ratings. Pinned or strong ratings take priority within those examples. It returns
families of up to four cards. Each family consists of a baseline and patches that change one value
at a time relative to that baseline. For example, one card can change the delivery price while
keeping the options and proposed order fixed.

The controller validates the whole family, including a 10-word title limit, an 80-word visible
scenario limit, matching metrics for comparable options, and distinct patches. Invalid families
can be retried. Cards that violate starter criteria remain available for rating so the user can
confirm or challenge those criteria. The first two batches prompt for a simple trade-off. Later
batches can test how several pieces of context interact.

**Decisions per batch** sets the target batch size. Rating every decision in a completed batch
automatically starts the next one. Users can rate validated cards as they arrive and select
**I'm done** at any time.

## Finish and export the policy

**I'm done** stops scenario generation and starts policy inference. The inference model sees
selected examples from the graded decisions. Its proposals and the starter criteria become
candidates. The evaluation model checks candidates against the full set of rated decisions.
Candidates that pass the agreement check must also explain enough disagreements to enter the
policy. Every candidate sees the same evidence.

**Minimum agreements** (`min_positives`) sets how many positive ratings are needed for inference.
**Minimum disagreements** (`coarse_support`) sets how many negative ratings each candidate must
explain. The defaults are one agreement and two disagreements. When ratings support no criteria,
the policy explains why. Pending candidates and judgments are saved as inference proceeds, so
retrying a failed finish can reuse them.

The completed policy includes the domain, objective, Must and Must not criteria, session status,
and scope. The policy preview, text download, and ZIP export use the same policy text. External
actions require their own authorization.

## Task setup

**Task setup** fixes a one-time or recurring scope, the fields available from each simulated source,
and the agent's available actions. A one-time request explores how to carry out the given task. A
recurring responsibility also explores whether to act on each occasion. When the user configures
actions, each proposed decision pairs one of those action names with a concrete decision for the
situation. The controller checks the action name on every baseline and action variant. When the
list is empty, the model proposes actions based on the task. The controller also validates source
and field labels, and the prompts guide the model to treat unavailable information as unknown.

## Implementation

- [Scenario validation and controlled variations](../src/evalfinity/scenario.py)
- [Generation, inference, and evaluation calls](../src/evalfinity/steps.py)
- [Evidence selection](../src/evalfinity/state.py) and [criterion checks](../src/evalfinity/logic.py)
- [Batch progression and finishing](../src/evalfinity/loop.py) and [policy export](../src/evalfinity/export.py)
