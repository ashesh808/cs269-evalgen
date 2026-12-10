"""Run hosted phases as durable workflows with per-session checkpoints."""

import asyncio
import json
import os
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Literal, TypedDict

from vercel.oidc import VercelOidcTokenError
from vercel.oidc.aio import get_vercel_oidc_token
from vercel.workflow import SandboxPolicy, Workflows

from evalfinity.config import LoopSettings, Settings, Value, load_settings
from evalfinity.llm import CallLogger, LLMClient, LLMError, Message
from evalfinity.loop import Controller, LoopError
from evalfinity.state import BUSY, Run, Sample, from_dict
from evalfinity.steps import DraftError

CONFIG_PATH = Path(__file__).parents[2] / "config.toml"
GATEWAY_URL = "https://ai-gateway.vercel.sh/v1"
GATEWAY_MODEL = "zai/glm-5.3-flash"

workflows = Workflows(
    sandbox_policy=SandboxPolicy(
        passthrough_modules=frozenset(
            {
                "evalfinity.config",
                "evalfinity.llm",
                "evalfinity.loop",
                "evalfinity.scenario",
                "evalfinity.state",
                "evalfinity.steps",
            }
        )
    )
)


def cloud_model_settings() -> Settings:
    config = CONFIG_PATH if CONFIG_PATH.is_file() else Path.cwd() / CONFIG_PATH.name
    settings = load_settings(config)
    provider = replace(
        settings.llm.provider, base_url=GATEWAY_URL, style="gateway", api_key="catalog"
    )
    llm = replace(settings.llm, provider=provider, timeout=75, max_retries=0)
    return replace(settings, llm=llm, loop=replace(settings.loop, model=GATEWAY_MODEL))


async def gateway_client(log: CallLogger | None = None) -> LLMClient:
    config = cloud_model_settings().llm
    try:
        token = os.environ.get("AI_GATEWAY_API_KEY") or await get_vercel_oidc_token()
    except VercelOidcTokenError:
        raise LLMError("AI Gateway authentication is unavailable") from None
    return LLMClient(replace(config, provider=replace(config.provider, api_key=token)), log)


class PhaseSnapshot(TypedDict):
    phase: Literal["drafting", "updating", "finishing"]
    run: dict[str, object]
    defaults: dict[str, Any]
    overrides: dict[str, Value]
    started_at: float
    calls: str


class ModelResult(TypedDict):
    text: str
    error: str | None
    records: list[dict[str, object]]


@workflows.step
async def read_phase(session_id: str, job_id: str) -> PhaseSnapshot | None:
    from evalfinity.cloud_store import read_session

    record, _ = await read_session(session_id)
    job = record.get("job")
    run = record.get("run")
    if not job or job["id"] != job_id or not run:
        return None
    return {
        "phase": job["phase"],
        "run": run,
        "defaults": asdict(cloud_model_settings().loop),
        "overrides": record.get("settings", {}),
        "started_at": time.time(),
        "calls": job.get("calls", ""),
    }


@workflows.step
async def call_model(
    messages: list[Message],
    role: str,
    model: str,
    thinking: bool,
    temperature: float,
    max_tokens: int,
    schema: dict[str, object] | None,
) -> ModelResult:
    records: list[dict[str, object]] = []
    try:
        client = await gateway_client(records.append)
        async with asyncio.timeout(235):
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


@workflows.step
async def rasterize(svg: str) -> str | None:
    from evalfinity.render import render_hosted_png

    return await render_hosted_png(svg)


class WorkflowChat:
    """Collect durable model results while respecting the selected concurrency."""

    def __init__(self, concurrency: int, initial_calls: str) -> None:
        self.gate = asyncio.Semaphore(concurrency)
        self.initial_calls = initial_calls
        self.records: list[dict[str, object]] = []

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
        async with self.gate:
            result = await call_model(
                messages, role, model, thinking, temperature, max_tokens, schema
            )
        self.records.extend(result["records"])
        if result["error"] is not None:
            raise LLMError(result["error"])
        return result["text"]

    def jsonl(self) -> str:
        return self.initial_calls + "".join(json.dumps(record) + "\n" for record in self.records)


