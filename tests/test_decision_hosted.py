"""Exercise Decision Loop against the hosted browser-session and workflow adapters."""

import asyncio
import io
import json
import zipfile
from collections.abc import Callable
from copy import deepcopy
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from evalfinity import cloud, cloud_store, cloud_worker
from evalfinity.cloud_store import SessionConflict
from evalfinity.llm import Message
from evalfinity.state import Criterion, from_dict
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
            "/api/run", json={"prompt": "Draw a square"}, headers={"X-Evalfinity-Mode": "design"}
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


# ---------- Continuous batches and I'm done through the hosted workflow ----------

MODELS = {
    "test/scenario": (True, 0.3),
    "test/inference": (False, 0.2),
    "test/eval": (True, 0.1),
}
POSITIVE = "Ask the candidate before moving the interview."
NEGATIVE = "Move the interview to the earlier slot without asking."
CRITERION = "Ask the candidate before moving an interview to an unusually early local time."
# A starter the ratings contradict: the judge finds it in the agreed decision
GUESS = "Move an interview whenever the whole panel can attend."
CALENDAR = "Interview calendar"
CONTEXT = {
    "scope": "recurring",
    "sources": [
        {
            "name": CALENDAR,
            "fields": ["Candidate location", "Candidate local time", "Panel availability"],
        }
    ],
    "facts": [],
}
BASELINE = {
    "title": "Moving a candidate interview",
    "facts": [{"label": "Candidate location", "value": "Montréal", "source": CALENDAR}],
    "options": [
        {
            "label": "Original slot",
            "source": CALENDAR,
            "facts": [
                {"label": "Candidate local time", "value": "10:00 AM", "source": CALENDAR},
                {
                    "label": "Panel availability",
                    "value": "Two of three panelists",
                    "source": CALENDAR,
                },
            ],
        },
        {
            "label": "Earlier slot",
            "source": CALENDAR,
            "facts": [
                {"label": "Candidate local time", "value": "5:00 AM", "source": CALENDAR},
                {"label": "Panel availability", "value": "All three panelists", "source": CALENDAR},
            ],
        },
    ],
    "unknown": "Whether the candidate can attend before 8:00 AM.",
    "action": POSITIVE,
    "detail": "",
}
FAMILY = {
    "baseline": BASELINE,
    "variants": [{"target": "action", "index": 0, "field": 0, "value": NEGATIVE}],
}
SETTINGS = {
    "max_rounds": 1,
    "stable_rounds": 1,
    "num_samples": 2,
    "coarse_support": 1,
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
POLICY = (
    "DECISION POLICY\n\n"
    "Domain:\nInterview Scheduling\n\n"
    "Objective:\nReschedule candidate interviews according to the user's inferred decision "
    "preferences.\n\n"
    "DECISION CRITERIA\n\n"
    f"Must:\n- {CRITERION}\n\n"
    "Must not:\nNone inferred.\n\n"
    "Session status:\nCompleted — criteria inferred from human judgments.\n\n"
    "Scope:\nThese criteria express inferred user preferences within the explored decision "
    "domain. They do not independently authorize external actions.\n"
)


def install_models(services: hosted.FakeCloud, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Run the workflow and storage steps in-process with scripted models; returns the roles."""
    monkeypatch.setattr(cloud_store, "read_session", services.read)
    monkeypatch.setattr(cloud_store, "write_session", services.write)
    monkeypatch.setattr(cloud_worker, "read_phase", cloud_worker.read_phase.func)
    monkeypatch.setattr(cloud_worker, "publish_phase", cloud_worker.publish_phase.func)
    roles: list[str] = []

    async def models(_: cloud.LLMClient) -> list[dict[str, str]]:
        return [{"id": model, "name": model} for model in MODELS]

    async def call_model(
        messages: list[Message],
        role: str,
        model: str,
        thinking: bool,
        temperature: float,
        max_tokens: int,
        schema: dict[str, object] | None,
    ) -> cloud_worker.ModelResult:
        assert (thinking, temperature) == MODELS[model]
        roles.append(role)
        if role == "starter":
            assert model == "test/inference"
            text = json.dumps(
                {
                    "domain": "Interview Scheduling",
                    "objective": "Reschedule candidate interviews.",
                    "criteria": [{"kind": "must", "text": GUESS}],
                }
            )
        elif model == "test/scenario":
            text = json.dumps(FAMILY)
        elif model == "test/inference":
            text = json.dumps({"criteria": [{"kind": "must", "text": CRITERION}]})
        else:
            assert schema is not None
            properties = cast(dict[str, dict[str, dict[str, object]]], schema["properties"])
            shown = judged_samples(messages)
            # CRITERION holds for the asking decision; GUESS for the one that moves it
            text = json.dumps(
                {
                    sample_id: {
                        key: (POSITIVE in shown[sample_id]) == (key != "c1")
                        for key in fields["properties"]
                    }
                    for sample_id, fields in properties.items()
                }
            )
        return {"text": text, "error": None, "records": [{"role": role, "model": model}]}

    monkeypatch.setattr(cloud.LLMClient, "models", models)
    monkeypatch.setattr(cloud_worker, "call_model", call_model)
    return roles


def workflow_runner(services: hosted.FakeCloud, session_id: str) -> Callable[[], None]:
    def finish_workflow() -> None:
        job = services.sessions[session_id][0]["job"]
        asyncio.run(cloud_worker.run_phase.func(session_id, job["id"]))
        assert services.sessions[session_id][0]["job"] is None

    return finish_workflow


def start_decision_run(client: TestClient) -> None:
    assert client.post("/api/mode", json={"mode": "decision"}).is_success
    assert client.put("/api/settings", json={"values": SETTINGS}).is_success
    started = client.post(
        "/api/run", json={"prompt": "Manage candidate interviews", "decision_context": CONTEXT}
    )
    assert started.is_success


def grade(client: TestClient, sample: dict[str, Any]) -> dict[str, Any]:
    verdict = sample["decision"] == POSITIVE
    response = client.post("/api/grade", json={"sample_id": sample["id"], "verdict": verdict})
    assert response.is_success
    return response.json()


def test_hosted_batches_continue_and_done_infers_the_policy(
    services: hosted.FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    roles = install_models(services, monkeypatch)
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        finish_workflow = workflow_runner(services, session_id)
        start_decision_run(client)
        finish_workflow()

        drafted = client.get("/api/state").json()["run"]
        assert drafted["phase"] == "grading" and drafted["decision_context"] == CONTEXT
        assert drafted["domain"] == "Interview Scheduling"
        assert [(c["text"], c["source"]) for c in drafted["criteria"]] == [(GUESS, "starter")]
        samples = drafted["samples"]
        assert [sample["scenario"] for sample in samples] == [
            BASELINE,
            {**BASELINE, "action": NEGATIVE},
        ]

        # Rating the last card reserves the next batch; no criteria update and no round cap
        assert grade(client, samples[0])["run"]["phase"] == "grading"
        advanced = grade(client, samples[1])
        assert advanced["busy"] is True and advanced["run"]["round"] == 2
        assert advanced["run"]["phase"] == "drafting" and len(services.workflows) == 2
        finish_workflow()
        second = client.get("/api/state").json()["run"]
        assert second["phase"] == "grading" and second["round"] == 2
        assert second["criteria"] == drafted["criteria"]
        assert client.get("/api/decision-policy").status_code == 409

        # Only the disagreement of the current batch is rated before the person is done
        unrated = second["samples"][2]
        negative = second["samples"][3]
        assert grade(client, negative)["run"]["round"] == 2
        finishing = client.post("/api/end", json={"outcome": "converged", "note": ""})
        assert finishing.is_success and finishing.json()["run"]["phase"] == "finishing"
        late = client.post("/api/grade", json={"sample_id": unrated["id"], "verdict": True})
        assert late.status_code == 409
        finish_workflow()

        ended = client.get("/api/state").json()["run"]
        assert ended["phase"] == "ended" and ended["ending"]["rated"] == 3
        assert all(unrated["id"] not in column for column in ended["cells"].values())
        policy = client.get("/api/decision-policy")
        assert policy.is_success and policy.text == POLICY
        assert policy.headers["content-type"] == "text/plain; charset=utf-8"
        assert policy.headers["cache-control"] == "private, no-store"
        downloaded = client.get("/api/decision-policy", params={"download": "true"})
        assert downloaded.headers["content-disposition"] == (
            'attachment; filename="decision-policy.txt"'
        )
        assert downloaded.content.decode("utf-8") == POLICY
        with zipfile.ZipFile(io.BytesIO(client.get("/api/export").content)) as archive:
            assert archive.read("decision-policy.txt").decode("utf-8") == POLICY
            exported_run = json.loads(archive.read("run.json"))
        assert exported_run["decision_context"] == CONTEXT
        assert {c["text"]: c["status"] for c in exported_run["criteria"]} == {
            GUESS: "dropped",
            CRITERION: "active",
        }
        assert roles.count("starter") == 1 and roles.count("scenario") == 2
        assert roles.count("propose") == 1
        saved_calls = services.sessions[session_id][0]["calls"]
        calls = [json.loads(line) for line in saved_calls.splitlines()]
        assert {call["model"] for call in calls} == set(MODELS)


def test_hosted_done_cancels_the_automatic_next_batch_and_repeats_safely(
    services: hosted.FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_models(services, monkeypatch)
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = hosted.open_session(client)
        finish_workflow = workflow_runner(services, session_id)
        start_decision_run(client)
        finish_workflow()
        samples = client.get("/api/state").json()["run"]["samples"]
        grade(client, samples[0])
        grade(client, samples[1])
        drafting_job = services.sessions[session_id][0]["job"]
        drafting_workflow = services.workflows[drafting_job["workflow_id"]]

        body = {"outcome": "converged", "note": ""}
        assert client.post("/api/end", json=body).is_success
        assert drafting_workflow.state == "cancelled"
        finishing_job = services.sessions[session_id][0]["job"]
        assert finishing_job["phase"] == "finishing"
        workflows = len(services.workflows)
        again = client.post("/api/end", json=body)
        assert again.is_success and again.json()["run"]["phase"] == "finishing"
        assert services.sessions[session_id][0]["job"]["id"] == finishing_job["id"]
        assert len(services.workflows) == workflows
        assert client.post("/api/submit", json={"round": 1}).is_success

        # The superseded drafting workflow finds its job gone and writes nothing
        saved = deepcopy(services.sessions[session_id])
        asyncio.run(cloud_worker.run_phase.func(session_id, drafting_job["id"]))
        assert services.sessions[session_id] == saved

        finish_workflow()
        ended = client.get("/api/state").json()["run"]
        assert ended["phase"] == "ended" and ended["round"] == 2
        assert not [s for s in ended["samples"] if s["round"] == 2]
        assert client.get("/api/decision-policy").text == POLICY
        assert client.post("/api/end", json=body).is_success
        assert client.get("/api/decision-policy").text == POLICY
        assert len(services.workflows) == workflows


@pytest.mark.parametrize(("mode", "retry"), [("decision", True), ("design", None)])
def test_a_conflicting_end_is_retried_only_when_it_spent_no_model_calls(
    services: hosted.FakeCloud, monkeypatch: pytest.MonkeyPatch, mode: str, retry: bool | None
) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        hosted.open_session(client)
        assert client.post("/api/mode", json={"mode": mode}).is_success
        assert client.post("/api/run", json={"prompt": "Manage candidate interviews"}).is_success
        assert client.post("/api/stop").is_success
        conflicts = iter([True])

        async def write(session: str, record: dict[str, Any], etag: str | None) -> None:
            if next(conflicts, False):
                raise SessionConflict("A workflow checkpoint landed first")
            await services.write(session, record, etag)

        monkeypatch.setattr(cloud, "write_session", write)
        response = client.post("/api/end", json={"outcome": "converged", "note": ""})
        assert response.status_code == 409 and response.json().get("retry") is retry
        if retry:
            assert client.post("/api/end", json={"outcome": "converged"}).is_success


# ---------- Sessions saved before continuous batches ----------


def saved_decision_run(services: hosted.FakeCloud, client: TestClient, phase: str) -> str:
    """Store a Decision run an older version learned criteria for, with no starter set."""
    session_id = hosted.open_session(client)
    assert client.post("/api/mode", json={"mode": "decision"}).is_success
    domain = "Manage calendar conflicts across Montréal and Berlin"
    assert client.post("/api/run", json={"prompt": domain}).is_success
    services.record_draft(session_id)
    assert client.post("/api/grade", json={"sample_id": "s1", "verdict": True}).is_success
    assert client.post("/api/stop").is_success
    saved, etag = services.sessions[session_id]
    record = deepcopy(saved)
    run = from_dict(record["run"])
    run.samples = [s for s in run.samples if s.ready]
    run.criteria = [
        Criterion(run.new_criterion_id(), "must", "Ask before moving a résumé review.", 1),
        Criterion(run.new_criterion_id(), "must", "Move every interview to Friday.", 1, "removed"),
    ]
    run.events = [e for e in run.events if e["kind"] != "seeded"]
    run.phase = phase  # type: ignore[assignment]
    run.resume_phase = None
    if phase == "ended":
        run.ending = {"outcome": "converged", "note": "", "round": 1}
    record["run"] = run.to_dict()
    asyncio.run(services.write(session_id, record, etag))
    return session_id


def test_a_legacy_ended_run_shows_its_learned_policy(services: hosted.FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        saved_decision_run(services, client, "ended")
        policy = client.get("/api/decision-policy")
        assert policy.is_success
        assert policy.text.startswith(
            "DECISION POLICY\n\nDomain:\nManage calendar conflicts across Montréal and Berlin\n\n"
            "Objective:\nHandle this task according to the user's inferred decision preferences."
        )
        assert "Must:\n- Ask before moving a résumé review.\n" in policy.text
        assert "Friday" not in policy.text
        assert "Completed — criteria inferred from human judgments." in policy.text
        download = client.get("/api/decision-policy", params={"download": "true"})
        assert download.content.decode("utf-8") == policy.text
        with zipfile.ZipFile(io.BytesIO(client.get("/api/export").content)) as archive:
            assert archive.read("decision-policy.txt").decode("utf-8") == policy.text


def test_a_legacy_converged_run_continues_on_run_until_done(services: hosted.FakeCloud) -> None:
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = saved_decision_run(services, client, "converged")
        policy = client.get("/api/decision-policy")
        assert policy.is_success
        assert "Must:\n- Ask before moving a résumé review.\n" in policy.text
        assert "Session status:\nConverged — criteria inferred from human judgments." in (
            policy.text
        )
        download = client.get("/api/decision-policy", params={"download": "true"})
        assert download.content.decode("utf-8") == policy.text
        with zipfile.ZipFile(io.BytesIO(client.get("/api/export").content)) as archive:
            assert archive.read("decision-policy.txt").decode("utf-8") == policy.text

        prompt = "Manage calendar conflicts across Montréal and Berlin"
        resumed = client.post("/api/run", json={"prompt": prompt})
        assert resumed.is_success
        run = resumed.json()["run"]
        assert run["round"] == 2 and run["phase"] == "drafting"
        assert services.sessions[session_id][0]["job"]["phase"] == "drafting"
        assert client.get("/api/decision-policy").status_code == 409


def test_a_legacy_update_job_continues_with_the_next_batch(
    services: hosted.FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    roles = install_models(services, monkeypatch)
    with TestClient(cloud.create_cloud_app(), base_url=hosted.BASE_URL) as client:
        session_id = saved_decision_run(services, client, "updating")
        record, etag = services.sessions[session_id]
        record = deepcopy(record)
        record["run"]["decision_context"] = CONTEXT
        record["settings"] = {"num_samples": 2, "scenario_model": "test/scenario"}
        record["settings"] |= {"scenario_thinking": True, "scenario_temperature": 0.3}
        record["job"] = {"id": "old-update", "phase": "updating", "workflow_id": None}
        asyncio.run(services.write(session_id, record, etag))

        asyncio.run(cloud_worker.run_phase.func(session_id, "old-update"))

        run = client.get("/api/state").json()["run"]
        assert (run["phase"], run["round"], run["error"]) == ("grading", 2, None)
        assert roles == ["scenario"]
