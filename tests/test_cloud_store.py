"""Verifies the private, conditional Blob requests used by hosted sessions."""

import asyncio
import json
from collections.abc import Callable

import httpx
import pytest

from evalfinity import cloud_store


@pytest.fixture
def configure_blob(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    async_client = httpx.AsyncClient

    def configure(handler: Callable[[httpx.Request], httpx.Response]) -> None:
        monkeypatch.setenv("BLOB_STORE_ID", "store_durable123")
        monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
        monkeypatch.setenv("VERCEL_ENV", "preview")
        monkeypatch.delenv("VERCEL", raising=False)

        def client(**options: object) -> httpx.AsyncClient:
            assert options == {"timeout": 15}
            return async_client(timeout=15, transport=httpx.MockTransport(handler))

        monkeypatch.setattr(cloud_store.httpx, "AsyncClient", client)

    return configure


def test_read_session_uses_private_origin_and_preserves_etag(
    configure_blob: Callable[..., None],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "durable123.private.blob.vercel-storage.com"
        assert request.url.params == httpx.QueryParams({"cache": "0"})
        assert request.headers["Authorization"] == "Bearer test-token"
        assert request.headers["Accept-Encoding"] == "identity"
        if request.url.path.endswith("/missing.json"):
            return httpx.Response(404)
        assert request.url.path == "/evalfinity/preview/session_123.json"
        return httpx.Response(200, json={"run": None}, headers={"ETag": '"blob-1"'})

    configure_blob(handler)
    assert asyncio.run(cloud_store.read_session("session_123")) == ({"run": None}, '"blob-1"')
    assert asyncio.run(cloud_store.read_session("missing")) == ({}, None)


def test_write_session_uses_create_only_or_compare_and_swap(
    configure_blob: Callable[..., None],
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.host == "vercel.com"
        assert request.url.path == "/api/blob/"
        assert request.url.params["pathname"] == "evalfinity/preview/session_123.json"
        assert request.headers["x-vercel-blob-store-id"] == "durable123"
        assert request.headers["x-vercel-blob-access"] == "private"
        assert request.headers["Authorization"] == "Bearer test-token"
        assert request.headers["x-add-random-suffix"] == "0"
        assert json.loads(request.content) == {"run": None}
        requests.append(request)
        return httpx.Response(200, json={"etag": '"blob-2"'})

    configure_blob(handler)
    asyncio.run(cloud_store.write_session("session_123", {"run": None}, None))
    asyncio.run(cloud_store.write_session("session_123", {"run": None}, '"blob-1"'))
    create, update = [request.headers for request in requests]
    assert create["x-allow-overwrite"] == "0"
    assert "x-if-match" not in create
    assert update["x-allow-overwrite"] == "1"
    assert update["x-if-match"] == '"blob-1"'


@pytest.mark.parametrize(
    ("status", "body", "etag"),
    [
        (400, {"error": {"code": "bad_request", "message": "Blob already exists"}}, None),
        (412, {"error": {"code": "precondition_failed"}}, '"stale"'),
    ],
)
def test_write_session_detects_conflicts(
    configure_blob: Callable[..., None],
    status: int,
    body: dict,
    etag: str | None,
) -> None:
    configure_blob(lambda _: httpx.Response(status, json=body))
    with pytest.raises(cloud_store.SessionConflict):
        asyncio.run(cloud_store.write_session("session_123", {"run": None}, etag))


def test_hosted_requests_use_the_oidc_sdk(
    configure_blob: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer request-oidc"
        return httpx.Response(404)

    async def oidc_token() -> str:
        return "request-oidc"

    configure_blob(handler)
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN")
    monkeypatch.setattr(cloud_store, "get_vercel_oidc_token", oidc_token)
    assert asyncio.run(cloud_store.read_session("session_123")) == ({}, None)


def test_invalid_session_id_is_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid session ID"):
        asyncio.run(cloud_store.read_session("../someone-else"))


@pytest.mark.parametrize("headers", [{}, {"ETag": 'W/"compressed"'}])
def test_read_without_a_strong_etag_is_not_a_creatable_session(
    configure_blob: Callable[..., None],
    headers: dict[str, str],
) -> None:
    configure_blob(lambda _: httpx.Response(200, json={"run": None}, headers=headers))
    with pytest.raises(cloud_store.SessionStoreError, match="invalid session or ETag"):
        asyncio.run(cloud_store.read_session("session_123"))
