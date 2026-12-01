"""Run one EvalLoop phase using durable model calls and a fenced state update."""

import asyncio
import json
import os
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Literal, TypedDict

from vercel.workflow import SandboxPolicy, Workflows

from evalloop.config import LoopSettings, Settings, Value, load_settings
from evalloop.llm import LLMClient, LLMError, Message
from evalloop.loop import Controller, LoopError
from evalloop.state import BUSY, Run, Sample, from_dict
from evalloop.steps import DraftError

CONFIG_PATH = Path(__file__).parents[2] / "config.toml"
GATEWAY_URL = "https://ai-gateway.vercel.sh/v1"
GATEWAY_MODEL = "zai/glm-5.3-flash"
MODEL_TIMEOUT = 75.0
STEP_MODEL_TIMEOUT = 240.0

# The pipeline reads the versioned prompt templates through Jinja. The only
# custom I/O in the workflow itself is this deterministic template rendering.
workflows = Workflows(
    sandbox_policy=SandboxPolicy(
        passthrough_modules=frozenset(
            {"evalloop.config", "evalloop.llm", "evalloop.loop", "evalloop.state", "evalloop.steps"}
        )
    )
)


def cloud_model_settings() -> Settings:
    """Load the deployed settings and use Vercel AI Gateway for model calls."""
    config_path = CONFIG_PATH if CONFIG_PATH.is_file() else Path.cwd() / CONFIG_PATH.name
    settings = load_settings(config_path)
    llm = replace(
        settings.llm,
        base_url=GATEWAY_URL,
        api_key=os.environ.get("EVALGEN_API_KEY", ""),
        provider="gateway",
        timeout=MODEL_TIMEOUT,
        max_retries=0,
    )
    return replace(settings, llm=llm, loop=replace(settings.loop, model=GATEWAY_MODEL))


class _PhaseSnapshot(TypedDict):
    phase: Literal["drafting", "updating"]
    run: dict[str, object]
    defaults: dict[str, Any]
    overrides: dict[str, Value]
    started_at: float


class _ModelResult(TypedDict):
    text: str
    error: str | None
    records: list[dict[str, object]]


@workflows.step
async def _read_phase(session_id: str, job_id: str) -> _PhaseSnapshot | None:
    from evalloop.cloud_store import read_session

    session, _ = await read_session(session_id)
    job = session.get("job")
    run = session.get("run")
    if not job or job["id"] != job_id or not run:
        return None
    return {
        "phase": job["phase"],
        "run": run,
        "defaults": asdict(cloud_model_settings().loop),
        "overrides": session.get("settings", {}),
        "started_at": time.time(),
    }


@workflows.step
async def _call_model(
    messages: list[Message],
    role: str,
    model: str,
    thinking: bool,
    temperature: float,
    max_tokens: int,
    schema: dict[str, object] | None,
) -> _ModelResult:
    config = cloud_model_settings().llm
    if not config.api_key:
        return {"text": "", "error": "EVALGEN_API_KEY is not configured", "records": []}
    records: list[dict[str, object]] = []
    client = LLMClient(config, records.append)
    try:
        async with asyncio.timeout(STEP_MODEL_TIMEOUT):
            reply = await client.chat(
                messages,
                role=role,
                model=model,
                thinking=thinking,
                temperature=temperature,
                max_tokens=max_tokens,
                concurrency=1,
                schema=schema,
            )
    except TimeoutError:
        return {"text": "", "error": "The model call exceeded the time limit", "records": records}
    except LLMError as error:
        return {"text": "", "error": str(error), "records": records}
    return {"text": reply, "error": None, "records": records}


class _WorkflowChat:
    """Keep the pipeline's concurrency cap across separate workflow steps."""

    def __init__(self, concurrency: int) -> None:
        self._gate = asyncio.Semaphore(concurrency)
        self._records: list[list[dict[str, object]]] = []

    async def chat(
        self,
        messages: list[Message],
        *,
        role: str,
        model: str,
        thinking: bool,
        temperature: float,
        max_tokens: int,
        concurrency: int,
        schema: dict[str, object] | None = None,
    ) -> str:
        records: list[dict[str, object]] = []
        self._records.append(records)
        async with self._gate:
            result = await _call_model(
                messages, role, model, thinking, temperature, max_tokens, schema
            )
        records.extend(result["records"])
        if result["error"] is not None:
            raise LLMError(result["error"])
        return result["text"]

    def jsonl(self) -> str:
        """Serialize model log entries in call order, independent of completion order."""
        return "".join(json.dumps(record) + "\n" for group in self._records for record in group)


class _ReplayRun(Run):
    """Use the recorded phase start time for events and samples created during replay."""

    started_at: float

    def new_sample(self) -> Sample:
        self.next_sample += 1
        sample = Sample(id=f"s{self.next_sample}", round=self.round, created_at=self.started_at)
        self.samples.append(sample)
        return sample

    def log(self, kind: str, **detail: object) -> None:
        self.events.append({"time": self.started_at, "round": self.round, "kind": kind, **detail})


@workflows.step
async def _publish_phase(
    session_id: str, job_id: str, run_data: dict[str, object], calls: str
) -> None:
    from evalloop.cloud_store import SessionConflict, read_session, write_session

    run = from_dict(run_data)
    for attempt in range(8):
        session, etag = await read_session(session_id)
        job = session.get("job")
        current = session.get("run")
        if not job or job["id"] != job_id or not current or current["created_at"] != run.created_at:
            return

        # Render uploads and settings changes can arrive while the worker runs.
        # Keep the current record and update only the fields this job owns.
        latest = from_dict(current)
        renders = {(s.id, s.text): s.render for s in latest.samples if s.render is not None}
        for sample in run.samples:
            sample.render = renders.get((sample.id, sample.text))
        session["run"] = run.to_dict()
        session["calls"] = session.get("calls", "") + calls
        session["job"] = None
        try:
            await write_session(session_id, session, etag)
        except SessionConflict:
            if attempt == 7:
                raise
        else:
            return


@workflows.workflow
async def run_phase(session_id: str, job_id: str) -> None:
    """Resume a cloud session phase once, publishing only while the job is current."""
    snapshot = await _read_phase(session_id, job_id)
    if snapshot is None:
        return

    base = LoopSettings(**snapshot["defaults"])
    overrides = snapshot["overrides"]
    chat = _WorkflowChat(int(overrides.get("concurrency", base.concurrency)))
    controller = Controller(chat, base, run_file=None)
    controller.overrides = overrides
    run = _ReplayRun(**vars(from_dict(snapshot["run"])))
    run.started_at = snapshot["started_at"]
    controller.run = run
    try:
        if snapshot["phase"] == "drafting":
            await controller._draft()
        else:
            await controller._update()
    except (LLMError, DraftError, LoopError) as error:
        run.resume_phase = run.phase if run.phase in BUSY else run.resume_phase
        run.phase = "error"
        run.error = str(error)
        run.progress = {}
        run.log("error", message=str(error))
    await _publish_phase(session_id, job_id, run.to_dict(renders=False), chat.jsonl())
