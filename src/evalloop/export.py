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
from evalloop.scoring import tally
from evalloop.state import Run

README = """EvalLoop run export

run.json        the full run: prompt, samples, verdicts, criteria with score history, events
settings.json   the effective loop settings and the overrides set for this run
table.csv       one row per sample, one column per criterion: 1 follows, 0 violates, blank unjudged
criteria.csv    one row per criterion with its status and latest tally
calls.jsonl     every LLM request and reply, images replaced by <image>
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
    writer.writerow(["sample", "round", "verdict"] + [c.id for c in run.criteria])
    for sample in run.samples:
        verdict = "" if sample.verdict is None else int(sample.verdict)
        row: list[object] = [sample.id, sample.round, verdict]
        for criterion in run.criteria:
            follows = run.cells.get(criterion.id, {}).get(sample.id)
            row.append("" if follows is None else int(follows))
        writer.writerow(row)
    return out.getvalue()


def criteria_csv(run: Run, settings: LoopSettings) -> str:
    """
    Writes one row per criterion with its lifecycle and current tally

    Args:
        run: The run.
        settings: The scoring settings the tally uses.

    Returns:
        The CSV text.
    """
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "id",
            "kind",
            "text",
            "status",
            "proposed_round",
            "added_round",
            "removed_round",
            "agree",
            "accept_violation",
            "reject_follow",
            "score",
        ]
    )
    for c in run.criteria:
        t = tally(c.id, run.samples, run.cells, run.round, settings).to_dict()
        writer.writerow(
            [c.id, c.kind, c.text, c.status, c.proposed_round, c.added_round, c.removed_round]
            + [t["agree"], t["accept_violation"], t["reject_follow"], t["score"]]
        )
    return out.getvalue()


def build_zip(run: Run, settings: LoopSettings, overrides: dict[str, object], calls: str) -> bytes:
    """
    Builds the export archive for a run

    Args:
        run: The run.
        settings: The effective loop settings.
        overrides: The variables set away from their defaults.
        calls: The JSON-lines LLM call log.

    Returns:
        The zip file's bytes.
    """
    buffer = io.BytesIO()
    effective = {k: getattr(settings, k) for k in settings.__dataclass_fields__}
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", README)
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
        suffix = "svg" if run.output_format == "svg" else "txt"
        for sample in run.samples:
            name = f"r{sample.round:02d}-{sample.id}"
            if sample.error is None:
                archive.writestr(f"samples/{name}.{suffix}", sample.text)
            if sample.render:
                encoded = sample.render.split(",", 1)[1]
                archive.writestr(f"renders/{name}.png", base64.b64decode(encoded))
    return buffer.getvalue()
