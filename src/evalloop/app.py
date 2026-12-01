"""
Serves the single-page UI and a small JSON API over the run controller

The page polls /api/state while work is in flight, so the API needs no streaming
"""

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from evalloop.config import describe
from evalloop.export import build_zip
from evalloop.llm import CallLog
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


def create_app(controller: Controller, calls: CallLog | None = None) -> FastAPI:
    """
    Builds the web app around one controller

    Args:
        controller: Owns the run and its settings.
        calls: The LLM call log bundled into exports, when kept.

    Returns:
        The FastAPI app, with the UI mounted at the root.
    """
    app = FastAPI(title="EvalLoop")

    @app.exception_handler(LoopError)
    async def loop_error(_: Request, error: LoopError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(KeyError)
    async def missing(_: Request, error: KeyError) -> JSONResponse:
        return JSONResponse({"detail": f"Unknown id {error}"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, error: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    def state() -> dict[str, object]:
        run = controller.run
        return {
            "run": run.to_dict(renders=False) if run else None,
            "busy": controller.busy,
            "settings": describe(controller.base, controller.overrides),
        }

    @app.get("/api/state")
    async def get_state() -> dict[str, object]:
        return state()

    @app.post("/api/run")
    async def run(body: RunBody) -> dict[str, object]:
        current = controller.run
        if current is not None and current.prompt == body.prompt.strip():
            controller.resume()
        else:
            controller.start(body.prompt)
        return state()

    @app.post("/api/stop")
    async def stop() -> dict[str, object]:
        await controller.stop()
        return state()

    @app.post("/api/restart")
    async def restart() -> dict[str, object]:
        await controller.restart()
        return state()

    @app.post("/api/grade")
    async def grade(body: GradeBody) -> dict[str, object]:
        controller.grade(body.sample_id, body.verdict)
        return state()

    @app.post("/api/submit")
    async def submit() -> dict[str, object]:
        controller.submit()
        return state()

    @app.post("/api/render")
    async def render(body: RenderBody) -> dict[str, bool]:
        run = controller.run
        if body.run_created_at is not None and (
            run is None or body.run_created_at != run.created_at
        ):
            raise LoopError("The run changed while rendering this sample")
        controller.set_render(body.sample_id, body.data)
        return {"ok": True}

    @app.put("/api/settings")
    async def put_settings(body: SettingsBody) -> dict[str, object]:
        controller.set_settings(body.values)
        return state()

    @app.post("/api/settings/reset")
    async def reset_settings() -> dict[str, object]:
        controller.reset_settings()
        return state()

    @app.get("/api/export")
    async def export() -> Response:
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
