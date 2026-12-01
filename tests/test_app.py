"""
Tests the JSON API and the export zip through the ASGI app
"""

import io
import json
import time
import zipfile
from collections.abc import Callable

from fastapi.testclient import TestClient

from evalloop.app import create_app
from evalloop.loop import Controller
from tests.conftest import FakeChat, color_world, text_of


def wait(client: TestClient, phase: str) -> dict:
    for _ in range(200):
        state = client.get("/api/state").json()
        if state["run"] and state["run"]["phase"] == phase and not state["busy"]:
            return state
        time.sleep(0.02)
    raise AssertionError(f"never reached {phase}")


def test_full_round_and_export(make_controller: Callable[..., tuple[Controller, FakeChat]]) -> None:
    controller, _ = make_controller(min_rounds=2)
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

        assert client.put("/api/settings", json={"values": {"output_format": "text"}}).is_success
        response = client.get("/api/export")
        assert response.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            assert {"run.json", "settings.json", "table.csv", "criteria.csv", "calls.jsonl"} <= set(
                names
            )
            assert any(n.startswith("samples/") and n.endswith(".svg") for n in names)
            assert any(n.startswith("renders/") for n in names)
            settings = json.loads(archive.read("settings.json"))
            assert settings["effective"]["output_format"] == "svg"


def test_settings_round_trip(make_controller: Callable[..., tuple[Controller, FakeChat]]) -> None:
    controller, _ = make_controller()
    with TestClient(create_app(controller)) as client:
        state = client.put("/api/settings", json={"values": {"decay": 0.6}}).json()
        row = next(r for r in state["settings"] if r["name"] == "decay")
        assert row["value"] == 0.6 and row["default"] == 0.8
        assert client.put("/api/settings", json={"values": {"decay": 3}}).status_code == 422
        state = client.post("/api/settings/reset").json()
        assert next(r for r in state["settings"] if r["name"] == "decay")["value"] is None


def test_restart_clears_the_run(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    controller, _ = make_controller()
    with TestClient(create_app(controller)) as client:
        client.post("/api/run", json={"prompt": "draw"})
        wait(client, "grading")
        assert client.post("/api/restart").json()["run"] is None
        assert client.get("/api/export").status_code == 409


def test_retry_builds_criteria_from_earlier_grades_in_the_same_round(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    def no_proposals(role: str, messages: list, schema: dict | None) -> str:
        if role == "propose":
            return '{"criteria":[]}'
        return color_world(role, messages, schema)

    controller, chat = make_controller(no_proposals)
    with TestClient(create_app(controller)) as client:
        assert client.post("/api/run", json={"prompt": "draw a square"}).is_success
        run = wait(client, "grading")["run"]
        assert client.post("/api/criteria/retry").status_code == 409
        for round_ in (1, 2):
            for sample in run["samples"]:
                if sample["round"] == round_:
                    assert client.post(
                        "/api/grade",
                        json={
                            "sample_id": sample["id"],
                            "verdict": 'fill="red"' not in sample["text"],
                        },
                    ).is_success
            assert client.post("/api/submit").is_success
            run = wait(client, "grading")["run"]
        assert run["round"] == 3 and not run["criteria"]

        current_id = run["samples"][-1]["id"]
        assert client.post("/api/grade", json={"sample_id": current_id, "verdict": True}).is_success
        before = wait(client, "grading")["run"]
        chat.calls.clear()
        chat.respond = color_world
        assert client.post("/api/criteria/retry").is_success
        recovered = wait(client, "grading")["run"]

        assert recovered["round"] == 3
        assert recovered["samples"] == before["samples"]
        assert [(c["text"], c["status"]) for c in recovered["criteria"]] == [("red fill", "active")]
        assert set(recovered["cells"]["c1"]) == {
            s["id"] for s in before["samples"] if s["round"] in (1, 2)
        }
        [proposal] = [messages for role, messages in chat.calls if role == "propose"]
        assert text_of(proposal).count("Output ") == 8
        assert all(role != "draft" for role, _ in chat.calls)


def test_render_rejects_upload_for_an_old_run(
    make_controller: Callable[..., tuple[Controller, FakeChat]],
) -> None:
    controller, _ = make_controller()
    with TestClient(create_app(controller)) as client:
        assert client.post("/api/run", json={"prompt": "draw"}).is_success
        first = wait(client, "grading")["run"]
        assert client.post("/api/run", json={"prompt": "draw something else"}).is_success
        second = wait(client, "grading")["run"]
        sample_id = first["samples"][0]["id"]
        assert sample_id == second["samples"][0]["id"]

        upload = {"sample_id": sample_id, "data": "data:image/png;base64,iVBORw0KGgo="}
        stale = client.post("/api/render", json={**upload, "run_created_at": first["created_at"]})
        assert stale.status_code == 409
        assert not wait(client, "grading")["run"]["samples"][0]["has_render"]

        current = client.post(
            "/api/render", json={**upload, "run_created_at": second["created_at"]}
        )
        assert current.is_success
        assert wait(client, "grading")["run"]["samples"][0]["has_render"]
