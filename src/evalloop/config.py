"""
Loads config.toml into typed settings and defines the loop variables a run can override

The provider's key is read from API_KEY in the environment, never from the file
Loop variables carry their own label, bounds and help so the settings popup is generated from them
"""

import dataclasses
import math
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Value = str | int | float | bool
DecisionRole = Literal["scenario", "inference", "evaluation"]


# The environment variable holding the provider's key
KEY_ENV = "API_KEY"
GPT_62_SOL = "openai/gpt-6.2-sol"


@dataclass(frozen=True)
class Provider:
    base_url: str = "https://openrouter.ai/api/v1"
    style: str = "openrouter"
    api_key: str = "local"


@dataclass(frozen=True)
class LLMConfig:
    timeout: float = 120.0
    max_retries: int = 2
    provider: Provider = field(default_factory=Provider)


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8269


@dataclass(frozen=True)
class PathsConfig:
    run_file: str = "data/run.json"
    calls_file: str = "data/calls.jsonl"


def knob(
    default: Value | None,
    group: str,
    label: str,
    help: str,
    low: float | None = None,
    high: float | None = None,
    options: tuple[str, ...] = (),
    *,
    decision_role: DecisionRole | None = None,
    fallback: str | None = None,
) -> Any:  # noqa: ANN401
    """
    Declares one loop variable with the metadata the settings popup renders

    Args:
        default: The value used when the run does not override it.
        group: The popup section it is listed under.
        label: The name shown next to the input.
        help: One sentence on what it changes.
        low: The smallest allowed number, for numeric variables.
        high: The largest allowed number, for numeric variables.
        options: The allowed values, for choice variables.
        decision_role: The Decision Loop stage using a role override.
        fallback: The shared setting to inherit when a role override is unset.

    Returns:
        A dataclass field carrying the metadata.
    """
    meta = {
        "group": group,
        "label": label,
        "help": help,
        "low": low,
        "high": high,
        "options": options,
        "decision_role": decision_role,
        "fallback": fallback,
    }
    return field(default=default, metadata=meta)


def role_knob(
    role: DecisionRole,
    fallback: Literal["model", "thinking", "draft_temperature", "judge_temperature"],
) -> Any:  # noqa: ANN401
    """Declare an optional role override with the same type and bounds as its shared setting."""
    group = {
        "scenario": "Scenario generation",
        "inference": "Criteria inference",
        "evaluation": "Criteria evaluation",
    }[role]
    if fallback == "model":
        return knob(
            None,
            group,
            "Model",
            "Leave blank to use the shared model.",
            decision_role=role,
            fallback=fallback,
        )
    if fallback == "thinking":
        return knob(
            None,
            group,
            "Thinking",
            "Uses the shared thinking setting by default.",
            decision_role=role,
            fallback=fallback,
        )
    return knob(
        None,
        group,
        "Temperature",
        "Leave blank to use the shared temperature.",
        0.0,
        2.0,
        decision_role=role,
        fallback=fallback,
    )


