"""
Loads config.toml into typed settings and defines the loop variables a run can override

The API key comes from the environment as API_KEY, never from the config file
Loop variables carry their own label, bounds and help so the settings popup is generated from them
"""

import dataclasses
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Value = str | int | float | bool


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = "https://clank.shitpost.work/v1"
    timeout: float = 300.0
    max_retries: int = 2
    api_key: str = "local"
    provider: Literal["llama.cpp", "gateway"] = "llama.cpp"


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8269


@dataclass(frozen=True)
class PathsConfig:
    run_file: str = "data/run.json"
    calls_file: str = "data/calls.jsonl"


def knob(
    default: Value,
    group: str,
    label: str,
    help: str,
    low: float | None = None,
    high: float | None = None,
    options: tuple[str, ...] = (),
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
    }
    return field(default=default, metadata=meta)


@dataclass(frozen=True)
class LoopSettings:
    model: str = knob("glm-5.3-flash", "Model", "Model", "Model id on the configured server.")
    thinking: bool = knob(False, "Model", "Thinking", "Lets the model reason before answering.")
    draft_temperature: float = knob(
        0.9, "Model", "Draft temperature", "Sampling temperature for drafts.", 0.0, 2.0
    )
    judge_temperature: float = knob(
        0.0, "Model", "Judge temperature", "Temperature for proposing and judging.", 0.0, 2.0
    )
    draft_max_tokens: int = knob(
        6000, "Model", "Draft max tokens", "Longest draft, reasoning included.", 256, 64000
    )
    concurrency: int = knob(
        1,
        "Model",
        "Concurrency",
        "Requests in flight; raise it for servers with parallel slots.",
        1,
        16,
    )
    output_format: str = knob(
        "svg",
        "Loop",
        "Output format",
        "What the drafter produces in new runs.",
        options=("svg", "text"),
    )
    num_samples: int = knob(8, "Loop", "Samples per round", "Drafts graded each round.", 2, 16)
    num_new_criteria: int = knob(
        3, "Loop", "New criteria per round", "Most criteria proposed each round.", 1, 10
    )
    min_rounds: int = knob(2, "Loop", "Min rounds", "Rounds before the loop may stop.", 1, 50)
    max_rounds: int = knob(12, "Loop", "Max rounds", "Rounds after which the loop stops.", 1, 100)
    judge_batching: str = knob(
        "sample",
        "Judge",
        "Batching",
        "One call per sample with every criterion, or one call per cell.",
        options=("sample", "cell"),
    )
    sample_view: str = knob(
        "image",
        "Judge",
        "SVG shown as",
        "What the proposer and judge see of an SVG sample.",
        options=("source", "image", "both"),
    )
    decay: float = knob(
        0.8, "Scoring", "Decay", "Weight kept per round of age; 1 never forgets.", 0.05, 1.0
    )
    accept_violation_weight: float = knob(
        2.0, "Scoring", "Accepted but violates", "Penalty when an accepted sample breaks c.", 0, 10
    )
    reject_follow_weight: float = knob(
        1.0, "Scoring", "Rejected but follows", "Penalty when a rejected sample follows c.", 0, 10
    )
    score_prior: float = knob(
        1.0, "Scoring", "Prior", "Pseudo-count pulling scores toward 0.5.", 0.01, 10
    )
    add_threshold: float = knob(
        0.6, "Scoring", "Add at", "A proposed criterion is added at this score or above.", 0, 1
    )
    remove_threshold: float = knob(
        0.5, "Scoring", "Remove below", "An active criterion is removed below this score.", 0, 1
    )
    stop_threshold: float = knob(
        0.8, "Scoring", "Stop above", "The loop stops once every criterion scores above it.", 0, 1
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
    spec = {f.name: f for f in dataclasses.fields(LoopSettings)}[name]
    kind = type(spec.default)
    meta = spec.metadata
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
    for spec in dataclasses.fields(LoopSettings):
        default = getattr(base, spec.name)
        rows.append(
            {
                "name": spec.name,
                "type": type(default).__name__,
                "default": default,
                "value": overrides.get(spec.name),
                **{key: spec.metadata[key] for key in ("group", "label", "help", "low", "high")},
                "options": list(spec.metadata["options"]),
            }
        )
    return rows


def load_settings(path: Path) -> Settings:
    """
    Reads a config.toml, falling back to defaults for any missing key

    Args:
        path: The config.toml to read.

    Returns:
        The parsed settings, with the API key taken from API_KEY.

    Raises:
        TypeError: The file holds a key the settings do not define.
        ValueError: A [Loop] value lies outside its bounds.
    """
    raw = tomllib.loads(path.read_text())
    loop = {name: coerce(name, value) for name, value in raw.get("Loop", {}).items()}
    return Settings(
        llm=LLMConfig(**raw.get("LLM", {}), api_key=os.environ.get("API_KEY", "local")),
        server=ServerConfig(**raw.get("Server", {})),
        paths=PathsConfig(**raw.get("Paths", {})),
        loop=resolve(LoopSettings(), loop),
    )
