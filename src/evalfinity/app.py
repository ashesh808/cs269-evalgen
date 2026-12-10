"""
Serves the single-page UI and a small JSON API over the run controller

The page polls /api/state while work is in flight, so the API needs no streaming
"""

from pathlib import Path
from typing import Annotated, NamedTuple

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from evalfinity.config import describe
from evalfinity.export import build_zip, decision_policy
from evalfinity.llm import CallHistory, LLMClient, LLMError
from evalfinity.loop import Controller, LoopError
from evalfinity.scenario import default_decision_context, normalize_decision_context
from evalfinity.state import Mode

WEB = Path(__file__).parent / "web"


class RunBody(BaseModel):
    prompt: str
    decision_context: dict[str, object] | None = None
    new_run: bool = False


class ModeBody(BaseModel):
    mode: Mode


class GradeBody(BaseModel):
    sample_id: str
    verdict: bool | None
    hard: bool = False


class PinBody(BaseModel):
    sample_id: str
    pinned: bool


class RenderBody(BaseModel):
    sample_id: str
    data: str
    run_created_at: float | None = None


class SubmitBody(BaseModel):
    round: int | None = None


class EndBody(BaseModel):
    outcome: str
    note: str = ""


class SettingsBody(BaseModel):
    values: dict[str, object]


class AppSession(NamedTuple):
    controller: Controller
    calls: CallHistory | None


class ActiveModeChanged(LoopError):
    """A browser tab tried to edit a mode that is no longer selected."""


async def get_session(request: Request) -> AppSession:
    session: AppSession = getattr(request.state, "evalfinity_session", None) or (
        request.app.state.evalfinity_session
    )
    mode = request.headers.get("x-evalfinity-mode")
    if (
        request.method not in {"GET", "HEAD", "OPTIONS"}
        and mode
        and mode != session.controller.mode
    ):
        raise ActiveModeChanged("The active loop changed. Refresh the page before editing.")
    return session


Session = Annotated[AppSession, Depends(get_session)]


