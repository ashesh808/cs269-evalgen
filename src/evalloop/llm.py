"""
Talks to an OpenAI-compatible chat server with thinking toggled and optional JSON-schema replies

Empty replies are retried as the local and remote llama.cpp servers both return them at random
Every call is handed to a logger with images replaced by a placeholder, so the log stays small
"""

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypedDict, cast

from openai import APIError, AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from evalloop.config import LLMConfig
from evalloop.gateway import GatewayCatalogError, GatewayModel, gateway_models

Message = dict[str, Any]
CallLogger = Callable[[dict[str, object]], None]


class CallHistory(Protocol):
    def clear(self) -> None: ...

    def read(self) -> str: ...


# An empty reply is retried this many times before the call fails
EMPTY_RETRIES = 3


class LLMError(RuntimeError):
    """The server failed, or kept returning empty replies"""


class _SamplingOptions(TypedDict, total=False):
    temperature: float


def _gateway_reasoning(model: GatewayModel | None, thinking: bool) -> dict[str, str | bool] | None:
    if model is None:
        return {"effort": "medium" if thinking else "none"}
    if not model["reasoning"]:
        return None

    efforts = model["reasoning_efforts"]
    # GLM's catalog lists enabled efforts, while Gateway also accepts "none" to disable it.
    if not thinking and ("none" in efforts or model["id"] == "zai/glm-5.3-flash"):
        return {"effort": "none"}
    if model["reasoning_toggle"] and (not efforts or not thinking):
        return {"enabled": thinking}
    if not efforts:
        return {"effort": "medium" if thinking else "none"}

    preference = (
        ("medium", "low", "high", "minimal", "xhigh", "max")
        if thinking
        else ("minimal", "low", "medium", "high", "xhigh", "max")
    )
    return {"effort": next((level for level in preference if level in efforts), efforts[0])}


class Chat(Protocol):
    async def chat(
        self,
        messages: list[Message],
        *,
        role: str,
        model: str,
        thinking: bool,
        temperature: float,
        max_tokens: int,
        concurrency: int,
        schema: dict[str, object] | None = None,
    ) -> str: ...


def scrub(messages: list[Message]) -> list[Message]:
    """
    Replaces image parts with a placeholder so a logged request stays readable

    Args:
        messages: The chat messages as sent.

    Returns:
        A copy with every image part swapped for a text part.
    """
    clean = []
    for message in messages:
        content = message["content"]
        if isinstance(content, list):
            content = [
                {"type": "text", "text": "<image>"} if part.get("type") == "image_url" else part
                for part in content
            ]
        clean.append({**message, "content": content})
    return clean


class CallLog:
    """
    Appends every LLM call to a JSON-lines file that the export bundles
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def __call__(self, record: dict[str, object]) -> None:
        """Append one call record."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as handle:
            handle.write(json.dumps(record) + "\n")

    def clear(self) -> None:
        """Forget every call, for a fresh run."""
        self.path.unlink(missing_ok=True)

    def read(self) -> str:
        """The whole log as text, empty when no call was made."""
        return self.path.read_text() if self.path.exists() else ""


class LLMClient:
    """
    Chat client that caps requests in flight and logs every call
    """

    def __init__(self, config: LLMConfig, log: CallLogger | None = None) -> None:
        self._client = AsyncOpenAI(
            base_url=config.base_url,
            api_key=config.api_key,
            timeout=config.timeout,
            max_retries=config.max_retries,
        )
        self._provider = config.provider
        self._log = log
        self._limit: tuple[int, asyncio.Semaphore] | None = None

    def _gate(self, concurrency: int) -> asyncio.Semaphore:
        """Rebuild the semaphore only when the concurrency setting changes."""
        if self._limit is None or self._limit[0] != concurrency:
            self._limit = (concurrency, asyncio.Semaphore(concurrency))
        return self._limit[1]

    async def chat(
        self,
        messages: list[Message],
        *,
        role: str,
        model: str,
        thinking: bool,
        temperature: float,
        max_tokens: int,
        concurrency: int,
        schema: dict[str, object] | None = None,
    ) -> str:
        """
        Sends one chat request and returns the reply text

        Args:
            messages: The chat messages, system first when present.
            role: What the call is for, such as draft, propose or judge, for the log.
            model: The model id.
            thinking: Whether the model may reason before answering.
            temperature: The sampling temperature.
            max_tokens: Caps the reply length, reasoning included.
            concurrency: The most requests this client keeps in flight.
            schema: A JSON schema the reply must follow, when set.

        Returns:
            The reply content, never empty.

        Raises:
            LLMError: The server failed, or every attempt came back empty.
        """
        sampling: _SamplingOptions = {"temperature": temperature}
        if self._provider == "gateway":
            try:
                catalog = await gateway_models()
            except GatewayCatalogError:
                catalog = ()
            capabilities = next((entry for entry in catalog if entry["id"] == model), None)
            extra: dict[str, object] = {}
            reasoning = _gateway_reasoning(capabilities, thinking)
            if reasoning is not None:
                extra["reasoning"] = reasoning
            if capabilities:
                limit = capabilities["max_tokens"]
                if limit is not None:
                    max_tokens = min(max_tokens, limit)
                if not capabilities["temperature"]:
                    sampling = {}
            if (
                model.startswith(("openai/gpt-5", "openai/gpt-6"))
                and reasoning
                and reasoning.get("effort") != "none"
                and reasoning.get("enabled") is not False
            ):
                sampling = {}
        else:
            extra = {"chat_template_kwargs": {"enable_thinking": thinking}}
        if schema is not None:
            extra["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "reply", "strict": True, "schema": schema},
            }
        for attempt in range(1, EMPTY_RETRIES + 1):
            start = time.time()
            try:
                async with self._gate(concurrency):
                    start = time.time()
                    response = await self._client.chat.completions.create(
                        model=model,
                        messages=cast("list[ChatCompletionMessageParam]", messages),
                        max_tokens=max_tokens,
                        extra_body=extra,
                        **sampling,
                    )
            except APIError as error:
                self._record(role, model, messages, "", start, attempt, repr(error))
                raise LLMError(f"{role} call failed: {error}") from error
            content = response.choices[0].message.content if response.choices else None
            text = (content or "").strip()
            self._record(role, model, messages, text, start, attempt, None)
            if text:
                return text
        raise LLMError(f"{role} call returned an empty reply {EMPTY_RETRIES} times")

    def _record(
        self,
        role: str,
        model: str,
        messages: list[Message],
        reply: str,
        start: float,
        attempt: int,
        error: str | None,
    ) -> None:
        """Hand one finished call to the logger, if any."""
        if self._log is None:
            return
        self._log(
            {
                "time": start,
                "seconds": round(time.time() - start, 3),
                "role": role,
                "model": model,
                "attempt": attempt,
                "messages": scrub(messages),
                "reply": reply,
                "error": error,
            }
        )
