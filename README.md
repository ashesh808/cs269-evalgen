# Evalfinity

Evalfinity extends [EvalGen](https://arxiv.org/abs/2404.12272) in one direction: the person never reads or confirms criteria.
They only grade drafts, round after round, as hard no, no, yes or hard yes.
The system proposes must and must-not criteria from those verdicts, keeps the ones no positive breaks, and drafts the next round under them.
The LLM only drafts, proposes and answers true or false; every count and decision is made in code.

The [Design Loop run notes](experiment/design-loop/ITERATIONS.md) document the development runs.
The site's logo is a draft from one Evalfinity run, `src/evalfinity/web/logo.svg`.

## Repository map

| Path | What's there |
| --- | --- |
| [`src/evalfinity/`](src/evalfinity/) | Application, prompts, and web interface |
| [`scripts/`](scripts/) and [`tests/`](tests/) | Local entry point and tests |
| [`docs/`](docs/) | Design Loop and Decision Loop algorithms and pseudocode |
| [`experiment/`](experiment/) | Design Loop and Decision Loop runs and earlier EvalGen study exports |
| [`deliverables/`](deliverables/) | Hackathon report and transcript, final paper, and final presentation |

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
Design Loop and Decision Loop default to GPT-6.2 Sol (`openai/gpt-6.2-sol`) locally and in the
hosted app. Decision Loop roles inherit this model unless overridden. The settings popup
searches the provider's model catalog.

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

Use **Available actions** in Task setup to choose what the simulated agent can propose. Add your own
actions, such as **Place order** or **Ask for confirmation**. Leave the list empty to let the task
guide the proposals. Under **Data sources**, choose what the agent can read. Each source lists the
fields it can supply. The default source simulates prices, availability, and timing from the
requested service or public listings. A run keeps its task context so its ratings stay comparable.
Start a fresh run to apply edits.

Scan the facts, compare the available options, and rate the **Proposed Decision**. Open **Action details** when
you need the steps behind an action. Use **Hard No** or **No** when you disagree, and **Yes** or
**Hard Yes** when you agree. Both kinds of No count as negative evidence.

When a run starts, Evalfinity writes a short domain name, an objective, and a fixed set of starter
criteria for your task. The situations test that same set of hypotheses throughout grading.

**Decisions per batch** sets how many cards to rate before the next batch starts automatically.
Nearby cards compare a baseline with variations that each change one fact, option attribute,
unknown, or proposed action. Later batches can explore exceptions and interactions. You can rate
cards as they arrive and revise earlier ratings from the table.

Press **I'm done** at any point to stop generating decisions. Evalfinity infers the policy from every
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

- [Design Loop](docs/design-loop.md) learns criteria for drafts in two stages and uses them to guide the next batch.
- [Decision Loop](docs/decision-loop.md) learns preferences from rated scenarios that vary one factor at a time, including scenarios that challenge the current criteria.

## Settings

The settings popup lists every loop variable with its default, and an empty field means the default.
Defaults live in `src/evalfinity/config.py` and can be changed in the `[Loop]` block of `config.toml`.

| group | variables |
| --- | --- |
| Model | model, thinking, draft and judge temperature, draft max tokens, concurrency |
| Loop | output format, samples per round, new criteria per round, the three windows, tolerance, min positives, coarse and fine support, extra drafts, probe, stable rounds, max rounds |
| Judge | samples per call, how SVG samples are shown: source, image or both |

The local server renders SVG drafts to PNG with ImageMagick.

## Classroom deployment

The classroom site is deployed with the Vercel CLI. [Open Evalfinity](https://cs269-evalloop.vercel.app)
Git pushes to `main` skip automatic Vercel deployments because this repository is linked to the
earlier EvalGen project.

Students can open the Vercel app directly. A signed browser session starts automatically and keeps
each browser's saved runs and settings separate.
Private Blob stores the run data, and Vercel Workflow continues drafting and judging across requests.
The hosted app uses Vercel AI Gateway with project OIDC and renders SVG drafts with the bundled renderer.
Choosing a text-only Gateway model selects SVG source for judging.

Link a private Blob store and set `BLOB_STORE_ID` and `EVALFINITY_SESSION_SECRET` in the deployment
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