@dataclass(frozen=True)
class LoopSettings:
    model: str = knob(
        GPT_62_SOL,
        "Model",
        "Model",
        "Model id, as the provider lists it.",
    )
    thinking: bool = knob(False, "Model", "Thinking", "Lets the model reason before answering.")
    draft_temperature: float = knob(
        0.9, "Model", "Draft temperature", "Sampling temperature for drafts.", 0.0, 2.0
    )
    judge_temperature: float = knob(
        0.0, "Model", "Judge temperature", "Temperature for proposing and judging.", 0.0, 2.0
    )
    draft_max_tokens: int = knob(
        3000, "Model", "Draft max tokens", "Longest draft; a cut-off SVG fails.", 256, 64000
    )
    concurrency: int = knob(
        8,
        "Model",
        "Concurrency",
        "Requests in flight; raise it for servers with parallel slots.",
        1,
        16,
    )
    output_format: str = knob(
        "svg", "Loop", "Output format", "What the drafter produces.", options=("svg", "text")
    )
    num_samples: int = knob(8, "Loop", "Samples per round", "Drafts graded each round.", 2, 16)
    num_new_criteria: int = knob(
        3, "Loop", "New criteria per round", "Most criteria proposed each round.", 1, 10
    )
    coarse_window: int = knob(
        5,
        "Loop",
        "Coarse window",
        "Rounds a hard no, and any verdict at the coarse level, still counts.",
        0,
        50,
    )
    fine_window: int = knob(
        3, "Loop", "Fine window", "Rounds a soft no still counts as a nitpick.", 0, 50
    )
    yes_window: int = knob(
        0,
        "Loop",
        "Yes window",
        "Rounds a soft yes still counts at the fine level; standards rise, so it expires first.",
        0,
        50,
    )
    tolerance: float = knob(
        0.0,
        "Loop",
        "Tolerance",
        "Share of soft positives allowed to break a criterion; hard yeses and pins allow none.",
        0.0,
        0.5,
    )
    min_positives: int = knob(
        1, "Loop", "Min positives", "Positives in a level needed to add criteria to it.", 1, 50
    )
    coarse_support: int = knob(
        2, "Loop", "Coarse support", "Hard nos a new coarse criterion must explain.", 1, 16
    )
    fine_support: int = knob(
        2, "Loop", "Fine support", "Soft nos a new fine criterion must explain.", 1, 16
    )
    filter_extra: int = knob(
        4,
        "Loop",
        "Extra drafts",
        "Drafts beyond the round size, so ones breaking a criterion can be dropped unseen.",
        0,
        16,
    )
    probe: bool = knob(
        True,
        "Loop",
        "Probe",
        "Each round one draft skips one criterion, so a criterion you do not hold can be removed.",
    )
    stable_rounds: int = knob(
        2,
        "Loop",
        "Stable rounds r",
        "A level settles after this many rounds without a change; the run stops when both do.",
        1,
        20,
    )
    max_rounds: int = knob(12, "Loop", "Max rounds", "Rounds after which the loop stops.", 1, 100)
    judge_chunk: int = knob(
        8, "Judge", "Samples per call", "Samples judged together in one request.", 1, 16
    )
    sample_view: str = knob(
        "image",
        "Judge",
        "SVG shown as",
        "What the proposer and judge see of an SVG sample.",
        options=("source", "image", "both"),
    )
    scenario_model: str | None = role_knob("scenario", "model")
    scenario_thinking: bool | None = role_knob("scenario", "thinking")
    scenario_temperature: float | None = role_knob("scenario", "draft_temperature")
    inference_model: str | None = role_knob("inference", "model")
    inference_thinking: bool | None = role_knob("inference", "thinking")
    inference_temperature: float | None = role_knob("inference", "judge_temperature")
    evaluation_model: str | None = role_knob("evaluation", "model")
    evaluation_thinking: bool | None = role_knob("evaluation", "thinking")
    evaluation_temperature: float | None = role_knob("evaluation", "judge_temperature")

    def for_decision_role(self, role: DecisionRole) -> LoopSettings:
        """Apply this role's overrides while retaining the shared defaults."""
        model: str | None = getattr(self, f"{role}_model")
        thinking: bool | None = getattr(self, f"{role}_thinking")
        temperature: float | None = getattr(self, f"{role}_temperature")
        return dataclasses.replace(
            self,
            model=self.model if model is None else model,
            thinking=self.thinking if thinking is None else thinking,
            draft_temperature=(
                temperature
                if role == "scenario" and temperature is not None
                else self.draft_temperature
            ),
            judge_temperature=(
                temperature
                if role != "scenario" and temperature is not None
                else self.judge_temperature
            ),
        )


