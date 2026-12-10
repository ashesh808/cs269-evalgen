"""Exercise Decision Loop task context across hosted requests and saved runs."""

import asyncio
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from evalfinity import cloud, cloud_store, cloud_worker
from evalfinity.llm import Message
from tests import test_hosted as hosted
from tests.conftest import text_of

services = hosted.services

PROMPT = "Get me lunch from DoorDash."
CONTEXT = {
    "scope": "one_time",
    "sources": [{"name": "DoorDash listings", "fields": ["Price", "Delivery estimate"]}],
    "facts": [{"label": "Delivery area", "value": "Example guest office"}],
}


def test_default_task_context_is_one_time_and_stays_private(services: hosted.FakeCloud) -> None:
    app = cloud.create_cloud_app()
    with (
        TestClient(app, base_url=hosted.BASE_URL) as first,
        TestClient(app, base_url=hosted.BASE_URL) as second,
    ):
        first_id = hosted.open_session(first)
        second_id = hosted.open_session(second)
        assert first_id != second_id
        assert first.post("/api/mode", json={"mode": "decision"}).is_success
        assert second.post("/api/mode", json={"mode": "decision"}).is_success

        defaults = first.get("/api/state").json()["decision_context_defaults"]
        assert defaults == {
            "scope": "one_time",
            "sources": [
                {
                    "name": "Requested service or public listings",
                    "fields": ["Price", "Availability", "Estimated time"],
                }
            ],
            "facts": [],
            "actions": [],
        }
        started = first.post("/api/run", json={"prompt": PROMPT, "decision_context": CONTEXT})
        assert started.is_success
        assert started.json()["run"]["decision_context"] == CONTEXT
        assert services.sessions[first_id][0]["run"]["decision_context"] == CONTEXT

        started_second = second.post("/api/run", json={"prompt": PROMPT})
        assert started_second.is_success
        assert started_second.json()["run"]["decision_context"] == defaults
        assert services.sessions[second_id][0]["run"]["decision_context"] == defaults
        assert "Example guest office" not in second.get("/api/state").text

        assert first.post("/api/stop").is_success
        design = first.post("/api/mode", json={"mode": "design"})
        assert design.is_success and design.json()["run"] is None
        assert "Example guest office" not in design.text
        restored = first.post("/api/mode", json={"mode": "decision"})
        assert restored.is_success
        assert restored.json()["run"]["decision_context"] == CONTEXT
        finishing = first.post("/api/end", json={"outcome": "converged"})
        assert finishing.is_success and finishing.json()["run"]["phase"] == "finishing"
        assert first.get("/api/decision-policy").status_code == 409
        assert first.post("/api/stop").is_success
        assert first.get("/api/state").json()["run"]["decision_context"] == CONTEXT


@pytest.mark.parametrize(
    "context",
    [
        {**CONTEXT, "scope": "proactive"},
        {**CONTEXT, "sources": [{"name": "DoorDash listings", "fields": "Price"}]},
        {**CONTEXT, "sources": [{"name": "Provided by you", "fields": ["Price"]}]},
        {**CONTEXT, "facts": [{"label": "Address"}]},
        {**CONTEXT, "actions": ["Place order", "place  order"]},
        {**CONTEXT, "actions": ["Place order: rice bowl"]},
    ],
)
def test_invalid_context_does_not_start_a_hosted_run(
    services: hosted.FakeCloud, context: dict[str, object]
) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        saved = services.sessions[session_id]

        response = client.post("/api/run", json={"prompt": PROMPT, "decision_context": context})

        assert response.status_code == 422
        assert services.sessions[session_id] == saved
        assert services.workflows == {}


