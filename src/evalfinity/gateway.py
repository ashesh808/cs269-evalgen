"""Read the public AI Gateway catalog for Evalfinity's language models."""

import re
import time
from typing import TypedDict

import httpx

MODELS_URL = "https://ai-gateway.vercel.sh/v1/models"
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._+:-]*")
REASONING_EFFORT = re.compile(r"[a-z][a-z0-9_-]*")
CATALOG_TTL = 300
RETRY_AFTER = 30


class GatewayCatalogError(RuntimeError):
    """No AI Gateway catalog could be loaded."""


class GatewayModelSummary(TypedDict):
    id: str
    name: str
    vision: bool
    reasoning: bool
    temperature: bool


class GatewayModel(GatewayModelSummary):
    reasoning_efforts: tuple[str, ...]
    reasoning_toggle: bool
    max_tokens: int | None


_catalog: tuple[GatewayModel, ...] | None = None
_refresh_after = 0.0


def _strings(value: object) -> set[str]:
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return set()


def _parse_model(value: object) -> GatewayModel | None:
    if not isinstance(value, dict) or value.get("type") != "language":
        return None
    model_id = value.get("id")
    if not isinstance(model_id, str) or not MODEL_ID.fullmatch(model_id):
        return None

    tags = _strings(value.get("tags"))
    parameters = _strings(value.get("supported_parameters"))
    if "structured-output" not in tags and not parameters & {
        "response_format",
        "structured_outputs",
    }:
        return None

    modalities = value.get("modalities")
    inputs: set[str] = set()
    if isinstance(modalities, dict):
        inputs = _strings(modalities.get("input"))
        if "input" in modalities and "text" not in inputs:
            return None
        if "output" in modalities and "text" not in _strings(modalities["output"]):
            return None

    efforts: set[str] = set()
    reasoning_toggle = False
    options = value.get("reasoning_options")
    if isinstance(options, list):
        for option in options:
            if not isinstance(option, dict):
                continue
            if option.get("type") == "toggle":
                reasoning_toggle = True
            elif option.get("type") == "effort":
                efforts.update(
                    effort
                    for effort in _strings(option.get("values"))
                    if REASONING_EFFORT.fullmatch(effort)
                )

    raw_name = value.get("name")
    name = ""
    if isinstance(raw_name, str):
        name = "".join(char for char in raw_name if char.isprintable()).strip()
    temperature = value.get("temperature")
    max_tokens = value.get("max_tokens")
    return {
        "id": model_id,
        "name": name or model_id,
        "vision": "vision" in tags or "image" in inputs,
        "reasoning": "reasoning" in tags
        or "reasoning" in parameters
        or bool(efforts or reasoning_toggle),
        "temperature": temperature
        if isinstance(temperature, bool)
        else "temperature" in parameters,
        "reasoning_efforts": tuple(sorted(efforts)),
        "reasoning_toggle": reasoning_toggle,
        "max_tokens": max_tokens if type(max_tokens) is int and max_tokens > 0 else None,
    }


async def _fetch_catalog() -> tuple[GatewayModel, ...]:
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(MODELS_URL)
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise GatewayCatalogError("AI Gateway returned an invalid model catalog")

    models: dict[str, GatewayModel] = {}
    for item in data:
        model = _parse_model(item)
        if model is not None:
            models[model["id"]] = model
    if not models:
        raise GatewayCatalogError("AI Gateway returned an empty model catalog")
    return tuple(sorted(models.values(), key=lambda model: (model["name"].casefold(), model["id"])))


async def gateway_models() -> tuple[GatewayModel, ...]:
    """Return cached compatible models, retaining the last list if a refresh fails."""
    global _catalog, _refresh_after

    if time.monotonic() >= _refresh_after:
        try:
            _catalog = await _fetch_catalog()
        except (GatewayCatalogError, httpx.HTTPError, ValueError):
            _refresh_after = time.monotonic() + RETRY_AFTER
        else:
            _refresh_after = time.monotonic() + CATALOG_TTL

    if _catalog is None:
        raise GatewayCatalogError("The Vercel AI Gateway model catalog is unavailable")
    return _catalog
