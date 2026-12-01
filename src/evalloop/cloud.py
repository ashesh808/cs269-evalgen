"""Rehydrate a browser's EvalLoop session for each Vercel request."""

import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from vercel.workflow import get_run, start

from evalloop.app import AppSession, create_app
from evalloop.cloud_store import SessionConflict, SessionStoreError, read_session, write_session
from evalloop.cloud_worker import cloud_model_settings, run_phase
from evalloop.llm import LLMClient
from evalloop.loop import Controller
from evalloop.state import from_dict

COOKIE = "evalloop_session"
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{32}")
PUBLIC_READS = {"GET", "HEAD", "OPTIONS"}
LOGGER = logging.getLogger(__name__)


class SessionCalls:
    def __init__(self, text: str) -> None:
        self.text = text

    def clear(self) -> None:
        self.text = ""

    def read(self) -> str:
        return self.text


class HostedController(Controller):
    """Use the usual mutations, but schedule work outside the HTTP request."""

    def __init__(self, record: dict[str, Any]) -> None:
        settings = cloud_model_settings()
        super().__init__(LLMClient(settings.llm), settings.loop, None)
        self.history = SessionCalls(record.get("calls", ""))
        self.calls = self.history
        self.overrides = record.get("settings", {})
        self.run = from_dict(record["run"]) if record.get("run") else None
        self.job = record.get("job")

    @property
    def busy(self) -> bool:
        return self.job is not None

    def _spawn(self, phase: Literal["drafting", "updating"]) -> None:
        run = self._require()
        run.phase = phase
        run.resume_phase = None
        run.error = None
        run.progress = {}
        self.job = {"id": secrets.token_hex(16), "phase": phase, "workflow_id": None}

    async def stop(self) -> None:
        if self.job is not None:
            self._stop_run(self._require())
            self.job = None

    def record(self) -> dict[str, object]:
        return {
            "run": self.run.to_dict() if self.run else None,
            "settings": self.overrides,
            "calls": self.history.read(),
            "job": self.job,
        }


async def update_job(
    session_id: str, job_id: str, *, workflow_id: str | None = None, error: str | None = None
) -> None:
    """Attach the workflow handle or release a failed job without replacing newer state."""
    for _ in range(4):
        record, etag = await read_session(session_id)
        job = record.get("job")
        if not job or job["id"] != job_id:
            return
        if error:
            run = record["run"]
            run.update(phase="error", resume_phase=run["phase"], error=error, progress={})
            record["job"] = None
        else:
            job["workflow_id"] = workflow_id
        try:
            await write_session(session_id, record, etag)
            return
        except SessionConflict:
            continue
    raise SessionConflict("The session changed while recording background work")


async def cancel_workflow(workflow_id: str) -> None:
    try:
        await get_run(workflow_id).terminate()
    except Exception:  # noqa: BLE001 - the session update already fenced off this run
        LOGGER.warning("Unable to terminate an inactive EvalLoop workflow")


async def reconcile_job(session_id: str, record: dict[str, Any]) -> bool:
    job = record.get("job")
    if not job or not job.get("workflow_id"):
        return False
    status = await get_run(job["workflow_id"]).status()
    if status not in {"failed", "cancelled", "completed"}:
        return False
    await update_job(session_id, job["id"], error="The background job ended. Press run to retry")
    return True


def create_cloud_app() -> FastAPI:
    app = create_app(gateway_catalog=True)

    @app.middleware("http")
    async def attach_session(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == "/api/models" or not request.url.path.startswith("/api/"):
            return await call_next(request)
        cookie = request.cookies.get(COOKIE, "")
        new_cookie = not SESSION_ID.fullmatch(cookie)
        session_id = secrets.token_urlsafe(24) if new_cookie else cookie
        try:
            record, etag = ({}, None) if new_cookie else await read_session(session_id)
            if request.url.path == "/api/state" and await reconcile_job(session_id, record):
                record, etag = await read_session(session_id)
            controller = HostedController(record)
            old_job = controller.job
            request.state.evalloop_session = AppSession(controller, controller.history)
            response = await call_next(request)
            if request.method not in PUBLIC_READS and response.status_code < 400:
                await write_session(session_id, controller.record(), etag)
                if old_job is not None and old_job is not controller.job and old_job["workflow_id"]:
                    await cancel_workflow(old_job["workflow_id"])
                if controller.job is not None and controller.job is not old_job:
                    job_id = controller.job["id"]
                    try:
                        workflow = await start(run_phase, session_id, job_id)
                    except Exception:  # noqa: BLE001 - release the reserved job for a retry
                        LOGGER.exception("Failed to start an EvalLoop workflow")
                        await update_job(
                            session_id, job_id, error="Could not start background work"
                        )
                        return JSONResponse({"detail": "Could not start background work"}, 503)
                    await update_job(session_id, job_id, workflow_id=workflow.run_id)
        except SessionConflict:
            return JSONResponse({"detail": "The session just changed", "retry": True}, 409)
        except SessionStoreError:
            LOGGER.exception("EvalLoop session storage is unavailable")
            return JSONResponse({"detail": "Session storage is unavailable"}, 503)
        response.headers["Cache-Control"] = "private, no-store"
        if new_cookie:
            response.set_cookie(
                COOKIE,
                session_id,
                max_age=60 * 60 * 24 * 90,
                httponly=True,
                secure=True,
                samesite="strict",
            )
        return response

    return app
