"""
Tests the JSON API and the export zip through the ASGI app
"""

import io
import time
import zipfile
from collections.abc import Callable

from fastapi.testclient import TestClient

from evalfinity.app import create_app
from evalfinity.loop import Controller
from tests.conftest import FakeChat


def wait(client: TestClient, phase: str) -> dict:
    for _ in range(200):
        state = client.get("/api/state").json()
        if state["run"] and state["run"]["phase"] == phase and not state["busy"]:
            return state
        time.sleep(0.02)
    raise AssertionError(f"never reached {phase}")


def test_full_round_and_export(make_controller: Callable[..., tuple[Controller, FakeChat]]) -> None:
    controller, _ = make_controller()
    with TestClient(create_app(controller)) as client:
        assert client.get("/").status_code == 200
        assert client.post("/api/run", json={"prompt": "draw"}).status_code == 200
        state = wait(client, "grading")
        samples = [s for s in state["run"]["samples"] if s["round"] == 1]
        assert all(s["render"] is None for s in samples)
        png = "data:image/png;base64,iVBORw0KGgo="
        assert client.post(
            "/api/render", json={"sample_id": samples[0]["id"], "data": png}
        ).is_success
        assert client.post("/api/submit").status_code == 409
        for s in samples:
            body = {"sample_id": s["id"], "verdict": 'fill="red"' not in s["text"]}
            assert client.post("/api/grade", json=body).is_success
        assert client.post("/api/submit").is_success
        state = wait(client, "grading")
        assert state["run"]["round"] == 2

        response = client.get("/api/export")
        assert response.headers["content-type"] == "application/zip"
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        assert {"run.json", "settings.json", "table.csv", "criteria.csv", "calls.jsonl"} <= set(
            names
        )
        assert any(n.startswith("samples/") for n in names)
        assert any(n.startswith("renders/") for n in names)


def test_settings_round_trip(make_controller: Callable[..., tuple[Controller, FakeChat]]) -> None:
    controller, _ = make_controller()
    with TestClient(create_app(controller)) as client:
        state = client.put("/api/settings", json={"values": {"tolerance": 0.2}}).json()
        row = next(r for r in state["settings"] if r["name"] == "tolerance")
        assert row["value"] == 0.2 and row["default"] == 0.0
        assert client.put("/api/settings", json={"values": {"tolerance": 0.9}}).status_code == 422
        state = client.post("/api/settings/reset").json()
        assert next(r for r in state["settings"] if r["name"] == "tolerance")["value"] is None


def test_restart_clears_the_run(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    controller, _ = make_controller()
    with TestClient(create_app(controller)) as client:
        client.post("/api/run", json={"prompt": "draw"})
        wait(client, "grading")
        assert client.post("/api/restart").json()["run"] is None
        assert client.get("/api/export").status_code == 409
