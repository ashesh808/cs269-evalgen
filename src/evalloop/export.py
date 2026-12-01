"""
Bundles a whole run into one zip: the run JSON, every sample and render, the table and the LLM log

The zip is built in memory, nothing is written next to the run file
"""

import base64
import csv
import io
import json
import time
import zipfile

from evalloop.config import LoopSettings
from evalloop.logic import explains, violations
from evalloop.state import Run

README = """EvalLoop run export

run.json        the full run: prompt, samples, verdicts, criteria with per-round history, events
settings.json   the effective loop settings and the overrides set for this run
table.csv       shown samples x criteria: 1 has the property, 0 lacks it, blank unjudged
criteria.csv    one row per criterion with its level, status and counts over its level's window
calls.jsonl     every LLM request and reply, images replaced by <image>
past/           each earlier run on the prompt that was ended to start over
samples/        each sample as .svg or .txt, named round-id
renders/        the PNG each SVG sample was shown to the LLM as
"""


def table_csv(run: Run) -> str:
    """
    Writes the samples x criteria table with each sample's round and verdict

    Args:
        run: The run.

    Returns:
        The CSV text.
    """
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["sample", "round", "verdict", "hard", "pinned"] + [c.id for c in run.criteria])
    for sample in run.samples:
        if not sample.ready:
            continue
        verdict = "" if sample.verdict is None else int(sample.verdict)
        row: list[object] = [sample.id, sample.round, verdict, int(sample.hard), int(sample.pinned)]
        for criterion in run.criteria:
            present = run.cells.get(criterion.id, {}).get(sample.id)
            row.append("" if present is None else int(present))
        writer.writerow(row)
    return out.getvalue()


def criteria_csv(run: Run, settings: LoopSettings) -> str:
    """
    Writes one row per criterion with its lifecycle and its counts over the current window

    Args:
        run: The run.
        settings: The window size.

    Returns:
        The CSV text.
    """
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "id",
            "level",
            "kind",
            "text",
            "status",
            "proposed_round",
            "added_round",
            "removed_round",
            "positives_breaking",
            "positives",
            "negatives_explained",
            "negatives",
        ]
    )
    evidence = {
        level: run.evidence(
            level, settings.coarse_window, settings.fine_window, settings.yes_window
        )
        for level in ("coarse", "fine")
    }
    for c in run.criteria:
        positives, negatives = evidence[c.level]
        writer.writerow(
            [c.id, c.level, c.kind, c.text, c.status, c.proposed_round]
            + [c.added_round, c.removed_round]
            + [violations(run.cells, c, positives), len(positives)]
            + [len(explains(run.cells, c, negatives)), len(negatives)]
        )
    return out.getvalue()


def decision_policy(run: Run) -> str | None:
    """Return a self-contained policy from the completed decision run's active criteria."""
    if run.mode != "decision" or run.phase not in ("ended", "converged"):
        return None
    if run.phase == "ended":
        status = "Manually completed."
    elif any(event["kind"] == "max_rounds" and event["round"] == run.round for event in run.events):
        status = "Stopped at the maximum number of rounds."
    else:
        status = "Converged based on the submitted ratings."
    criteria = run.active()
    sections = [
        "DECISION POLICY",
        f"Domain:\n{run.prompt.strip()}",
        "Objective:\nApply the user's inferred decision preferences in this domain.",
    ]
    if context := run.decision_context:
        task_scope = (
            "Act only when the schedule or trigger in the delegated task applies."
            if context["scope"] == "recurring"
            else "Apply these preferences when the user gives this one-time task."
        )
        sections.append(f"Task scope:\n{task_scope}")
        sources = "\n".join(
            f"- {source['name']} ({', '.join(source['fields'])})" for source in context["sources"]
        )
        inputs = "Use the request and facts the user provides."
        if sources:
            inputs += f" Use these sources only if you have access to them:\n{sources}"
        sections.append(f"Available inputs:\n{inputs}\nTreat other information as unknown.")
    sections.append("DECISION CRITERIA")
    for kind, label in (("must", "Must"), ("must_not", "Must not")):
        items = "\n".join(f"- {criterion.text}" for criterion in criteria if criterion.kind == kind)
        if items:
            sections.append(f"{label}:\n{items}")
    if not criteria:
        sections.append("The submitted ratings yielded no active criteria.")
    sections.extend(
        [
            f"Session status:\n{status}",
            "Scope:\nThese criteria express preferences in the explored decision domain. "
            "External actions require separate authorization and must follow "
            "applicable safety limits.",
        ]
    )
    return "\n\n".join(sections) + "\n"


def build_zip(
    run: Run,
    settings: LoopSettings,
    overrides: dict[str, object],
    calls: str,
    past: list[dict[str, object]] | None = None,
) -> bytes:
    """
    Builds the export archive for a run

    Args:
        run: The run.
        settings: The effective loop settings.
        overrides: The variables set away from their defaults.
        calls: The JSON-lines LLM call log.
        past: Earlier runs on the same prompt that were ended to start over.

    Returns:
        The zip file's bytes.
    """
    buffer = io.BytesIO()
    effective = {k: getattr(settings, k) for k in settings.__dataclass_fields__}
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        policy = decision_policy(run)
        description = README
        if policy is not None:
            description += "decision-policy.txt  active learned preferences and completion status\n"
            archive.writestr("decision-policy.txt", policy)
        archive.writestr("README.txt", description)
        archive.writestr("run.json", json.dumps(run.to_dict(renders=False), indent=2))
        archive.writestr(
            "settings.json",
            json.dumps(
                {"effective": effective, "overrides": overrides, "exported_at": time.time()},
                indent=2,
            ),
        )
        archive.writestr("table.csv", table_csv(run))
        archive.writestr("criteria.csv", criteria_csv(run, settings))
        archive.writestr("calls.jsonl", calls)
        for earlier in past or []:
            archive.writestr(f"past/run-{earlier.get('number', 0):02d}.json", json.dumps(earlier))
        suffix = "svg" if run.output_format == "svg" else "txt"
        for sample in run.samples:
            name = f"r{sample.round:02d}-{sample.id}"
            if sample.error is None:
                archive.writestr(f"samples/{name}.{suffix}", sample.text)
            if sample.render:
                encoded = sample.render.split(",", 1)[1]
                archive.writestr(f"renders/{name}.png", base64.b64decode(encoded))
    return buffer.getvalue()
