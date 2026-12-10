"""Tests Decision Loop model overrides and their shared defaults."""

from pathlib import Path

import pytest

from evalfinity.cloud_worker import cloud_model_settings
from evalfinity.config import DecisionRole, LoopSettings, coerce, describe, load_settings, resolve


def test_local_and_hosted_runs_share_the_default_model() -> None:
    config = Path(__file__).parents[1] / "config.toml"
    for settings in (LoopSettings(), load_settings(config).loop, cloud_model_settings().loop):
        assert settings.model == "openai/gpt-6.2-sol"
        for role in ("scenario", "inference", "evaluation"):
            assert settings.for_decision_role(role).model == settings.model


@pytest.mark.parametrize("role", ["scenario", "inference", "evaluation"])
def test_unset_role_inherits_shared_settings(role: DecisionRole) -> None:
    shared = LoopSettings(
        model="provider/shared", thinking=True, draft_temperature=0.7, judge_temperature=0.2
    )

    assert shared.for_decision_role(role) == shared


def test_each_role_applies_only_its_own_overrides() -> None:
    shared = LoopSettings(
        model="provider/shared",
        thinking=True,
        draft_temperature=0.9,
        judge_temperature=0.5,
        scenario_model="provider/scenarios",
        scenario_thinking=False,
        scenario_temperature=0,
        inference_model="provider/criteria",
        inference_thinking=True,
        inference_temperature=0.35,
        evaluation_model="provider/judge",
        evaluation_thinking=False,
        evaluation_temperature=0.1,
    )

    scenario = shared.for_decision_role("scenario")
    assert (scenario.model, scenario.thinking) == ("provider/scenarios", False)
    assert (scenario.draft_temperature, scenario.judge_temperature) == (0, 0.5)

    inference = shared.for_decision_role("inference")
    assert (inference.model, inference.thinking) == ("provider/criteria", True)
    assert (inference.draft_temperature, inference.judge_temperature) == (0.9, 0.35)

    evaluation = shared.for_decision_role("evaluation")
    assert (evaluation.model, evaluation.thinking) == ("provider/judge", False)
    assert (evaluation.draft_temperature, evaluation.judge_temperature) == (0.9, 0.1)
    assert (shared.model, shared.thinking) == ("provider/shared", True)


def test_role_setting_rows_describe_inherited_defaults_and_overrides() -> None:
    base = LoopSettings(inference_model="config/criteria")
    overrides = {
        "model": coerce("model", "provider/shared"),
        "thinking": coerce("thinking", "true"),
        "draft_temperature": coerce("draft_temperature", 0.8),
        "judge_temperature": coerce("judge_temperature", 0.1),
        "scenario_model": coerce("scenario_model", "  provider/scenario  "),
        "scenario_thinking": coerce("scenario_thinking", "false"),
        "scenario_temperature": coerce("scenario_temperature", "0"),
    }
    rows = {row["name"]: row for row in describe(base, overrides)}

    assert "decision_role" not in rows["model"]
    assert rows["scenario_model"]["decision_role"] == "scenario"
    assert rows["scenario_model"]["default"] == "provider/shared"
    assert rows["scenario_model"]["value"] == "provider/scenario"
    assert rows["scenario_thinking"]["type"] == "bool"
    assert rows["scenario_thinking"]["default"] is True
    assert rows["scenario_thinking"]["value"] is False
    assert rows["scenario_temperature"]["type"] == "float"
    assert rows["scenario_temperature"]["default"] == 0.8
    assert rows["scenario_temperature"]["value"] == 0.0
    assert rows["inference_model"]["default"] == "config/criteria"
    assert rows["evaluation_temperature"]["default"] == 0.1
    assert rows["evaluation_temperature"]["value"] is None
    assert resolve(base, overrides).for_decision_role("evaluation").model == "provider/shared"


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("scenario_model", " "),
        ("inference_thinking", "maybe"),
        ("evaluation_temperature", True),
        ("scenario_temperature", -0.1),
        ("inference_temperature", 2.1),
        ("evaluation_temperature", "nan"),
    ],
)
def test_invalid_role_settings_are_rejected(setting: str, value: object) -> None:
    with pytest.raises(ValueError, match=setting):
        coerce(setting, value)


def test_role_defaults_load_from_toml(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[Loop]\nmodel = "provider/shared"\nevaluation_model = "provider/judge"\n'
        "evaluation_thinking = true\nevaluation_temperature = 0.2\n",
        encoding="utf-8",
    )

    settings = load_settings(config).loop

    assert settings.for_decision_role("inference").model == "provider/shared"
    evaluation = settings.for_decision_role("evaluation")
    assert (evaluation.model, evaluation.thinking, evaluation.judge_temperature) == (
        "provider/judge",
        True,
        0.2,
    )
