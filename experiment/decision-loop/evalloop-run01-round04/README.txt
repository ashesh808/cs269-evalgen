EvalLoop run export

run.json        the full run: prompt, samples, verdicts, criteria with per-round history, events
settings.json   the effective loop settings and the overrides set for this run
table.csv       shown samples x criteria: 1 has the property, 0 lacks it, blank unjudged
criteria.csv    one row per criterion with its level, status and counts over its level's window
calls.jsonl     every LLM request and reply, images replaced by <image>
past/           each earlier run on the prompt that was ended to start over
samples/        each sample as .svg or .txt, named round-id
renders/        the PNG each SVG sample was shown to the LLM as
decision-policy.txt  the policy inferred from the rated decisions
