"""Checks the public Gateway catalog without sending model requests."""

import asyncio
from collections.abc import Callable
from typing import Never

import httpx
import pytest
from fastapi.testclient import TestClient

from evalloop import cloud, gateway

IMAGE_MODEL = {
    "id": "sample/with-vision",
    "name": "Visual model",
    "type": "language",
    "tags": ["structured-output", "reasoning"],
    "modalities": {"input": ["text", "image"], "output": ["text"]},
    "supported_parameters": ["temperature"],
    "reasoning_options": [
        {"type": "toggle"},
        {"type": "effort", "values": ["medium", "low", "^[invalid]", 5]},
    ],
    "max_tokens": 2048,
}
TEXT_MODEL = {
    "id": "sample/text",
    "name": "Plain model",
    "type": "language",
    "supported_parameters": ["response_format", "temperature"],
    "temperature": False,
}


@pytest.fixture
def mock_catalog(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    original_client = httpx.AsyncClient
    monkeypatch.setattr(gateway, "_catalog", None)
    monkeypatch.setattr(gateway, "_refresh_after", 0.0)

    def configure(handler: Callable[[httpx.Request], httpx.Response]) -> None:
        def create_client(*, timeout: float) -> httpx.AsyncClient:
            assert timeout == 5
            return original_client(timeout=timeout, transport=httpx.MockTransport(handler))

        monkeypatch.setattr(httpx, "AsyncClient", create_client)

    return configure


def test_catalog_filters_and_caches_compatible_models(mock_catalog: Callable[..., None]) -> None:
    requests = 0

    def catalog(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        assert request.method == "GET"
        assert str(request.url) == gateway.MODELS_URL
        assert "Authorization" not in request.headers
        return httpx.Response(
            200,
            json={
                "data": [
                    IMAGE_MODEL,
                    {**IMAGE_MODEL, "id": "sample/image-output", "type": "image"},
                    {**IMAGE_MODEL, "id": "sample/no-schema", "tags": ["vision"]},
                    {**IMAGE_MODEL, "id": "sample/no-text", "modalities": {"output": ["image"]}},
                    {**IMAGE_MODEL, "id": "bad id"},
                    TEXT_MODEL,
                    None,
                ]
            },
        )

    mock_catalog(catalog)
    result = asyncio.run(gateway.gateway_models())
    assert result == asyncio.run(gateway.gateway_models())
    assert requests == 1
    assert [model["id"] for model in result] == ["sample/text", "sample/with-vision"]
    text_model, vision_model = result
    assert not text_model["vision"] and not text_model["temperature"]
    assert vision_model["vision"] and vision_model["temperature"] and vision_model["reasoning"]
    assert vision_model["max_tokens"] == 2048
    assert vision_model["reasoning_toggle"] is True
    assert vision_model["reasoning_efforts"] == ("low", "medium")


def test_catalog_uses_last_success_when_refresh_fails(
    mock_catalog: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_catalog(lambda _: httpx.Response(200, json={"data": [TEXT_MODEL]}))
    result = asyncio.run(gateway.gateway_models())

    monkeypatch.setattr(gateway, "_refresh_after", 0.0)
    mock_catalog(lambda _: httpx.Response(503))
    assert asyncio.run(gateway.gateway_models()) == result


def test_hosted_catalog_is_public_and_does_not_read_the_session(
    mock_catalog: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unexpected_session_read(_: str) -> Never:
        raise AssertionError("The public catalog must not read session storage")

    monkeypatch.setattr(cloud, "read_session", unexpected_session_read)
    mock_catalog(lambda _: httpx.Response(200, json={"data": [IMAGE_MODEL]}))
    with TestClient(cloud.create_cloud_app(), base_url="https://eval.example") as client:
        client.cookies.set(cloud.COOKIE, "a" * 32)
        response = client.get("/api/models")

    assert response.is_success
    assert "Set-Cookie" not in response.headers
    assert response.json() == {
        "models": [
            {
                "id": "sample/with-vision",
                "name": "Visual model",
                "vision": True,
                "reasoning": True,
                "temperature": True,
            }
        ]
    }


def test_hosted_catalog_reports_unavailability(mock_catalog: Callable[..., None]) -> None:
    mock_catalog(lambda _: httpx.Response(200, json={"invalid": []}))
    with TestClient(cloud.create_cloud_app()) as client:
        response = client.get("/api/models")
    assert response.status_code == 503
