"""Stores hosted sessions in private Vercel Blob with conditional updates."""

import logging
import os
import re
import time
from typing import Any
from uuid import uuid4

import httpx
from vercel.oidc import VercelOidcTokenError
from vercel.oidc.aio import get_vercel_oidc_token

_BLOB_API = "https://vercel.com/api/blob/"
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_STORE_ID = re.compile(r"[A-Za-z0-9]{1,63}")

# Blob paths carry a session identifier and should not appear in HTTP access logs.
logging.getLogger("httpx").setLevel(logging.WARNING)


class SessionStoreError(RuntimeError):
    """The session could not be loaded or saved."""


class SessionConflict(SessionStoreError):
    """A different invocation updated the session first."""


def _session_path(session_id: str) -> str:
    if not _SESSION_ID.fullmatch(session_id):
        raise ValueError("Invalid session ID")
    environment = os.environ.get("VERCEL_ENV", "development")
    if environment not in {"production", "preview", "development"}:
        raise SessionStoreError("Invalid Vercel environment")
    return f"evalfinity/{environment}/{session_id}.json"


async def _credentials() -> tuple[str, str]:
    store_id = os.environ.get("BLOB_STORE_ID", "").strip().removeprefix("store_")
    if not _STORE_ID.fullmatch(store_id):
        raise SessionStoreError("A private Vercel Blob store must be connected")

    token = os.environ.get("BLOB_READ_WRITE_TOKEN")
    if not token:
        try:
            token = await get_vercel_oidc_token()
        except VercelOidcTokenError:
            raise SessionStoreError("Vercel Blob credentials are unavailable") from None
    return store_id, token


async def _request(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    params: dict[str, str],
    state: dict[str, Any] | None = None,
) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            return await client.request(method, url, headers=headers, params=params, json=state)
    except httpx.RequestError:
        raise SessionStoreError("Unable to reach Vercel Blob") from None


async def read_session(session_id: str) -> tuple[dict[str, Any], str | None]:
    """Read the latest committed state and its ETag, or return an empty missing session."""
    pathname = _session_path(session_id)
    store_id, token = await _credentials()
    response = await _request(
        "GET",
        f"https://{store_id}.private.blob.vercel-storage.com/{pathname}",
        headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "identity"},
        params={"cache": "0"},
    )
    if response.status_code == 404:
        return {}, None
    if not response.is_success:
        raise SessionStoreError(f"Vercel Blob session read failed (HTTP {response.status_code})")
    try:
        state = response.json()
    except ValueError:
        raise SessionStoreError("Vercel Blob returned invalid session JSON") from None
    etag = response.headers.get("etag")
    if not isinstance(state, dict) or not etag or etag.startswith("W/"):
        raise SessionStoreError("Vercel Blob returned an invalid session or ETag")
    return state, etag


def _is_conflict(response: httpx.Response) -> bool:
    if response.status_code in (409, 412):
        return True
    if response.status_code != 400:
        return False
    try:
        error = response.json()["error"]
        return (
            error["code"] == "precondition_failed"
            or "already exists" in error.get("message", "").lower()
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


async def write_session(session_id: str, state: dict[str, Any], etag: str | None) -> None:
    """Create a session or replace it only if its stored ETag matches the one read."""
    pathname = _session_path(session_id)
    if etag is not None and etag.strip() in {"", "*"}:
        raise ValueError("Expected the ETag of the stored session")
    store_id, token = await _credentials()
    headers = {
        "Authorization": f"Bearer {token}",
        "x-vercel-blob-store-id": store_id,
        "x-vercel-blob-access": "private",
        "x-api-version": "13",
        "x-api-blob-request-id": f"{store_id}:{time.time_ns() // 1_000_000}:{uuid4().hex}",
        "x-api-blob-request-attempt": "1",
        "x-content-type": "application/json",
        "x-add-random-suffix": "0",
        "x-allow-overwrite": "0" if etag is None else "1",
    }
    if etag is not None:
        headers["x-if-match"] = etag
    response = await _request(
        "PUT", _BLOB_API, headers=headers, params={"pathname": pathname}, state=state
    )
    if _is_conflict(response):
        raise SessionConflict("The session changed before it could be saved")
    if not response.is_success:
        raise SessionStoreError(f"Vercel Blob session write failed (HTTP {response.status_code})")
