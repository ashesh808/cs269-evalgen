"""
Serves the single-page UI and a small JSON API over the run controller

The page polls /api/state while work is in flight, so the API needs no streaming
"""

from pathlib import Path
from typing import Annotated, NamedTuple

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from evalloop.config import describe
from evalloop.export import build_zip
from evalloop.gateway import GatewayCatalogError, GatewayModelSummary, gateway_models
from evalloop.llm import CallHistory
from evalloop.loop import Controller, LoopError

WEB = Path(__file__).parent / "web"


class RunBody(BaseModel):
    prompt: str


class GradeBody(BaseModel):
    sample_id: str
    verdict: bool | None


class RenderBody(BaseModel):
    sample_id: str
    data: str
    run_created_at: float | None = None


class SettingsBody(BaseModel):
    values: dict[str, object]


class AppSession(NamedTuple):
    controller: Controller
    calls: CallHistory | None


def get_session(request: Request) -> AppSession:
    if hasattr(request.state, "evalloop_session"):
        return request.state.evalloop_session
    return request.app.state.evalloop_session


Session = Annotated[AppSession, Depends(get_session)]


def create_app(
    controller: Controller | None = None,
    calls: CallHistory | None = None,
    *,
    gateway_catalog: bool = False,
) -> FastAPI:
    """
    Builds the web app around one controller

    Args:
        controller: Owns the run and its settings.
        calls: The LLM call log bundled into exports, when kept.
        gateway_catalog: Offer the public Vercel AI Gateway model catalog.

    Returns:
        The FastAPI app, with the UI mounted at the root.
    """
    app = FastAPI(title="EvalLoop")
    if controller is not None:
        app.state.evalloop_session = AppSession(controller, calls)

    @app.exception_handler(LoopError)
    async def loop_error(_: Request, error: LoopError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(KeyError)
    async def missing(_: Request, error: KeyError) -> JSONResponse:
        return JSONResponse({"detail": f"Unknown id {error}"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, error: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    def state(controller: Controller) -> dict[str, object]:
        run = controller.run
        return {
            "run": run.to_dict(renders=False) if run else None,
            "busy": controller.busy,
            "settings": describe(controller.base, controller.overrides),
            "model_catalog": "gateway" if gateway_catalog else None,
        }

    if gateway_catalog:

        @app.get("/api/models")
        async def get_models(response: Response) -> dict[str, tuple[GatewayModelSummary, ...]]:
            try:
                models = await gateway_models()
            except GatewayCatalogError as error:
                raise HTTPException(503, "The Gateway model catalog is unavailable") from error
            response.headers["Cache-Control"] = "public, max-age=300, s-maxage=300"
            return {"models": models}

    @app.get("/api/state")
    async def get_state(session: Session) -> dict[str, object]:
        return state(session.controller)

    @app.post("/api/run")
    async def run(body: RunBody, session: Session) -> dict[str, object]:
        controller = session.controller
        current = controller.run
        if current is not None and current.prompt == body.prompt.strip():
            controller.resume()
        else:
            controller.start(body.prompt)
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
        session.controller.grade(body.sample_id, body.verdict)
        return state(session.controller)

    @app.post("/api/submit")
    async def submit(session: Session) -> dict[str, object]:
        session.controller.submit()
        return state(session.controller)

    @app.post("/api/criteria/retry")
    async def retry_criteria(session: Session) -> dict[str, object]:
        session.controller.retry_criteria()
        return state(session.controller)

    @app.post("/api/render")
    async def render(body: RenderBody, session: Session) -> dict[str, bool]:
        controller = session.controller
        run = controller.run
        if body.run_created_at is not None and (
            run is None or body.run_created_at != run.created_at
        ):
            raise LoopError("The run changed while rendering this sample")
        controller.set_render(body.sample_id, body.data)
        return {"ok": True}

    @app.put("/api/settings")
    async def put_settings(body: SettingsBody, session: Session) -> dict[str, object]:
        session.controller.set_settings(body.values)
        return state(session.controller)

    @app.post("/api/settings/reset")
    async def reset_settings(session: Session) -> dict[str, object]:
        session.controller.reset_settings()
        return state(session.controller)

    @app.get("/api/export")
    async def export(session: Session) -> Response:
        controller, calls = session
        run = controller.run
        if run is None:
            raise HTTPException(409, "No run to export")
        data = build_zip(
            run, controller.run_settings, dict(controller.overrides), calls.read() if calls else ""
        )
        name = f"evalloop-round{run.round:02d}.zip"
        headers = {"Content-Disposition": f'attachment; filename="{name}"'}
        return Response(data, media_type="application/zip", headers=headers)

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
