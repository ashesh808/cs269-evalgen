"""
Talks to OpenAI-compatible chat servers with thinking toggled and optional JSON-schema replies

Empty replies are retried as the llama.cpp servers return them at random
"""

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypedDict, cast

from openai import APIError, AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from evalfinity.config import GPT_62_SOL, LLMConfig
from evalfinity.gateway import GatewayCatalogError, GatewayModel, gateway_models

Message = dict[str, Any]
CallLogger = Callable[[dict[str, object]], None]

# An empty reply is retried this many times before the call fails
EMPTY_RETRIES = 3

# Model lists change rarely, so a listing is reused for this many seconds
CATALOG_TTL = 600.0


class CallHistory(Protocol):
    def clear(self) -> None: ...

    def read(self) -> str: ...

    def replace(self, text: str) -> None: ...


def style_body(style: str, thinking: bool, *, model: str = "") -> dict[str, object]:
    """
    The request fields that toggle thinking on one kind of server

    Args:
        style: llamacpp, openrouter, or openai for servers with no switch.
        thinking: Whether the model may reason before answering.
        model: The provider's model id when reasoning effort depends on the model.

    Returns:
        Extra body fields for the chat request.
    """
    if style == "llamacpp":
        return {"chat_template_kwargs": {"enable_thinking": thinking}}
    if style == "openrouter":
        # GPT-6.2 Sol requires at least low reasoning effort.
        minimum = "low" if model == GPT_62_SOL else "minimal"
        effort = {"enabled": True} if thinking else {"effort": minimum, "exclude": True}
        return {"reasoning": effort, "provider": {"sort": "throughput"}}
    return {}


class LLMError(RuntimeError):
    """The server failed, or kept returning empty replies"""


class _SamplingOptions(TypedDict, total=False):
    temperature: float


def _gateway_reasoning(
    model_id: str, model: GatewayModel | None, thinking: bool
) -> dict[str, str | bool] | None:
    minimum = "low" if model_id == GPT_62_SOL else "none"
    if model is None:
        return {"effort": "medium" if thinking else minimum}
    if not model["reasoning"]:
        return None

    efforts = model["reasoning_efforts"]
    # GLM's catalog describes enabled efforts, and the Gateway also accepts "none".
    if not thinking and ("none" in efforts or model_id == "zai/glm-5.3-flash"):
        return {"effort": "none"}
    if model["reasoning_toggle"] and (not efforts or not thinking):
        return {"enabled": thinking}
    if not efforts:
        return {"effort": "medium" if thinking else minimum}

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

    def replace(self, text: str) -> None:
        """Swap the whole log for saved text, as when a mode's session is restored."""
        if not text:
            self.clear()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text)


class LLMClient:
    """
    Chat client over the configured provider that caps requests in flight and logs every call
    """

    def __init__(self, config: LLMConfig, log: CallLogger | None = None) -> None:
        self.provider = config.provider
        self._client = AsyncOpenAI(
            base_url=config.provider.base_url,
            api_key=config.provider.api_key,
            timeout=config.timeout,
            max_retries=config.max_retries,
        )
        self._log = log
        self._limit: tuple[int, asyncio.Semaphore] | None = None
        self._catalog: tuple[float, list[dict[str, object]]] | None = None

    def _gate(self, concurrency: int) -> asyncio.Semaphore:
        """Rebuild the semaphore only when the concurrency setting changes."""
        if self._limit is None or self._limit[0] != concurrency:
            self._limit = (concurrency, asyncio.Semaphore(concurrency))
        return self._limit[1]

    async def models(self) -> list[dict[str, object]]:
        """
        Lists provider models for drafting and judging

        Returns:
            Rows of id and whether the model takes images, None when unknown. Gateway rows
            include a display name. Returns one error row when the catalog is unavailable.
        """
        if self.provider.style == "gateway":
            try:
                models = await gateway_models()
            except GatewayCatalogError as error:
                return [{"id": "", "image": None, "error": str(error)}]
            return [{"id": m["id"], "image": m["vision"], "name": m["name"]} for m in models]
        if self._catalog is not None and time.time() - self._catalog[0] < CATALOG_TTL:
            return self._catalog[1]
        try:
            page = await self._client.models.list()
        except APIError as error:
            return [{"id": "", "image": None, "error": str(error)}]
        rows: list[dict[str, object]] = []
        for item in page.data:
            extra = item.model_extra or {}
            modalities = (extra.get("architecture") or {}).get("input_modalities")
            image = None if modalities is None else "image" in modalities
            rows.append({"id": item.id, "image": image})
        rows.sort(key=lambda r: str(r["id"]))
        self._catalog = (time.time(), rows)
        return rows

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
            LLMError: The server failed, or every reply came back empty.
        """
        sampling: _SamplingOptions = {"temperature": temperature}
        if self.provider.style == "gateway":
            try:
                catalog = await gateway_models()
            except GatewayCatalogError:
                catalog = ()
            capabilities = next((entry for entry in catalog if entry["id"] == model), None)
            extra: dict[str, object] = {}
            reasoning = _gateway_reasoning(model, capabilities, thinking)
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
            extra = style_body(self.provider.style, thinking, model=model)
            if self.provider.style == "openrouter" and model == GPT_62_SOL:
                sampling = {}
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
