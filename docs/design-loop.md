# Design Loop algorithm

## Model

The person is modeled as a boolean function that is learned as two nested conjunctions.
A criterion `c` is one property, judged present or absent in a sample by the LLM, and is either a `must` or a `must_not`.

```
follows(x, c) = has(x, c)        if c is a must
              = not has(x, c)    if c is a must_not

coarse(x) = all(follows(x, c) for c in L_coarse)            the right kind of design
fine(x)   = coarse(x) and all(follows(x, c) for c in L_fine) the right details
```

The person grades with four verdicts, read as evidence about the two standards.

| verdict | coarse(x) | fine(x) |
| --- | --- | --- |
| hard no | false | not used |
| no | true | false |
| yes | true | true |
| hard yes | true | true, and the best so far |

A standard only tightens over a run, so an old no is still a no, while an old yes may no longer be one.
That asymmetry decides how long each verdict counts, and it holds for a hard yes too: "best so far" is relative to its round, so at the fine level a hard yes expires like a yes, and only a pin keeps a yes for good.

## Evidence

Each level reads its positives and negatives from the graded samples inside their windows, newest first.
A pinned sample is inside its window for the whole run.

```
def evidence(level):
    inside(x, k) = x.pinned or x.round >= round - k
    if level == coarse:
        P = [x for x in graded if x is not hard no and inside(x, coarse_window)]
        N = [x for x in graded if x is hard no and inside(x, coarse_window)]
    if level == fine:
        P = [x for x in graded if x is yes or hard yes and inside(x, yes_window)]
        N = [x for x in graded if x is no and inside(x, fine_window)]
    return P, N

strong(x) = x is hard yes, or x is a pinned yes

def necessary(c, P):
    if any(strong(x) and not follows(x, c) for x in P):
        return False                                   # a hard or pinned yes allows no break
    return count(not follows(x, c) for x in P) <= tolerance * len(P)

def unexplained(criteria, N):
    return [x for x in N if all(follows(x, c) for c in criteria)]

def explains(c, targets):
    return [x for x in targets if not follows(x, c)]
```

## One round

```
def round():
    # 1. Draft, probing one criterion and filtering the rest before anything is shown
    L = L_coarse + L_fine
    examples = sources of the 3 newest strong samples
    probe = argmin over c in L of (c.probes, c.added_round)      if probe is on
    shown = []
    for attempt in 1..3:
        batch = draft(num_samples - len(shown) + filter_extra,
                      requirements = musts of L, examples = examples)
        batch[0] skips probe in its requirements and in the filter; probe.probes += 1
        judge(batch, L)
        for x in batch:
            if no c in L other than x.probe has follows(x, c) false, and shown is not full:
                shown.append(x)
    if shown is not full:
        shown += the remaining drafts that break the fewest criteria

    # 2. Grade: hard no, no, yes or hard yes on every shown draft, and optionally a pin

    # 3. Update each level with the same rule
    judge(every sample in either level's evidence, L)
    for level in (coarse, fine):
        P, N = evidence(level)
        removed = [c for c in L_level if not necessary(c, P)]
        L_level -= removed
        scope = L_coarse if level == coarse else L_coarse + L_fine   # hard nos are coarse's to explain
        T = unexplained(scope, N)
        added = []
        if T and len(P) >= min_positives:
            K = propose(P sorted strong first [:16], T [:8], level, num_new_criteria)
            K = [k for k in K if k repeats no live criterion and no broken one]
            K = [k for k in K if necessary(k, P)]               # judged newest first, stop at a break
            added = [k for k in K if len(explains(k, T)) >= support[level]]
            L_level += added
        changed[level] = bool(removed or added)
        empty[level] = not T

    # 4. Stop when both levels settle
    stable_coarse = stable_coarse + 1 if empty[coarse] and not changed[coarse] else 0
    stable_fine   = stable_fine   + 1 if not changed[fine] else 0
    if min(stable_coarse, stable_fine) >= stable_rounds or round >= max_rounds:
        stop
```

## Ending a run

The outer loop is a person ending a run by hand, with an outcome and a note.

```
def end(outcome, note):
    K = criteria(note, outcome)                     # the LLM turns the note into criteria
    if outcome == converged:                        # satisfied, only nitpicks left
        L_fine += K as user criteria
        the run ends here, and L_coarse + L_fine is the result
    if outcome == diverged:                         # going somewhere the person dislikes
        archive this run
        start run number + 1 on the same prompt with L_coarse = K as user criteria
```

A criterion from a note is the person's own statement, so it is never probed or removed.
Runs are numbered from 1, and a session ends after one run when the first one converges.

## Rules the pseudocode leaves implicit

1. A criterion a positive broke, by removal or at admission, is banned from being proposed again only while that positive is still in its level's evidence; a candidate dropped for low support can come back at any time.
2. The proposer is asked what kind of design at the coarse level and which details at the fine level, sees each output labeled with its four-level verdict, and gets the live and banned criteria so it does not repeat them.
3. Must-not criteria never reach the drafter, since naming an object in a prompt plants it; the filter enforces them instead.
4. Candidates are stored before they are judged, so an update stopped midway resumes with the same candidates instead of asking for new ones.
5. A verdict can be changed, and a sample pinned or unpinned, at any time outside an update, for any sample in the coarse window or pinned; changes count from the next update.
6. The judge never sees a verdict, answers true or false only, sees up to `judge_chunk` samples per request with each answer under its own key, and each answer is cached per sample and criterion.
7. The unexplained hard nos and the unexplained nos after the update are shown as hard nos open and nitpicks open.
