"""Tests hosted session and workflow behavior through the HTTPS app."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from evalloop import cloud
from evalloop.cloud_store import SessionConflict

BASE_URL = "https://evalloop.example"


@dataclass
class FakeWorkflow:
    run_id: str
    phase: str = "running"

    async def status(self) -> str:
        return self.phase

    async def terminate(self) -> None:
        self.phase = "cancelled"


class FakeCloud:
    def __init__(self) -> None:
        self.sessions: dict[str, tuple[dict[str, Any], str]] = {}
        self.workflows: dict[str, FakeWorkflow] = {}
        self.read_barrier: asyncio.Barrier | None = None
        self.revision = 0

    async def read_session(self, session_id: str) -> tuple[dict[str, Any], str | None]:
        record, etag = self.sessions.get(session_id, ({}, None))
        record = deepcopy(record)
        barrier = self.read_barrier
        if barrier is not None:
            if barrier.n_waiting == 1:
                self.read_barrier = None
            await asyncio.wait_for(barrier.wait(), timeout=5)
        return record, etag

    async def write_session(
        self, session_id: str, record: dict[str, Any], etag: str | None
    ) -> None:
        if self.sessions.get(session_id, ({}, None))[1] != etag:
            raise SessionConflict("The session changed")
        self.revision += 1
        self.sessions[session_id] = deepcopy(record), str(self.revision)

    async def start(self, phase: object, session_id: str, job_id: str) -> FakeWorkflow:
        assert phase is cloud.run_phase
        job = self.sessions[session_id][0]["job"]
        assert job["id"] == job_id and job["workflow_id"] is None
        workflow = FakeWorkflow(f"workflow-{len(self.workflows) + 1}")
        self.workflows[workflow.run_id] = workflow
        return workflow


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> FakeCloud:
    backend = FakeCloud()
    monkeypatch.setenv("EVALGEN_API_KEY", "test-model-key")
    monkeypatch.setattr(cloud, "read_session", backend.read_session)
    monkeypatch.setattr(cloud, "write_session", backend.write_session)
    monkeypatch.setattr(cloud, "start", backend.start)
    monkeypatch.setattr(cloud, "get_run", backend.workflows.__getitem__)
    return backend


def test_run_persists_workflow_and_isolates_browser_sessions(services: FakeCloud) -> None:
    app = cloud.create_cloud_app()
    with TestClient(app, base_url=BASE_URL) as first, TestClient(app, base_url=BASE_URL) as second:
        response = first.post("/api/run", json={"prompt": "draw a square"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        cookie_header = response.headers["Set-Cookie"].lower()
        assert all(flag in cookie_header for flag in ("httponly", "secure", "samesite=strict"))
        session_id = first.cookies[cloud.COOKIE]
        record, _ = services.sessions[session_id]
        assert record["run"]["prompt"] == "draw a square"
        assert record["job"]["phase"] == "drafting"
        assert record["job"]["workflow_id"] in services.workflows
        assert first.get("/api/state").json()["busy"] is True

        assert second.get("/api/state").json()["run"] is None
        assert second.cookies[cloud.COOKIE] != session_id
        assert second.post("/api/run", json={"prompt": "write a poem"}).is_success
        assert second.get("/api/state").json()["run"]["prompt"] == "write a poem"
        assert first.get("/api/state").json()["run"]["prompt"] == "draw a square"


def test_concurrent_run_requests_reserve_only_one_workflow(services: FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        assert client.get("/api/state").is_success
        services.read_barrier = asyncio.Barrier(2)

        def run(prompt: str) -> tuple[int, dict[str, Any]]:
            response = client.post("/api/run", json={"prompt": prompt})
            return response.status_code, response.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(run, ("first prompt", "second prompt")))
        assert set(results) == {200, 409}
        assert results[409]["retry"] is True
        assert len(services.workflows) == 1
        assert client.get("/api/state").json()["run"]["prompt"] == results[200]["run"]["prompt"]


def test_stop_clears_and_cancels_the_workflow(services: FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        assert client.post("/api/run", json={"prompt": "draw a square"}).is_success
        session_id = client.cookies[cloud.COOKIE]
        workflow_id = services.sessions[session_id][0]["job"]["workflow_id"]

        response = client.post("/api/stop")
        assert response.is_success
        state = response.json()
        assert state["run"]["phase"] == "stopped"
        assert state["run"]["resume_phase"] == "drafting"
        assert state["busy"] is False
        assert services.sessions[session_id][0]["job"] is None
        assert services.workflows[workflow_id].phase == "cancelled"


def test_state_releases_a_failed_workflow_for_retry(services: FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        assert client.post("/api/run", json={"prompt": "draw a square"}).is_success
        session_id = client.cookies[cloud.COOKIE]
        workflow_id = services.sessions[session_id][0]["job"]["workflow_id"]
        services.workflows[workflow_id].phase = "failed"

        state = client.get("/api/state").json()
        assert state["busy"] is False
        assert state["run"]["phase"] == "error"
        assert state["run"]["resume_phase"] == "drafting"
        assert services.sessions[session_id][0]["job"] is None
        assert client.post("/api/run", json={"prompt": "draw a square"}).is_success
        assert len(services.workflows) == 2
