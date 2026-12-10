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

from evalfinity.config import LoopSettings
from evalfinity.logic import explains, violations
from evalfinity.state import Run

README = """Evalfinity run export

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
    # A Decision run weighs every rating it was given, with no window
    evidence = {
        level: run.judgments()
        if run.mode == "decision"
        else run.evidence(level, settings.coarse_window, settings.fine_window, settings.yes_window)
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


POLICY_OBJECTIVE = "{} according to the user's inferred decision preferences."
POLICY_FALLBACK_OBJECTIVE = "Handle this task"
POLICY_SCOPE = (
    "These criteria express inferred user preferences within the explored decision domain. "
    "They do not independently authorize external actions."
)


def decision_policy(run: Run) -> str | None:
    """
    Writes a finished Decision run's policy, one line per entry, None before the run is finished

    The criteria are those active when the run ended: for current runs, the ones the ratings
    confirmed when the person pressed I'm done; never an unconfirmed starter hypothesis
    A run an older version left converged, or at its round limit, keeps the policy it had until
    it is resumed; current runs never converge
    """
    if run.mode != "decision" or run.phase not in ("ended", "converged"):
        return None
    criteria = run.active()
    domain = run.domain or " ".join(run.prompt.split())
    objective = POLICY_OBJECTIVE.format(run.objective or POLICY_FALLBACK_OBJECTIVE)
    sections = [
        "DECISION POLICY",
        f"Domain:\n{domain}",
        f"Objective:\n{objective}",
        "DECISION CRITERIA",
    ]
    for kind, label in (("must", "Must"), ("must_not", "Must not")):
        items = "\n".join(f"- {' '.join(c.text.split())}" for c in criteria if c.kind == kind)
        sections.append(f"{label}:\n{items or 'None inferred.'}")
    if run.phase == "ended":
        outcome = "Completed"
    elif any(e["kind"] == "max_rounds" and e["round"] == run.round for e in run.events):
        outcome = "Stopped at the maximum number of rounds"
    else:
        outcome = "Converged"
    if criteria:
        status = f"{outcome} — criteria inferred from human judgments."
    else:
        reason = str(run.ending.get("reason") or "the ratings supported no criterion")
        status = f"{outcome} — no criteria inferred: {reason}."
    sections.extend([f"Session status:\n{status}", f"Scope:\n{POLICY_SCOPE}"])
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
            description += "decision-policy.txt  the policy inferred from the rated decisions\n"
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
