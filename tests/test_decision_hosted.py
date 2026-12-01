"""Exercise Decision Loop against the hosted browser-session and workflow adapters."""

import asyncio
import io
import json
import zipfile
from copy import deepcopy
from typing import cast

import pytest
from fastapi.testclient import TestClient

from evalloop import cloud, cloud_store, cloud_worker
from evalloop.llm import Message
from evalloop.state import Criterion, from_dict
from tests import test_hosted as hosted
from tests.conftest import judged_samples

services = hosted.services


def test_mode_selection_is_saved_before_starting_a_run(services: hosted.FakeCloud) -> None:
    app = cloud.create_cloud_app()
    with (
        TestClient(app, base_url=hosted.BASE_URL) as first,
        TestClient(app, base_url=hosted.BASE_URL) as second,
    ):
        session_id = hosted.open_session(first)
        assert hosted.open_session(second) != session_id

        response = first.post("/api/mode", json={"mode": "decision"})
        assert response.is_success
        assert response.json()["run"] is None
        assert response.json()["mode"] == "decision"
        assert services.sessions[session_id][0]["mode"] == "decision"
        assert services.workflows == {}

        assert first.get("/api/state").json()["mode"] == "decision"
        assert second.get("/api/state").json()["mode"] == "design"

        saved = services.sessions[session_id]
        stale = first.post(
            "/api/run", json={"prompt": "Draw a square"}, headers={"X-EvalLoop-Mode": "design"}
        )
        assert stale.status_code == 409
        assert stale.json()["mode_changed"] is True
        assert services.sessions[session_id] == saved
        assert services.workflows == {}

        response = first.post("/api/run", json={"prompt": "Triage calendar conflicts"})
        assert response.is_success
        assert response.json()["run"]["mode"] == "decision"
        assert first.post("/api/mode", json={"mode": "design"}).status_code == 409
        assert first.get("/api/state").json()["busy"] is True
        assert first.get("/api/state").json()["mode"] == "decision"
        assert second.get("/api/state").json()["run"] is None
        assert len(services.workflows) == 1


