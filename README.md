# EvalLoop

EvalLoop extends [EvalGen](https://arxiv.org/abs/2404.12272) in one direction: the person never reads or confirms criteria.
They only accept or reject drafts, round after round.
The system proposes must and must-not criteria from those verdicts, keeps the ones that agree with them, drops the ones that stop agreeing, and drafts the next round under the survivors.
The loop stops once every criterion agrees with the person above a threshold, and the surviving list is their preference, distilled.

The original EvalGen reimplementation is available at commit `5ef112c`.
Its study material is in `experiment/` and `transcripts/`.

## Install and run

Install Python 3.14 and [uv](https://docs.astral.sh/uv/) 0.13.5 or newer, then:

```sh
uv sync --locked
cp .env.example .env    # set API_KEY for the server in config.toml
uv run python scripts/serve.py
```

Open <http://127.0.0.1:8269>.
`config.toml` points at an OpenAI-compatible server running `glm-5.3-flash` with thinking off.
Any OpenAI-compatible server works, as long as it accepts `chat_template_kwargs` and `response_format` JSON schemas, and accepts images when SVG samples are shown to the LLM as images.

## Using it

The top bar holds the prompt, then run, restart and stop, then the criteria table, settings and export.

1. Write a prompt and press run, or Ctrl+Enter.
2. Grade each draft with Accept and Reject, the arrow keys, Y and N, or a swipe.
3. Press Update criteria, or Enter, once every draft has a verdict.
4. The next round drafts under the updated criteria, until the loop converges or hits the round limit.

Run also resumes a stopped or failed phase, and after convergence it runs one more round.
Editing the prompt and pressing run starts a new run.
Criteria are kept out of the grading view so the list cannot steer the verdicts; the table button shows them on demand.
If the table is empty in a later round, **Retry from earlier grades** uses submitted grades
to look for criteria while keeping the current drafts and verdicts.
The run and settings are saved to `data/run.json` after every change, so a server restart resumes where it stopped.

## The algorithm

Each round `t`:

1. **Draft** `num_samples` outputs from the prompt plus the active criteria, as `Must: ...` and `Must not: ...` requirements.
2. **Grade.** The person gives each draft a boolean verdict.
3. **Propose** at most `num_new_criteria` new criteria from this round's drafts and verdicts.
   The proposer sees every existing criterion, active or retired, and is told not to repeat any.
4. **Judge** the table of samples x criteria with yes/no JSON-schema calls, thinking off.
   Active criteria are judged on this round's samples, and new candidates on every sample still weighted at least 0.1.
   The judge never sees a verdict.
5. **Score** every criterion in (0, 1) and decide:
   - a candidate scoring at least `add_threshold` is added, otherwise dropped;
   - an active criterion scoring below `remove_threshold` is removed.
6. **Stop** once `t >= min_rounds` and every active criterion scores above `stop_threshold`, or at `max_rounds`.

The score of criterion `c` weighs each graded sample `s` by `decay^(t - round(s))`:

```
agree       = sum of w(s) where the verdict and "s follows c" agree
violation   = sum of w(s) where s was accepted but breaks c
follow      = sum of w(s) where s was rejected but follows c

score(c) = (agree + prior) / (agree + w1 * violation + w2 * follow + 2 * prior)
```

`w1` is `accept_violation_weight` and `w2` is `reject_follow_weight`.
An accepted sample breaking a criterion is the stronger evidence against it, so `w1 > w2` by default.
Keeping both must and must-not lists makes the loop harder to satisfy with a minimal, trivially true list.

### Judge batching

The default sends one call per sample, with every needed criterion as a boolean key of the reply schema, so a round costs as many judge calls as it has samples.
The sample sits before the criteria in each request, so a server with prefix caching reuses the sample's tokens when later rounds judge it again.
The `cell` setting sends one call per sample and criterion instead, which isolates criteria from each other at a cost of `samples x criteria` calls.

## Settings

The settings popup lists every loop variable with its default, and an empty field means the default.
Defaults live in `src/evalloop/config.py` and can be changed in the `[Loop]` block of `config.toml`.
Output format is set when a run starts. Changes to it apply to the next run.

| group | variables |
| --- | --- |
| Model | model, thinking, draft and judge temperature, draft max tokens, concurrency |
| Loop | output format, samples per round, new criteria per round, min and max rounds |
| Judge | batching, how SVG samples are shown: source, image or both |
| Scoring | decay, the two error weights, prior, add, remove and stop thresholds |

Concurrency defaults to 1 because the configured server answers one request at a time.
SVG samples are shown to the proposer and judge as PNG renders, which the browser makes when a draft arrives.

## Export

Export downloads one zip of the whole run.

```
run.json        prompt, samples, verdicts, criteria with score history, events
settings.json   effective settings and the overrides
table.csv       samples x criteria: 1 follows, 0 violates, blank unjudged
criteria.csv    each criterion's status and latest tally
calls.jsonl     every LLM request and reply, images replaced by <image>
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
config.toml   server, paths and loop defaults
scripts/      serve.py, the web app entrypoint
src/          the evalloop package
tests/        unit tests per module, live tests under integration/
data/         run state and call log, gitignored
```

## Vercel

The hosted app runs the FastAPI entry point in `app.py` and uses Vercel Workflow for model calls.
Each browser keeps its own run in a linked private Vercel Blob store.
The deployment uses `BLOB_STORE_ID`, the linked Blob credentials, and `EVALGEN_API_KEY` for the
`zai/glm-5.3-flash` model on Vercel AI Gateway.

In Settings, open **Browse models** beside the Model field and search by name or ID.
You can also enter a Gateway model ID such as `openai/gpt-5.4-mini` directly. Save the settings
to use the model the next time you start or submit a round.