class ReplayRun(Run):
    """Keep events and intra-round ordering stable while the workflow replays."""

    started_at: float

    def new_sample(self) -> Sample:
        self.next_sample += 1
        created = self.started_at + self.next_sample * 1e-6
        sample = Sample(id=f"s{self.next_sample}", round=self.round, created_at=created)
        self.samples.append(sample)
        return sample

    def log(self, kind: str, **detail: object) -> None:
        self.events.append({"time": self.started_at, "round": self.round, "kind": kind, **detail})


@workflows.step
async def publish_phase(
    session_id: str, job_id: str, run_data: dict[str, object], calls: str, finished: bool
) -> bool:
    from evalfinity.cloud_store import SessionConflict, read_session, write_session

    run = from_dict(run_data)
    for attempt in range(10):
        record, etag = await read_session(session_id)
        job = record.get("job")
        current = record.get("run")
        if not job or job["id"] != job_id or not current or current["created_at"] != run.created_at:
            return False

        # Grading and pinning already shown drafts can overlap a drafting checkpoint.
        current_run = from_dict(current)
        latest = {(s.id, s.text): s for s in current_run.samples}
        for sample in run.samples:
            prior = latest.get((sample.id, sample.text))
            if prior is None:
                continue
            sample.render = prior.render or sample.render
            if prior.ready and sample.ready:
                sample.verdict = prior.verdict
                sample.graded_at = prior.graded_at
                sample.hard = prior.hard
                sample.pinned = prior.pinned
        for event in current_run.events:
            if event.get("kind") in {"regraded", "pinned", "unpinned"} and event not in run.events:
                run.events.append(event)
        run.events.sort(key=lambda event: float(str(event["time"])))

        record["run"] = run.to_dict()
        if finished:
            record["job"] = None
            record["calls"] = record.get("calls", "") + calls
        else:
            job["calls"] = calls
        try:
            await write_session(session_id, record, etag)
        except SessionConflict:
            if attempt == 9:
                raise
            await asyncio.sleep(0.05 * (attempt + 1))
        else:
            return True
    return False


class JobSuperseded(Exception):
    """Stop replay when the browser has explicitly replaced or stopped its job."""


class ReplayController(Controller):
    def __init__(
        self,
        chat: WorkflowChat,
        settings: LoopSettings,
        session_id: str,
        job_id: str,
        started_at: float,
    ) -> None:
        super().__init__(chat, settings, None, renderer=rasterize)
        self.workflow_chat = chat
        self.session_id = session_id
        self.job_id = job_id
        self.started_at = started_at
        self.checkpoint_lock = asyncio.Lock()

    def _progress(self, label: str, done: int, total: int) -> None:
        run = self._require()
        run.progress = {"label": label, "done": done, "total": total, "since": self.started_at}

    async def _checkpoint(self) -> None:
        async with self.checkpoint_lock:
            run = self._require()
            if run.phase not in BUSY:
                return
            if not await publish_phase(
                self.session_id, self.job_id, run.to_dict(), self.workflow_chat.jsonl(), False
            ):
                raise JobSuperseded


@workflows.workflow
async def run_phase(session_id: str, job_id: str) -> None:
    snapshot = await read_phase(session_id, job_id)
    if snapshot is None:
        return

    base = LoopSettings(**snapshot["defaults"])
    overrides = snapshot["overrides"]
    chat = WorkflowChat(int(overrides.get("concurrency", base.concurrency)), snapshot["calls"])
    controller = ReplayController(chat, base, session_id, job_id, snapshot["started_at"])
    controller.overrides = overrides
    run = ReplayRun(**vars(from_dict(snapshot["run"])))
    run.started_at = snapshot["started_at"]
    controller.mode = run.mode
    controller.run = run
    try:
        if snapshot["phase"] == "drafting":
            await controller._draft()
        elif snapshot["phase"] == "finishing":
            await controller._finish()
        else:
            await controller._update()
    except JobSuperseded:
        return
    except (LLMError, DraftError, LoopError) as error:
        run.resume_phase = "drafting" if run.phase == "drafting" else snapshot["phase"]
        run.phase = "error"
        run.error = str(error)
        run.progress = {}
        run.log("error", message=str(error))
    await publish_phase(session_id, job_id, run.to_dict(), chat.jsonl(), True)
