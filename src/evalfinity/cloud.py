"""Vercel entrypoint with private, browser-scoped classroom sessions."""

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from vercel.headers import set_headers
from vercel.workflow import get_run, start

from evalfinity.app import AppSession, create_app
from evalfinity.cloud_store import SessionConflict, SessionStoreError, read_session, write_session
from evalfinity.cloud_worker import cloud_model_settings, gateway_client, run_phase
from evalfinity.llm import LLMClient, LLMError
from evalfinity.loop import Controller
from evalfinity.state import from_dict

COOKIE = "evalfinity_class_session"
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{32}")
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
LOGGER = logging.getLogger(__name__)


def _sign(session: str, secret: str) -> str:
    return hmac.digest(secret.encode(), session.encode(), "sha256").hex()


def _session_id(cookie: str, secret: str) -> str | None:
    session, _, signature = cookie.partition(".")
    if not SESSION_ID.fullmatch(session) or len(signature) != 64 or not signature.isascii():
        return None
    return session if hmac.compare_digest(signature, _sign(session, secret)) else None


def _set_session_cookie(response: Response, session: str, secret: str) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    response.set_cookie(
        COOKIE,
        f"{session}.{_sign(session, secret)}",
        max_age=90 * 86_400,
        httponly=True,
        secure=True,
        samesite="lax",
    )


class SessionCalls:
    def __init__(self, text: str) -> None:
        self.text = text

    def __call__(self, record: dict[str, object]) -> None:
        self.text += json.dumps(record) + "\n"

    def clear(self) -> None:
        self.text = ""

    def read(self) -> str:
        return self.text

    def replace(self, text: str) -> None:
        self.text = text


class HostedController(Controller):
    def __init__(self, record: dict[str, Any], catalog: LLMClient) -> None:
        self.history = SessionCalls(record.get("calls", ""))
        super().__init__(catalog, cloud_model_settings().loop, None, self.history)
        self.overrides = record.get("settings", {})
        self.run = from_dict(record["run"]) if record.get("run") else None
        self.mode = record.get("mode", "design")
        self.inactive_modes = record.get("inactive_modes", {})
        self.past = record.get("past", [])
        self.job: dict[str, Any] | None = record.get("job")

    @property
    def busy(self) -> bool:
        return self.job is not None

    def _spawn(self, phase: Literal["drafting", "updating", "finishing"]) -> None:
        run = self._require()
        run.phase = phase
        run.resume_phase = None
        run.error = None
        run.progress = {}
        self.job = {
            "id": secrets.token_hex(16),
            "phase": phase,
            "workflow_id": None,
            "started_at": time.time(),
        }

    async def stop(self) -> None:
        if self.job is not None:
            self._stop_run(self._require())
            self.history.text += self.job.get("calls", "")
            self.job = None

    async def end(self, outcome: str, note: str) -> None:
        if self.mode == "design" and note.strip():
            self.chat = await gateway_client(self.history)
        try:
            async with asyncio.timeout(235):
                await super().end(outcome, note)
        except TimeoutError:
            raise LLMError("The note took too long to process. Try ending the run again") from None

    def record(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "inactive_modes": self.inactive_modes,
            "run": self.run.to_dict() if self.run else None,
            "settings": self.overrides,
            "calls": self.history.read(),
            "past": self.past,
            "job": self.job,
        }


async def update_job(
    session: str, job_id: str, *, workflow_id: str | None = None, error: str | None = None
) -> None:
    """Attach a workflow handle or release a failed job using its original fence."""
    for attempt in range(8):
        record, etag = await read_session(session)
        job = record.get("job")
        if not job or job["id"] != job_id:
            return
        if error:
            run = record["run"]
            resume = "drafting" if run["phase"] == "drafting" else job["phase"]
            run.update(phase="error", resume_phase=resume, error=error, progress={})
            record["calls"] = record.get("calls", "") + job.get("calls", "")
            record["job"] = None
        else:
            job["workflow_id"] = workflow_id
        try:
            await write_session(session, record, etag)
            return
        except SessionConflict:
            await asyncio.sleep(0.05 * (attempt + 1))
    raise SessionConflict("The session changed while updating its background job")


async def _reconcile(session: str, record: dict[str, Any]) -> bool:
    job = record.get("job")
    if not job:
        return False
    workflow_id = job.get("workflow_id")
    if workflow_id:
        try:
            status = await get_run(workflow_id).status()
        except Exception:  # noqa: BLE001 - a temporary status error must not hide saved drafts
            return False
        if status not in {"failed", "cancelled", "completed"}:
            return False
    elif time.time() - job.get("started_at", 0) < 60:
        return False
    await update_job(session, job["id"], error="Background work ended. Press Run to retry")
    return True


async def _cancel(workflow_id: str) -> None:
    try:
        await get_run(workflow_id).terminate()
    except Exception:  # noqa: BLE001 - the job fence has already been removed
        LOGGER.warning("Unable to cancel an inactive Evalfinity workflow")


def create_cloud_app() -> FastAPI:
    catalog = LLMClient(cloud_model_settings().llm)
    app = create_app(catalog=catalog)

    @app.middleware("http")
    async def attach_session(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if path == "/classroom":
            return RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store"})
        if path == "/api/models" or (path != "/" and not path.startswith("/api/")):
            return await call_next(request)

        secret = os.environ.get("EVALFINITY_SESSION_SECRET", "")
        if not secret:
            return JSONResponse({"detail": "Saved sessions are unavailable"}, status_code=503)
        existing = _session_id(request.cookies.get(COOKIE, ""), secret)
        session = existing or secrets.token_urlsafe(24)
        if path == "/":
            response = await call_next(request)
            if existing is None:
                _set_session_cookie(response, session, secret)
            return response

        set_headers(dict(request.headers))
        record: dict[str, Any] = {}
        try:
            record, etag = ({}, None) if existing is None else await read_session(session)
            if path == "/api/state" and await _reconcile(session, record):
                record, etag = await read_session(session)
            controller = HostedController(record, catalog)
            old_job = controller.job
            request.state.evalfinity_session = AppSession(controller, controller.history)
            response = await call_next(request)
            if request.method not in READ_METHODS and response.status_code < 400:
                await write_session(session, controller.record(), etag)
                if old_job is not None and old_job is not controller.job and old_job["workflow_id"]:
                    await _cancel(old_job["workflow_id"])
                if controller.job is not None and controller.job is not old_job:
                    job_id = controller.job["id"]
                    try:
                        workflow = await start(run_phase, session, job_id)
                    except Exception:  # noqa: BLE001 - release the reservation for a retry
                        LOGGER.exception("Failed to start an Evalfinity workflow")
                        await update_job(session, job_id, error="Could not start background work")
                        response = JSONResponse({"detail": "Could not start background work"}, 503)
                    else:
                        await update_job(session, job_id, workflow_id=workflow.run_id)
        except SessionConflict:
            # Ending a Design run may have spent model calls on its note, so it is not retried
            # blindly; finishing a Decision run only reserves background work, so it is
            if path == "/api/end" and record.get("mode", "design") == "design":
                response = JSONResponse({"detail": "The run changed. Try ending it again"}, 409)
            else:
                response = JSONResponse({"detail": "The session just changed", "retry": True}, 409)
        except SessionStoreError:
            LOGGER.exception("Evalfinity session storage is unavailable")
            response = JSONResponse({"detail": "Session storage is unavailable"}, 503)
        response.headers["Cache-Control"] = "private, no-store"
        if existing is None:
            _set_session_cookie(response, session, secret)
        return response

    return app
