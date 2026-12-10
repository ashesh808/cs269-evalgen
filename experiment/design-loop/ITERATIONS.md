# Iterations

Each iteration is one cycle of a test run by the user, the failures found in it, and the fixes made before the next run.
These runs used the `EvalLoop-v2` development branch and served the app on port 8270.
See the [evaluation records](#evaluation-records) for the two Design Loop studies documented in the final presentation.

## Iteration 0: speed

Run: first prototype round, 8 samples, prompt "Make a creative SVG icon for a file manager software".
Complaint: a single round took 5 minutes.

Failures:
1. The proposer call to the clank GLM server hung until its 300 s timeout.
2. The browser never rendered 4 of 8 SVGs, so each update step waited 60 s for a render that never came.
3. Every call ran one at a time against a server that answers one request at a time.

Fixes:
1. Providers are configured in `config.toml`, the model is chosen as `provider:model` from a searchable list of every provider's models, and the default is `openrouter:z-ai/glm-5.3-flash`.
2. On OpenRouter, thinking off is sent as minimal reasoning effort, since GLM's fastest host refuses to disable reasoning.
3. SVGs render on the server with ImageMagick, and a missing render is made on demand instead of awaited.
4. Requests run 8 at a time.

| step | before | after |
| --- | --- | --- |
| draft 8 | 2 min | 2.6 s |
| update and next drafts | 5+ min | 4 to 12 s |

## Iteration 1: the folder drifts away from a folder

Run: [2026-12-01 run 1](2026-12-01-run1-folder/), 10 graded rounds of 8, same prompt.
Complaint: the user wanted a good-looking folder that looks like a folder, and the icons looked less like folders as the run went on.

| round | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| accepted / 8 | 2 | 3 | 3 | 0 | 0 | 1 | 0 | 0 | 1 | 1 |
| active criteria | 1 | 3 | 4 | 6 | 7 | 7 | 10 | 12 | 13 | 15 |

Failures:
1. "Must: a folder shape" was proposed in round 1 and lost the greedy cover to "Must: a dark rounded-square background", as both explained the same 6 rejections.
2. Every dropped candidate was listed as "do not propose again", so the true criterion was banned for the rest of the run.
3. The drafter enforced the dark background, so no accepted light icon could ever appear to remove it.
4. With about 3 accepted samples in the window, necessity passed almost anything, and the cover admitted a criterion for explaining one rejection.
5. The proposer prompt said rejected outputs need not share anything, which invited one criterion per sample, such as "a green triangle badge".
6. The proposer wrote output numbers into criteria, such as "(Output 11)".
7. Naming forbidden objects in the drafter prompt planted them, as arrows and magnifying glasses kept appearing.
8. The rejections were about the folder's form, and the proposer only named objects that were present or absent.

Fixes:
1. Probe: each round one draft leaves out one active criterion, the least tested, so an accepted draft breaking it removes it.
2. Admission keeps every necessary candidate that explains at least `min_support` rejections, so a rival no longer crowds out a true criterion.
3. Only a criterion an accepted sample broke is banned from being proposed again.
4. `min_support` defaults to 2.
5. The proposer is asked for properties shared by several rejections, for form before objects, and for must over must_not, and any proposal naming an output is discarded.
6. Must_not criteria never reach the drafter, and drafts breaking any active criterion are dropped unseen, with 4 spare drafts per batch and up to 3 batches.

| check | result |
| --- | --- |
| offline tests | 23 passed |
| scripted run, hidden rule "dark background", fox prompt | rule found in round 1, converged in round 4 |

## Iteration 2: a plausible criterion dropped at birth

Run: [2026-12-01 run 2](2026-12-01-run2-folder/), 3 graded rounds of 8, same prompt.
Complaint: "Must: a dark rounded-square background tile filling the icon" was dropped in round 2 because an accepted sample breaks it.

| round | 1 | 2 | 3 |
| --- | --- | --- | --- |
| accepted / 8 | 3 | 3 | 2 |
| active criteria | 2 | 2 | 2 |

Findings:
1. The drop followed the rules: s6, accepted in round 1, sits on a blue tile, and the judge was right to call it not dark.
2. The proposer never saw s6, since it was shown only the 4 newest accepted samples and s6 was the fifth.
3. The criterion packed three attributes into one, a dark color, a rounded-square shape and a full-icon fill, so the blue tile broke the whole criterion although it differed only in color.
4. Every other drop in the run was also correct: each named a badge, a checkmark or an extra object that an accepted icon lacked or had.
5. Iteration 1's fixes held: "Must: a folder as the central element" was added in round 1 and survived two probes, and no dark-background criterion locked in.
6. Tolerance 0 assumes the user can flip a past verdict, but the UI only allowed changes within the current round.

Fixes:
1. The proposer sees every accepted sample in the window, up to 16.
2. The proposer is told to give color, shape, size and placement as separate criteria.
3. Clicking a sample in the criteria table flips its verdict, for any sample in the window outside an update, and the change counts from the next update.
4. Seven loop tests lost in an earlier rewrite were restored.

| check | result |
| --- | --- |
| offline tests | 31 passed |

## Iteration 3: pins

Request: pin a past icon as "this is terrible" or "the best so far, make more like this", chosen in the criteria table as hard no, no, yes or hard yes.

Changes:
1. Clicking a sample in the criteria table opens a menu of hard no, no, yes and hard yes.
2. A hard verdict is a pinned one, and a pinned sample stays in the window at any age.
3. No criterion may break a hard yes, whatever the tolerance, so it is removed or never admitted.
4. The drafter is shown the 3 newest hard yeses as examples to match in a new design.
5. A hard no is never shown to the drafter, since naming bad examples planted them in iteration 1.
6. A hard no stays a counterexample until a criterion explains it, so the run cannot converge before then.
7. The proposer sees pins first and is told which outputs were marked best or worst.
8. A sample outside the window accepts only a hard verdict, which brings it back.

| check | result |
| --- | --- |
| offline tests | 33 passed |

## Iteration 4: verdicts become relative as the standard rises

Run: [2026-12-01 run 3](2026-12-01-run3-folder/), 6 graded rounds of 8, same prompt, one hard yes (s37).
Observation: the run converged on a dark rounded-square background, a yellow folder and a green plus badge, and from then on the user rejected for nitpicks such as spacing, so a "no" moved from "this is wrong" to "not quite".

| round | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | --- | --- | --- | --- | --- | --- |
| accepted / 8 | 1 | 1 | 3 | 5 | 6 | 3 |
| active criteria | 3 | 4 | 4 | 6 | 6 | 6 |

Findings:
1. The standard only tightens, so an early rejection stays a rejection while an early acceptance may not be one any more.
2. "Must not: a lighter inset panel on the folder's front" was proposed in round 6 and blocked only by s49, accepted one round earlier.
3. Nitpick rejections differ from sample to sample, so most fail the 2-rejection support and 14 rejections stay unexplained, which keeps the stop rule from firing.
4. "Yellow folder" was never a criterion, since rejected icons were yellow too, so yellow held only by the drafter's habit.
5. The hard-yes example was introduced with "in a new design rather than a copy", which sent round 7 to blue and green folders.
6. Every grade was logged as "regraded", not only changes.

Fixes:
1. `accept_window`, default 0: an acceptance counts only in the round it was given, while a rejection counts for `window` rounds and a pin forever.
2. The hard-yes example now asks for a close variation that keeps colors, shapes, proportions and layout.
3. "regraded" is logged only when an existing verdict changes.
4. Round 7's ungraded drafts were discarded and redrafted, and came back as 8 yellow folders with green plus badges.

Open:
1. The stop rule needs every rejection explained, which nitpicks may never allow; stopping when the criteria stop changing for r rounds, and reporting the share left unexplained, would end the coarse phase.
2. Close variations of a hard yes leave little to choose between, which suits nitpicking but stops exploration while the pin stays.

| check | result |
| --- | --- |
| offline tests | 34 passed |

## Iteration 5: two levels of verdict

Design, settled with the user after iteration 4: the grader holds a coarse standard, the right kind of design, and a fine one, the right details, and grades on both at once.

Changes:
1. Grading offers hard no, no, yes and hard yes from the first round, with the hard ones solid and colored so they stand out, and the soft ones outlined.
2. Keys are the arrows for no and yes, Shift with an arrow for the hard ones, 1 to 4 for all four, and a long swipe for a hard verdict.
3. The pin is a separate toggle on the card and on each sample in the criteria table, and keeps a verdict for the whole run.
4. The update runs once per level: at the coarse level only a hard no is negative, and at the fine level soft nos are negative and hard nos are left out.
5. A soft no counts as a coarse positive, so it removes a coarse criterion it breaks.
6. A soft yes counts at the fine level for `yes_window` rounds, default 0, while a hard yes counts for `coarse_window` at both levels with no tolerance.
7. The proposer is asked what kind of design at the coarse level and which details at the fine level, and sees every output labeled with its four-level verdict.
8. The drafter is shown hard and pinned yeses as examples.
9. The run stops when both levels settle: the coarse level with every hard no explained, the fine level with its criteria unchanged, its unexplained nos reported as open nitpicks.

| check | result |
| --- | --- |
| offline tests | 34 passed |
| live test | passed |
| scripted run, hard no for light backgrounds, fox prompt | "Must: a dark background" added at the coarse level in round 1, converged in round 4 |

## Iteration 6: a hard yes outlives the standard it was given under

Run: [2026-12-02 run 4](2026-12-02-run4-folder/), 8 graded rounds of 8, same prompt, one hard yes (s43, round 5).
Complaint: the run converged to near-identical icons and the user only rejected the ones with two lines in the folder, but no criterion picked that up.

Findings:
1. The fine proposer did propose "Must: exactly three horizontal bars inside the folder body" in round 6, and the judge answered it correctly on every icon.
2. s43, the round 5 hard yes, has two bars, and a hard yes allowed no break at the fine level for 5 rounds, so it dropped the criterion.
3. The drop banned the criterion for the rest of the run, although the user's standard had moved past s43 by round 6.
4. Both levels' proposers already see positives and unexplained negatives in one call, so giving each side the other's samples changes nothing.

Fixes:
1. At the fine level a hard yes expires after `yes_window` rounds like a yes, and keeps its coarse weight and its role as a drafter example; a pin is the way to keep a yes for good.
2. A ban lasts only while the positive that broke the criterion is still in its level's evidence.

| check | result |
| --- | --- |
| offline tests | 35 passed |

## Iteration 7: a samples view

Request: see every sample at once, without criteria, to watch the drafts evolve, and close the gap under the table title.

Changes:
1. The table dialog has two tabs, Criteria and Samples, and remembers the last one per browser.
2. The samples view has one row per round, oldest at the top, with a count of each verdict beside the round.
3. Each sample shows its verdict as its border: solid and thick for hard no and hard yes, thin for no and yes.
4. Clicking a sample opens the four-verdict menu, and its pin toggle sits on its corner.
5. The criteria table starts right under the dialog header, and header cells align to the bottom.

## Iteration 8: ending a run by hand

Design, from the user after run 4 reached a near-identical set of icons with only nitpicks left: the person needs a brake that ends a run they are satisfied with, or throws away one going the wrong way.

Changes:
1. The grading row is hard no, no, back, done, yes, hard yes, all opaque rounded rectangles: hard no and hard yes in full red and green, no and yes in washed-out shades, back in yellow, done in blue.
2. Done opens "What made you stop?" with two outcomes, converged and not converging, and a box for the reason.
3. Converged ends the run; the LLM turns the note into fine criteria marked as the user's, and the active criteria are the result.
4. Not converging archives the run and starts the next run on the same prompt, numbered from 1, with the note turned into coarse criteria from its first round.
5. Criteria from a note are never probed or removed, as they are the person's own statements.
6. The export carries earlier runs under `past/`, and the result view lists them with their notes.

| check | result |
| --- | --- |
| offline tests | 38 passed |
| live, not converging with "it keeps drawing browser windows; I want a single yellow folder on a dark rounded square, no extra symbols" | run 2 seeded with 4 coarse criteria, and its first round dropped 10 drafts to show 8 |
| live, converged with "the folder should have exactly three lines and more space before the badge" | 2 fine criteria added, run ended |

## Evaluation records

### File-explorer icon

The prompt was “Design an icon for file explorer.” One author graded eight SVG drafts per round across five rounds, yielding 40 judgments. The [Samples view screenshot](../../deliverables/final/final-presentation/assets/design-file-explorer.png) and [final paper](../../deliverables/final/final-paper/Evalfinity.pdf) record the verdicts below. The screenshot also shows eight ungraded drafts in round six.

| Round | Hard No | No | Yes | Hard Yes | Accepted |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 6 | 1 | 0 | 1/8 |
| 2 | 2 | 5 | 1 | 0 | 1/8 |
| 3 | 1 | 1 | 5 | 1 | 6/8 |
| 4 | 0 | 1 | 6 | 1 | 7/8 |
| 5 | 0 | 0 | 5 | 3 | 8/8 |
| **Total** | **4** | **13** | **18** | **5** | **23/40** |

### Lunch-delivery icon pilot

The prompt asked for a simple monochrome SVG icon with a recognizable takeaway bag that would remain legible at 32 pixels. An AI assistant graded four drafts per round using those requirements as a fixed rubric. The app reported convergence after four rounds and 16 ratings. The active criterion counts were 3, 4, 4, and 4. The [pilot screenshot](../../deliverables/final/final-presentation/assets/design-loop.png) shows a clock badge that received a No. The subsequent update added a criterion against a circle in the upper-right corner. See the [pilot notes](../../deliverables/README.md#convergence-pilots) for the model and loop settings.