def create_app(
    controller: Controller | None = None,
    calls: CallHistory | None = None,
    catalog: LLMClient | None = None,
) -> FastAPI:
    """
    Builds the web app around one controller

    Args:
        controller: Owns the run and its settings.
        calls: The LLM call log bundled into exports, when kept.
        catalog: The client whose provider lists the models the setting may name.

    Returns:
        The FastAPI app, with the UI mounted at the root.
    """
    app = FastAPI(title="Evalfinity")
    if controller is not None:
        app.state.evalfinity_session = AppSession(controller, calls)

    @app.exception_handler(LoopError)
    async def loop_error(_: Request, error: LoopError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ActiveModeChanged)
    async def mode_changed(_: Request, error: ActiveModeChanged) -> JSONResponse:
        return JSONResponse({"detail": str(error), "mode_changed": True}, status_code=409)

    @app.exception_handler(KeyError)
    async def missing(_: Request, error: KeyError) -> JSONResponse:
        return JSONResponse({"detail": f"Unknown id {error}"}, status_code=404)

    @app.exception_handler(LLMError)
    async def llm_failed(_: Request, error: LLMError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=502)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, error: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    def state(controller: Controller) -> dict[str, object]:
        run = controller.run
        return {
            "mode": controller.mode,
            "decision_context_defaults": default_decision_context(),
            "run": run.to_dict(renders=False) if run else None,
            "busy": controller.busy,
            "settings": describe(controller.base, controller.overrides),
            "past": [
                {"number": p.get("number"), "rounds": p.get("round"), "ending": p.get("ending")}
                for p in controller.past
            ],
        }

    @app.get("/api/state")
    async def get_state(session: Session) -> dict[str, object]:
        return state(session.controller)

    @app.post("/api/mode")
    async def select_mode(body: ModeBody, session: Session) -> dict[str, object]:
        session.controller.switch_mode(body.mode)
        return state(session.controller)

    @app.post("/api/run")
    async def run(body: RunBody, session: Session) -> dict[str, object]:
        controller = session.controller
        current = controller.run
        if controller.mode != "decision" and (body.decision_context is not None or body.new_run):
            raise ValueError("Task context is available only in Decision Loop")
        context = (
            normalize_decision_context(body.decision_context)
            if body.decision_context is not None
            else None
        )
        if current is not None and current.prompt == body.prompt.strip() and not body.new_run:
            saved = current.decision_context
            if context is not None and (
                saved is None
                or dict(context, actions=context.get("actions", []))
                != dict(saved, actions=saved.get("actions", []))
            ):
                raise LoopError("Start a new run to change the task context")
            controller.resume()
        else:
            controller.start(body.prompt, decision_context=context)
        return state(controller)

    @app.post("/api/stop")
    async def stop(session: Session) -> dict[str, object]:
        await session.controller.stop()
        return state(session.controller)

    @app.post("/api/restart")
    async def restart(session: Session) -> dict[str, object]:
        await session.controller.restart()
        return state(session.controller)

    @app.post("/api/grade")
    async def grade(body: GradeBody, session: Session) -> dict[str, object]:
        session.controller.grade(body.sample_id, body.verdict, body.hard)
        return state(session.controller)

    @app.post("/api/end")
    async def end(body: EndBody, session: Session) -> dict[str, object]:
        await session.controller.end(body.outcome, body.note)
        return state(session.controller)

    @app.post("/api/pin")
    async def pin(body: PinBody, session: Session) -> dict[str, object]:
        session.controller.pin(body.sample_id, body.pinned)
        return state(session.controller)

    @app.post("/api/submit")
    async def submit(session: Session, body: SubmitBody | None = None) -> dict[str, object]:
        session.controller.submit(body.round if body else None)
        return state(session.controller)

    @app.post("/api/render")
    async def render(body: RenderBody, session: Session) -> dict[str, bool]:
        controller = session.controller
        run = controller.run
        if body.run_created_at is not None and (
            run is None or body.run_created_at != run.created_at
        ):
            raise LoopError("The run changed while rendering this sample")
        if len(body.data) > 900_000:
            raise ValueError("The PNG render is too large")
        controller.set_render(body.sample_id, body.data)
        return {"ok": True}

    @app.get("/api/models")
    async def models() -> list[dict[str, object]]:
        return await catalog.models() if catalog else []

    @app.put("/api/settings")
    async def put_settings(
        body: SettingsBody, request: Request, session: Session
    ) -> dict[str, object]:
        model_fields = ("model", "scenario_model", "inference_model", "evaluation_model")
        models = {
            field: str(body.values[field]).strip()
            for field in model_fields
            if body.values.get(field)
        }
        if catalog and models:
            listed = {str(row["id"]): row for row in await catalog.models() if not row.get("error")}
            session = await get_session(request)
            for model_id in models.values():
                if model_id and listed and model_id not in listed:
                    raise ValueError(f"the provider does not serve {model_id}")
            if (
                session.controller.mode == "design"
                and catalog.provider.style == "gateway"
                and listed.get(models.get("model", ""), {}).get("image") is False
            ):
                body.values["sample_view"] = "source"
        session.controller.set_settings(body.values)
        return state(session.controller)

    @app.post("/api/settings/reset")
    async def reset_settings(session: Session) -> dict[str, object]:
        session.controller.reset_settings()
        return state(session.controller)

    @app.get("/api/decision-policy")
    async def export_decision_policy(session: Session, download: bool = False) -> PlainTextResponse:
        run = session.controller.run
        policy = decision_policy(run) if run else None
        if policy is None:
            raise HTTPException(409, "Press I'm done to get this Decision Loop's policy")
        headers = (
            {"Content-Disposition": 'attachment; filename="decision-policy.txt"'}
            if download
            else None
        )
        return PlainTextResponse(policy, headers=headers)

    @app.get("/api/export")
    async def export(session: Session) -> StreamingResponse:
        controller, calls = session
        run = controller.run
        if run is None:
            raise HTTPException(409, "No run to export")
        data = build_zip(
            run,
            controller.run_settings,
            dict(controller.overrides),
            calls.read() if calls else "",
            controller.past,
        )
        name = f"evalfinity-run{run.number:02d}-round{run.round:02d}.zip"
        headers = {"Content-Disposition": f'attachment; filename="{name}"'}
        chunks = (data[offset : offset + 64 * 1024] for offset in range(0, len(data), 64 * 1024))
        return StreamingResponse(chunks, media_type="application/zip", headers=headers)

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