@dataclass(frozen=True)
class Settings:
    llm: LLMConfig
    server: ServerConfig
    paths: PathsConfig
    loop: LoopSettings


def coerce(name: str, value: object) -> Value:
    """
    Converts a user-supplied value to a loop variable's type and checks its bounds

    Args:
        name: The loop variable.
        value: The raw value, as JSON or a form would send it.

    Returns:
        The value in the variable's type.

    Raises:
        KeyError: No loop variable has that name.
        ValueError: The value has the wrong type or lies outside the bounds.
    """
    specs = {f.name: f for f in dataclasses.fields(LoopSettings)}
    spec = specs[name]
    meta = spec.metadata
    fallback = meta["fallback"]
    kind = type(specs[fallback].default if fallback is not None else spec.default)
    if kind is bool:
        if isinstance(value, bool):
            return value
        if str(value).lower() in ("true", "1", "on", "yes"):
            return True
        if str(value).lower() in ("false", "0", "off", "no"):
            return False
        raise ValueError(f"{name} must be true or false")
    if kind is str:
        text = str(value).strip()
        if meta["options"] and text not in meta["options"]:
            raise ValueError(f"{name} must be one of {', '.join(meta['options'])}")
        if not text:
            raise ValueError(f"{name} cannot be empty")
        return text
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    number = int(value) if kind is int else float(value)  # type: ignore[arg-type]
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    if kind is int and float(value) != number:  # type: ignore[arg-type]
        raise ValueError(f"{name} must be a whole number")
    if meta["low"] is not None and number < meta["low"]:
        raise ValueError(f"{name} must be at least {meta['low']}")
    if meta["high"] is not None and number > meta["high"]:
        raise ValueError(f"{name} must be at most {meta['high']}")
    return number


def resolve(base: LoopSettings, overrides: dict[str, Value]) -> LoopSettings:
    """
    Applies a run's overrides on top of the configured loop defaults

    Args:
        base: The defaults from config.toml.
        overrides: The variables the run has set, already coerced.

    Returns:
        The effective loop settings.
    """
    return dataclasses.replace(base, **overrides)


def describe(base: LoopSettings, overrides: dict[str, Value]) -> list[dict[str, object]]:
    """
    Lists every loop variable with its default, current override and metadata

    Args:
        base: The defaults from config.toml.
        overrides: The variables the run has set.

    Returns:
        One dict per variable, in declaration order.
    """
    rows = []
    effective = resolve(base, overrides)
    for spec in dataclasses.fields(LoopSettings):
        default = getattr(base, spec.name)
        fallback = spec.metadata["fallback"]
        if default is None and fallback is not None:
            default = getattr(effective, fallback)
        row = {
            "name": spec.name,
            "type": type(default).__name__,
            "default": default,
            "value": overrides.get(spec.name),
            **{key: spec.metadata[key] for key in ("group", "label", "help", "low", "high")},
            "options": list(spec.metadata["options"]),
        }
        if role := spec.metadata["decision_role"]:
            row["decision_role"] = role
        rows.append(row)
    return rows


def load_settings(path: Path) -> Settings:
    """
    Reads a config.toml, falling back to defaults for any missing key

    Args:
        path: The config.toml to read.

    Returns:
        The parsed settings, with the provider's key read from API_KEY.

    Raises:
        TypeError: The file holds a key the settings do not define.
        ValueError: A [Loop] value lies outside its bounds.
    """
    raw = tomllib.loads(path.read_text())
    loop = {name: coerce(name, value) for name, value in raw.get("Loop", {}).items()}
    provider = Provider(**raw.get("Provider", {}), api_key=os.environ.get(KEY_ENV, "local"))
    return Settings(
        llm=LLMConfig(**raw.get("LLM", {}), provider=provider),
        server=ServerConfig(**raw.get("Server", {})),
        paths=PathsConfig(**raw.get("Paths", {})),
        loop=resolve(LoopSettings(), loop),
    )