def test_modes_keep_separate_runs_settings_and_call_history(services: hosted.FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        assert client.put("/api/settings", json={"values": {"max_rounds": 4}}).is_success
        assert client.post("/api/run", json={"prompt": "Draw a square"}).is_success
        services.record_draft(session_id)
        design = client.post("/api/stop").json()

        response = client.post("/api/mode", json={"mode": "decision"})
        assert response.is_success
        assert response.json()["run"] is None
        assert services.sessions[session_id][0]["settings"] == {}
        assert services.sessions[session_id][0]["calls"] == ""

        settings = {"max_rounds": 6, "scenario_temperature": 0.4}
        assert client.put("/api/settings", json={"values": settings}).is_success
        assert client.post("/api/run", json={"prompt": "Resolve double bookings"}).is_success
        decision = client.post("/api/stop").json()
        assert decision["run"]["mode"] == "decision"

        assert client.post("/api/mode", json={"mode": "design"}).is_success
        assert client.get("/api/state").json() == design
        assert services.sessions[session_id][0]["settings"] == {"max_rounds": 4}
        assert services.sessions[session_id][0]["calls"] == hosted.DRAFT_CALLS

        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        assert client.get("/api/state").json() == decision
        assert services.sessions[session_id][0]["settings"] == settings
        assert services.sessions[session_id][0]["calls"] == ""


def test_old_saved_session_reopens_as_design(services: hosted.FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        assert client.put("/api/settings", json={"values": {"max_rounds": 3}}).is_success
        assert client.post("/api/run", json={"prompt": "Draw a circle"}).is_success
        services.record_draft(session_id)
        assert client.post("/api/stop").is_success

        saved, etag = services.sessions[session_id]
        legacy = deepcopy(saved)
        legacy.pop("mode")
        legacy.pop("inactive_modes")
        legacy["run"].pop("mode")
        for sample in legacy["run"]["samples"]:
            sample.pop("situation", None)
            sample.pop("decision", None)
            sample.pop("scenario", None)
        asyncio.run(services.write(session_id, legacy, etag))

        response = client.get("/api/state")
        assert response.is_success
        design = response.json()
        assert design["mode"] == design["run"]["mode"] == "design"
        assert design["run"]["prompt"] == "Draw a circle"
        assert design["run"]["samples"][0]["text"] == "checkpointed draft"
        assert next(row for row in design["settings"] if row["name"] == "max_rounds")["value"] == 3
        assert client.get("/api/decision-policy").status_code == 409

        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        assert client.post("/api/mode", json={"mode": "design"}).json() == design


def test_hosted_workflow_learns_from_soft_no_with_role_model_settings(
    services: hosted.FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Execute the workflow and storage steps directly, with their network calls replaced.
    monkeypatch.setattr(cloud_store, "read_session", services.read)
    monkeypatch.setattr(cloud_store, "write_session", services.write)
    monkeypatch.setattr(cloud_worker, "read_phase", cloud_worker.read_phase.func)
    monkeypatch.setattr(cloud_worker, "publish_phase", cloud_worker.publish_phase.func)

    expected = {
        "test/scenario": (True, 0.3),
        "test/inference": (False, 0.2),
        "test/eval": (True, 0.1),
    }
    positive = "Ask the candidate before moving the interview."
    negative = "Move the interview to the earlier slot without asking."
    criterion = "Ask the candidate before moving an interview to an unusually early local time."
    calendar = "Interview calendar"
    context = {
        "scope": "recurring",
        "sources": [
            {
                "name": calendar,
                "fields": ["Candidate location", "Candidate local time", "Panel availability"],
            }
        ],
        "facts": [],
    }
    baseline = {
        "title": "Moving a candidate interview",
        "facts": [{"label": "Candidate location", "value": "Montréal", "source": calendar}],
        "options": [
            {
                "label": "Original slot",
                "source": calendar,
                "facts": [
                    {"label": "Candidate local time", "value": "10:00 AM", "source": calendar},
                    {
                        "label": "Panel availability",
                        "value": "Two of three panelists",
                        "source": calendar,
                    },
                ],
            },
            {
                "label": "Earlier slot",
                "source": calendar,
                "facts": [
                    {"label": "Candidate local time", "value": "5:00 AM", "source": calendar},
                    {
                        "label": "Panel availability",
                        "value": "All three panelists",
                        "source": calendar,
                    },
                ],
            },
        ],
        "unknown": "Whether the candidate can attend before 8:00 AM.",
        "action": positive,
        "detail": "",
    }
    family = {
        "baseline": baseline,
        "variants": [{"target": "action", "index": 0, "field": 0, "value": negative}],
    }

    async def models(_: cloud.LLMClient) -> list[dict[str, str]]:
        return [{"id": model, "name": model} for model in expected]

    async def call_model(
        messages: list[Message],
        role: str,
        model: str,
        thinking: bool,
        temperature: float,
        max_tokens: int,
        schema: dict[str, object] | None,
    ) -> cloud_worker.ModelResult:
        assert (thinking, temperature) == expected[model]
        if model == "test/scenario":
            text = json.dumps(family)
        elif model == "test/inference":
            text = json.dumps({"criteria": [{"kind": "must", "text": criterion}]})
        else:
            assert schema is not None
            properties = cast(dict[str, dict[str, dict[str, object]]], schema["properties"])
            shown = judged_samples(messages)
            text = json.dumps(
                {
                    sample_id: dict.fromkeys(fields["properties"], positive in shown[sample_id])
                    for sample_id, fields in properties.items()
                }
            )
        return {"text": text, "error": None, "records": [{"role": role, "model": model}]}

    monkeypatch.setattr(cloud.LLMClient, "models", models)
    monkeypatch.setattr(cloud_worker, "call_model", call_model)

    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)

        def finish_workflow() -> None:
            job = services.sessions[session_id][0]["job"]
            asyncio.run(cloud_worker.run_phase.func(session_id, job["id"]))
            assert services.sessions[session_id][0]["job"] is None

        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        overrides = {
            "max_rounds": 1,
            "num_samples": 2,
            "coarse_support": 1,
            "fine_support": 1,
            "scenario_model": "test/scenario",
            "scenario_thinking": True,
            "scenario_temperature": 0.3,
            "inference_model": "test/inference",
            "inference_thinking": False,
            "inference_temperature": 0.2,
            "evaluation_model": "test/eval",
            "evaluation_thinking": True,
            "evaluation_temperature": 0.1,
        }
        assert client.put("/api/settings", json={"values": overrides}).is_success
        assert client.post(
            "/api/run",
            json={
                "prompt": "Manage candidate interviews",
                "decision_context": context,
            },
        ).is_success
        finish_workflow()

        drafted = client.get("/api/state").json()["run"]
        assert drafted["phase"] == "grading"
        assert drafted["decision_context"] == context
        samples = drafted["samples"]
        assert len(samples) == 2
        assert [sample["scenario"] for sample in samples] == [
            baseline,
            {**baseline, "action": negative},
        ]
        assert samples[0]["situation"] == samples[1]["situation"]
        assert [sample["decision"] for sample in samples] == [positive, negative]
        assert all(sample["situation"] and sample["ready"] for sample in samples)
        for sample in samples:
            verdict = sample["decision"] == positive
            rating = {"sample_id": sample["id"], "verdict": verdict, "hard": False}
            assert client.post("/api/grade", json=rating).is_success

        assert client.post("/api/submit").is_success
        finish_workflow()

        updated = client.get("/api/state").json()["run"]
        assert updated["mode"] == "decision"
        assert updated["phase"] == "converged"
        assert [sample["scenario"] for sample in updated["samples"]] == [
            sample["scenario"] for sample in samples
        ]
        assert {(sample["verdict"], sample["hard"]) for sample in updated["samples"]} == {
            (True, False),
            (False, False),
        }
        assert [c["text"] for c in updated["criteria"] if c["status"] == "active"] == [criterion]
        policy = client.get("/api/decision-policy")
        assert policy.is_success
        assert criterion in policy.text
        assert "maximum number of rounds" in policy.text
        exported = client.get("/api/export")
        assert exported.is_success
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            exported_run = json.loads(archive.read("run.json"))
            assert exported_run["decision_context"] == context
            exported_samples = exported_run["samples"]
            for sample in exported_samples:
                sample_file = f"samples/r{sample['round']:02d}-{sample['id']}.txt"
                assert archive.read(sample_file).decode("utf-8") == sample["text"]
                assert sample["scenario"]["action"] in sample["text"]
                assert "Montréal" in sample["text"]
        assert [sample["scenario"] for sample in exported_samples] == [
            sample["scenario"] for sample in samples
        ]
        saved_calls = services.sessions[session_id][0]["calls"]
        calls = [json.loads(line) for line in saved_calls.splitlines()]
        assert {call["model"] for call in calls} == set(expected)
        assert len({call["role"] for call in calls}) == len(expected)
        assert sum(call["role"] == "scenario" for call in calls) == 1


@pytest.mark.parametrize(
    ("result", "status_text"),
    [
        ("manual", "Manually completed."),
        ("converged", "Converged based on the submitted ratings."),
        ("max_rounds", "Stopped at the maximum number of rounds."),
    ],
)
def test_completed_policy_is_displayed_and_downloaded_as_utf8(
    services: hosted.FakeCloud, result: str, status_text: str
) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        assert client.post("/api/mode", json={"mode": "decision"}).is_success
        domain = "Manage calendar conflicts across Montréal and Berlin"
        assert client.post("/api/run", json={"prompt": domain}).is_success
        assert client.get("/api/decision-policy").status_code == 409
        assert client.post("/api/stop").is_success
        assert client.get("/api/decision-policy").status_code == 409

        saved, etag = services.sessions[session_id]
        record = deepcopy(saved)
        run = from_dict(record["run"])
        ask = "Ask before moving a résumé review when the candidate cannot be reached."
        avoid = "Cancel an existing interview solely because an optional meeting arrives."
        removed = "Move every interview to Friday."
        run.criteria = [
            Criterion(run.new_criterion_id(), "must", ask, 1),
            Criterion(run.new_criterion_id(), "must_not", avoid, 1),
            Criterion(run.new_criterion_id(), "must", removed, 1, status="removed"),
        ]
        run.phase = "grading" if result == "manual" else "converged"
        if result == "max_rounds":
            run.log("max_rounds")
        record["run"] = run.to_dict()
        asyncio.run(services.write(session_id, record, etag))
        if result == "manual":
            assert client.post("/api/end", json={"outcome": "converged"}).is_success

        preview = client.get("/api/decision-policy")
        assert preview.is_success
        assert preview.headers["content-type"] == "text/plain; charset=utf-8"
        assert preview.headers["cache-control"] == "private, no-store"
        assert "content-disposition" not in preview.headers
        assert f"Domain:\n{domain}" in preview.text
        assert f"Must:\n- {ask}" in preview.text
        assert f"Must not:\n- {avoid}" in preview.text
        assert f"Session status:\n{status_text}" in preview.text
        assert "separate authorization" in preview.text
        assert removed not in preview.text

        downloaded = client.get("/api/decision-policy", params={"download": "true"})
        assert downloaded.is_success
        assert downloaded.headers["content-disposition"] == (
            'attachment; filename="decision-policy.txt"'
        )
        assert downloaded.content.decode("utf-8") == preview.text

        exported = client.get("/api/export")
        assert exported.is_success
        assert exported.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            full_run = json.loads(archive.read("run.json"))
        assert full_run["mode"] == "decision"
        assert [criterion["text"] for criterion in full_run["criteria"]] == [ask, avoid, removed]
