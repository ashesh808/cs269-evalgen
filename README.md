# EvalLoop

EvalLoop extends [EvalGen](https://arxiv.org/abs/2404.12272) in one direction: the person never reads or confirms criteria.
They only grade drafts, round after round, as hard no, no, yes or hard yes.
The system proposes must and must-not criteria from those verdicts, keeps the ones no positive breaks, and drafts the next round under them.
The LLM only drafts, proposes and answers true or false; every count and decision is made in code.

The history of the design, run by run, is in `data/logs/ITERATIONS.md`.
The site's logo is a draft from one EvalLoop run, `src/evalloop/web/logo.svg`.
The earlier EvalGen study material is in [experiment/](experiment/) and [transcripts/](transcripts/).

## Install and run

`flake.nix` provides Python 3.14, [uv](https://docs.astral.sh/uv/), ImageMagick, ruff, black and pyright.
Without nix, install Python 3.14, uv 0.13.5 or newer and ImageMagick by hand.

```sh
nix develop
uv sync --locked
cp .env.example .env    # set API_KEY
uv run python scripts/serve.py
```

Open <http://127.0.0.1:8270>.
`config.toml` names one OpenAI-compatible provider under `[Provider]`, OpenRouter by default, and `.env` holds its key as `API_KEY`.
The model setting is a model id, by default `z-ai/glm-5.3-flash`, and the settings popup searches every model the provider lists.

## Using it

The top bar holds the prompt, then run, restart and stop, then the criteria table, settings and export.
Choose **Design Loop** or **Decision Loop** at the top. The session saves each mode's run and
settings separately, so switching back resumes that mode where you left it.

### Design Loop

1. Write a prompt and press run, or Ctrl+Enter.
2. Grade each draft with the buttons, the arrow keys (Shift for hard), the keys 1 to 4, or a swipe (a long one for hard).
3. Press Update criteria, or Enter, once every draft has a verdict.
4. The next round drafts under the updated criteria, until both levels settle or the round limit is hit.
5. Press Done at any point to end the run by hand, as converged or not converging, with a note on why.

The grading row reads hard no, no, yes, hard yes, with back and done as small buttons to its right.

| verdict | means |
| --- | --- |
| hard no | the wrong kind of design |
| no | the right design with a detail off |
| yes | good, relative to this batch |
| hard yes | right, and the best so far |

The pin, on the card corner and on each sample in the criteria table, keeps a verdict for the whole run.
Clicking a sample in the criteria table changes its verdict, for any sample still in the window.
Criteria are kept out of the grading view so the list cannot steer the verdicts.
The run is saved to `data/run.json` after every change, so a server restart resumes where it stopped.

### Decision Loop

Describe a task, such as ordering lunch through a named service. **One-time request** evaluates how
to handle the task you gave. Select **Recurring responsibility** in **Task setup** to evaluate how
an agent should act on a schedule or trigger you describe.

Task setup lets you enter facts the agent already knows and choose the sources it can use. Each
source lists the fields it can supply. The default source simulates prices, availability, and timing
from the requested service or public listings. You can clear all sources to practice decisions with
the request and your facts alone. A run keeps its task context so its ratings stay comparable. Start
a fresh run to apply edits.

Scan the facts, compare the available options, and rate the **Proposed Decision**. Open **Action details** when
you need the steps behind an action. Use **Hard No** or **No** when you disagree, and **Yes** or
**Hard Yes** when you agree. Both kinds of No count as negative evidence.

When a run starts, EvalLoop writes a short domain name, an objective, and a fixed set of starter
criteria for your task. The situations test that same set of hypotheses throughout grading.

**Decisions per batch** sets how many cards to rate before the next batch starts automatically.
Nearby cards compare a baseline with variations that each change one fact, option attribute,
unknown, or proposed action. Later batches can explore exceptions and interactions. You can rate
cards as they arrive and revise earlier ratings from the table.

Press **I'm done** at any point to stop generating decisions. EvalLoop infers the policy from every
decision you rated, including any ratings in the current batch. It tests the starter criteria and
proposes new criteria from your ratings. A criterion enters the policy if it fits your agreements
and explains enough of your disagreements. When evidence is too sparse, the policy explains why it
could infer no criteria.

Decision Loop settings let you select a model, reasoning level, and temperature independently for
scenario generation, criteria inference, and criteria evaluation. Starter criteria use the criteria
inference settings. Blank fields use the shared model settings and temperatures. Model pickers
search the configured provider's catalog.

Review the **Decision Policy** and copy it or download it as a UTF-8 text file. It lists the domain,
the objective, the Must and Must not criteria, the session status, and its scope. The criteria are
inferred preferences, not authorization to take external actions. The ZIP export includes the same
policy text and the run history. A run saved by an earlier version keeps its ratings and continues
with new batches when you press run.

## The algorithm

The algorithm below describes Design Loop.

### Model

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

### Evidence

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

### One round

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

### Ending a run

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

### Rules the pseudocode leaves implicit

1. A criterion a positive broke, by removal or at admission, is banned from being proposed again only while that positive is still in its level's evidence; a candidate dropped for low support can come back at any time.
2. The proposer is asked what kind of design at the coarse level and which details at the fine level, sees each output labeled with its four-level verdict, and gets the live and banned criteria so it does not repeat them.
3. Must-not criteria never reach the drafter, since naming an object in a prompt plants it; the filter enforces them instead.
4. Candidates are stored before they are judged, so an update stopped midway resumes with the same candidates instead of asking for new ones.
5. A verdict can be changed, and a sample pinned or unpinned, at any time outside an update, for any sample in the coarse window or pinned; changes count from the next update.
6. The judge never sees a verdict, answers true or false only, sees up to `judge_chunk` samples per request with each answer under its own key, and each answer is cached per sample and criterion.
7. The unexplained hard nos and the unexplained nos after the update are shown as hard nos open and nitpicks open.

## Settings

The settings popup lists every loop variable with its default, and an empty field means the default.
Defaults live in `src/evalloop/config.py` and can be changed in the `[Loop]` block of `config.toml`.

| group | variables |
| --- | --- |
| Model | model, thinking, draft and judge temperature, draft max tokens, concurrency |
| Loop | output format, samples per round, new criteria per round, the three windows, tolerance, min positives, coarse and fine support, extra drafts, probe, stable rounds, max rounds |
| Judge | samples per call, how SVG samples are shown: source, image or both |

The local server renders SVG drafts to PNG with ImageMagick.

## Classroom deployment

The classroom site is deployed with the Vercel CLI. [Open EvalLoop](https://cs269-evalloop.vercel.app)
Git pushes to `main` skip automatic Vercel deployments because this repository is linked to the
earlier EvalGen project.

Students can open the Vercel app directly. A signed browser session starts automatically and keeps
each browser's saved runs and settings separate.
Private Blob stores the run data, and Vercel Workflow continues drafting and judging across requests.
The hosted app uses Vercel AI Gateway with project OIDC and renders SVG drafts with the bundled renderer.
Choosing a text-only Gateway model selects SVG source for judging.

Link a private Blob store and set `BLOB_STORE_ID` and `EVALLOOP_SESSION_SECRET` in the deployment
environment. Keep the signing secret private.

## Export

Export downloads one zip of the whole run.

```
run.json        prompt, samples, verdicts, pins, criteria with levels and history, events
settings.json   effective settings and the overrides
table.csv       shown samples x criteria: 1 has the property, 0 lacks it, blank unjudged
criteria.csv    each criterion's level, status and counts over its level's window
calls.jsonl     every LLM request and reply, images replaced by <image>
past/           each earlier run on the prompt that was ended to start over
samples/        each draft as .svg or .txt
renders/        the PNG each SVG draft was shown as
```

## Development

```sh
uv run pytest            # offline, a scripted LLM stands in
uv run pytest -m slow    # one live draft and judge call, needs API_KEY
uv run lint-imports      # pipeline layer order
ruff check . && pyright  # from flake.nix
```

```
flake.nix     the dev shell
config.toml   server, paths and loop defaults
scripts/      serve.py, the web app entrypoint
src/          the evalloop package
tests/        unit tests per module, live tests under integration/
data/         run state, call log, and logs/ of saved runs with ITERATIONS.md, gitignored
```
