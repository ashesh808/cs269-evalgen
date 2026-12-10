"""Exercise the hosted app with isolated browser sessions and durable job stubs."""

import asyncio
import hmac
import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from evalfinity import cloud
from evalfinity.cloud_store import SessionConflict
from evalfinity.state import from_dict

BASE_URL = "https://evalfinity.example"
SESSION_SECRET = "test-only-signing-key-for-browser-sessions"
DRAFT_CALLS = '{"role": "draft", "text": "checkpointed draft"}\n'


@dataclass
class FakeWorkflow:
    run_id: str
    state: str = "running"

    async def status(self) -> str:
        return self.state

    async def terminate(self) -> None:
        self.state = "cancelled"


class FakeCloud:
    def __init__(self) -> None:
        self.sessions: dict[str, tuple[dict[str, Any], str]] = {}
        self.workflows: dict[str, FakeWorkflow] = {}
        self.read_barrier: asyncio.Barrier | None = None
        self.revision = 0

    async def read(self, session_id: str) -> tuple[dict[str, Any], str | None]:
        record, etag = self.sessions.get(session_id, ({}, None))
        record = deepcopy(record)
        if (barrier := self.read_barrier) is not None:
            if barrier.n_waiting == 1:
                self.read_barrier = None
            await asyncio.wait_for(barrier.wait(), timeout=5)
        return record, etag

    async def write(self, session_id: str, record: dict[str, Any], etag: str | None) -> None:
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

    def record_draft(self, session_id: str) -> str:
        """Simulate a completed workflow step and its committed progress."""
        record, etag = self.sessions[session_id]
        record = deepcopy(record)
        job = record["job"]
        run = from_dict(record["run"])
        sample = run.new_sample()
        sample.text = "checkpointed draft"
        sample.ready = True
        run.new_sample()  # an unfinished sibling in the same batch
        record["run"] = run.to_dict()
        job["calls"] = DRAFT_CALLS
        asyncio.run(self.write(session_id, record, etag))
        return job["workflow_id"]


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> FakeCloud:
    backend = FakeCloud()
    monkeypatch.delenv("EVALFINITY_CLASS_CODE", raising=False)
    monkeypatch.setenv("EVALFINITY_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setattr(cloud, "read_session", backend.read)
    monkeypatch.setattr(cloud, "write_session", backend.write)
    monkeypatch.setattr(cloud, "start", backend.start)
    monkeypatch.setattr(cloud, "get_run", backend.workflows.__getitem__)
    return backend


def signed_session(client: TestClient) -> str:
    session_id, signature = client.cookies[cloud.COOKIE].split(".")
    assert signature == hmac.digest(SESSION_SECRET.encode(), session_id.encode(), "sha256").hex()
    return session_id


def open_session(client: TestClient) -> str:
    response = client.get("/api/state")
    assert response.is_success
    cookie_attributes = response.headers["Set-Cookie"].lower()
    assert all(flag in cookie_attributes for flag in ("httponly", "secure", "samesite=lax"))
    assert response.json()["run"] is None
    return signed_session(client)


def test_public_app_opens_a_session_and_catalog_is_stateless(
    services: FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def models(_: cloud.LLMClient) -> list[dict[str, str]]:
        return [{"id": "test/model", "name": "Test model"}]

    monkeypatch.setattr(cloud.LLMClient, "models", models)
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        response = client.get("/api/models")
        assert response.is_success
        assert response.json() == [{"id": "test/model", "name": "Test model"}]
        assert cloud.COOKIE not in client.cookies

        page = client.get("/", follow_redirects=False)
        assert page.is_success and "<title>Evalfinity</title>" in page.text
        assert page.headers["Cache-Control"] == "private, no-store"
        session_id = signed_session(client)
        assert client.get("/api/state").json()["run"] is None
        assert signed_session(client) == session_id
        assert services.sessions == {}


def test_tampered_cookie_starts_a_fresh_private_session(services: FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        session_id = open_session(client)
        assert client.post("/api/run", json={"prompt": "private prompt"}).is_success
        client.cookies.clear()
        client.cookies.set(cloud.COOKIE, f"{session_id}.{'0' * 64}", domain="evalfinity.example")
        assert open_session(client) != session_id
        assert services.sessions[session_id][0]["run"]["prompt"] == "private prompt"


def test_browser_sessions_reserve_jobs_and_isolate_runs(services: FakeCloud) -> None:
    app = cloud.create_cloud_app()
    with TestClient(app, base_url=BASE_URL) as first, TestClient(app, base_url=BASE_URL) as second:
        response = first.post("/api/run", json={"prompt": "draw a square"})
        assert response.is_success
        assert response.headers["Cache-Control"] == "private, no-store"
        first_id = signed_session(first)
        second_id = open_session(second)
        assert first_id != second_id
        record, _ = services.sessions[first_id]
        assert record["run"]["phase"] == "drafting"
        assert record["job"]["workflow_id"] in services.workflows
        assert second.get("/api/state").json()["run"] is None
        assert second.get("/api/export").status_code == 409

        assert second.post("/api/run", json={"prompt": "write a poem"}).is_success
        assert second.get("/api/state").json()["run"]["prompt"] == "write a poem"
        assert first.get("/api/state").json()["run"]["prompt"] == "draw a square"


def test_concurrent_start_only_reserves_one_job(services: FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        open_session(client)
        services.read_barrier = asyncio.Barrier(2)

        def start(prompt: str) -> tuple[int, dict[str, Any]]:
            response = client.post("/api/run", json={"prompt": prompt})
            return response.status_code, response.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(start, ("a square", "a circle")))
        assert set(results) == {200, 409}
        assert results[409]["retry"] is True
        assert len(services.workflows) == 1
        assert client.get("/api/state").json()["run"]["prompt"] == results[200]["run"]["prompt"]


def test_stop_keeps_checkpointed_drafts_and_calls_for_resume(services: FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        session_id = open_session(client)
        body = {"prompt": "write a poem"}
        assert client.post("/api/run", json=body).is_success
        workflow_id = services.record_draft(session_id)

        response = client.post("/api/stop")
        assert response.is_success
        stopped = response.json()
        assert stopped["busy"] is False
        assert stopped["run"]["phase"] == "stopped"
        assert stopped["run"]["resume_phase"] == "drafting"
        assert [sample["text"] for sample in stopped["run"]["samples"] if sample["ready"]] == [
            "checkpointed draft"
        ]
        record, _ = services.sessions[session_id]
        assert record["job"] is None and record["calls"] == DRAFT_CALLS
        assert services.workflows[workflow_id].state == "cancelled"
        assert client.post("/api/run", json=body).is_success
        assert len(services.workflows) == 2
        assert client.get("/api/state").json()["run"]["samples"] == stopped["run"]["samples"]


def test_diverged_run_remains_in_zip_after_starting_the_next_job(services: FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=BASE_URL) as client:
        session_id = open_session(client)
        assert client.post("/api/run", json={"prompt": "write a poem"}).is_success
        first_job = services.record_draft(session_id)
        response = client.post("/api/end", json={"outcome": "diverged", "note": ""})
        assert response.is_success
        state = response.json()
        assert state["run"]["number"] == 2 and state["run"]["phase"] == "drafting"
        assert state["past"][0]["ending"]["outcome"] == "diverged"
        assert services.workflows[first_job].state == "cancelled"
        assert len(services.workflows) == 2

        exported = client.get("/api/export")
        assert exported.is_success and exported.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            earlier = json.loads(archive.read("past/run-01.json"))
            assert earlier["ending"]["outcome"] == "diverged"
            assert earlier["samples"][0]["text"] == "checkpointed draft"
            assert archive.read("calls.jsonl").decode() == DRAFT_CALLS