def test_design_run_rejects_decision_context(services: hosted.FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        hosted.open_session(client)
        response = client.post(
            "/api/run", json={"prompt": "Draw a lunch tray", "decision_context": CONTEXT}
        )
        assert response.status_code == 422
        assert client.get("/api/state").json()["run"] is None
        assert services.sessions == {} and services.workflows == {}


def test_rated_run_preserves_context_until_an_explicit_new_run(
    services: hosted.FakeCloud,
) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        assert client.post(
            "/api/run", json={"prompt": PROMPT, "decision_context": CONTEXT}
        ).is_success
        first_job = services.record_draft(session_id)
        assert client.post("/api/grade", json={"sample_id": "s1", "verdict": False}).is_success
        response = client.post("/api/stop")
        assert response.is_success
        stopped = response.json()["run"]
        assert stopped["samples"][0]["verdict"] is False
        assert stopped["decision_context"] == CONTEXT
        assert services.workflows[first_job].state == "cancelled"

        changed = {"scope": "recurring", "sources": [], "actions": ["Place order"]}
        replacement = {"prompt": PROMPT, "decision_context": changed}
        saved = services.sessions[session_id]
        rejected = client.post("/api/run", json=replacement)
        assert rejected.status_code == 409
        assert services.sessions[session_id] == saved
        assert len(services.workflows) == 1

        resumed = client.post(
            "/api/run",
            json={"prompt": PROMPT, "decision_context": {**CONTEXT, "actions": []}},
        )
        assert resumed.is_success
        resumed_run = resumed.json()["run"]
        assert resumed_run["created_at"] == stopped["created_at"]
        assert resumed_run["decision_context"] == CONTEXT
        assert resumed_run["samples"] == stopped["samples"]
        assert len(services.workflows) == 2
        assert client.post("/api/stop").is_success

        replaced = client.post("/api/run", json={**replacement, "new_run": True})
        assert replaced.is_success
        new_run = replaced.json()["run"]
        assert new_run["created_at"] != stopped["created_at"]
        saved_context = {**changed, "facts": []}
        assert new_run["decision_context"] == saved_context
        assert new_run["samples"] == []
        assert services.sessions[session_id][0]["run"]["decision_context"] == saved_context


def test_legacy_decision_run_can_resume_with_its_prior_ratings(services: hosted.FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        assert client.post("/api/run", json={"prompt": PROMPT}).is_success
        services.record_draft(session_id)
        assert client.post("/api/grade", json={"sample_id": "s1", "verdict": True}).is_success
        assert client.post("/api/stop").is_success
        saved, etag = services.sessions[session_id]
        legacy = deepcopy(saved)
        legacy["run"].pop("decision_context")
        asyncio.run(services.write(session_id, legacy, etag))

        readback = client.get("/api/state").json()["run"]
        assert readback.get("decision_context") is None
        assert readback["samples"][0]["verdict"] is True

        resumed = client.post("/api/run", json={"prompt": PROMPT})
        assert resumed.is_success
        resumed_run = resumed.json()["run"]
        assert resumed_run["created_at"] == readback["created_at"]
        assert resumed_run.get("decision_context") is None
        assert resumed_run["samples"] == readback["samples"]


def test_hosted_drafting_rejects_observations_without_enabled_sources(
    services: hosted.FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cloud_store, "read_session", services.read)
    monkeypatch.setattr(cloud_store, "write_session", services.write)
    monkeypatch.setattr(cloud_worker, "read_phase", cloud_worker.read_phase.func)
    monkeypatch.setattr(cloud_worker, "publish_phase", cloud_worker.publish_phase.func)

    action = "Check whether DoorDash can deliver lunch."
    baseline = {
        "title": "Order lunch from DoorDash",
        "facts": [],
        "options": [],
        "unknown": "Which restaurant the user prefers.",
        "action": action,
        "detail": "",
    }
    fabricated = {
        **baseline,
        "facts": [
            {
                "label": "Food at home",
                "value": "leftover pasta",
                "source": "Fixture private pantry inventory",
            }
        ],
    }
    replies = iter([fabricated, baseline])

    async def call_model(
        messages: list[Message],
        role: str,
        model: str,
        thinking: bool,
        temperature: float,
        max_tokens: int,
        schema: dict[str, object] | None,
    ) -> cloud_worker.ModelResult:
        assert "Example guest office" in text_of(messages)
        if role == "starter":
            criteria = [{"kind": "must", "text": "Stays within the delivery area."}]
            starter = {"domain": "Lunch Ordering", "objective": "Order lunch", "criteria": criteria}
            return {"text": json.dumps(starter), "error": None, "records": []}
        assert role == "scenario"
        assert "Fixture private pantry inventory" not in text_of(messages)
        family = {
            "baseline": next(replies),
            "variants": [
                {
                    "target": "action",
                    "index": 0,
                    "field": 0,
                    "value": "Ask which DoorDash restaurant to use.",
                }
            ],
        }
        return {"text": json.dumps(family), "error": None, "records": []}

    monkeypatch.setattr(cloud_worker, "call_model", call_model)

    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        assert client.put("/api/settings", json={"values": {"num_samples": 2}}).is_success
        context = {**CONTEXT, "sources": []}
        assert client.post(
            "/api/run", json={"prompt": PROMPT, "decision_context": context}
        ).is_success

        job = services.sessions[session_id][0]["job"]
        asyncio.run(cloud_worker.run_phase.func(session_id, job["id"]))

        ready = client.get("/api/state").json()["run"]
        assert ready["phase"] == "grading"
        assert ready["decision_context"] == context
        samples = [sample for sample in ready["samples"] if sample["ready"]]
        assert len(samples) == 2
        assert samples[0]["decision"] == action
        assert all("leftover pasta" not in sample["text"] for sample in samples)
        assert all("Example guest office" in sample["text"] for sample in samples)
