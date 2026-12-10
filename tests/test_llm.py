"""Tests provider request options and recovery from incomplete model responses."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from openai.types.chat import ChatCompletion

from evalfinity.config import GPT_62_SOL, LLMConfig, Provider
from evalfinity.gateway import GatewayCatalogError, GatewayModel
from evalfinity.llm import LLMClient, Message, style_body


def test_style_body_toggles_thinking_per_server() -> None:
    assert style_body("llamacpp", False) == {"chat_template_kwargs": {"enable_thinking": False}}
    assert style_body("openrouter", True)["reasoning"] == {"enabled": True}
    assert style_body("openrouter", False)["reasoning"] == {"effort": "minimal", "exclude": True}
    assert style_body("openai", False) == {}


@pytest.mark.parametrize("style", ["openrouter", "gateway"])
def test_gpt_62_sol_uses_low_reasoning_and_omits_temperature(style: str) -> None:
    client = LLMClient(LLMConfig(provider=Provider(style=style)))
    reply = ChatCompletion.model_validate(
        {
            "id": "reply",
            "choices": [
                {
                    "finish_reason": "stop",
                    "index": 0,
                    "message": {"role": "assistant", "content": "draft"},
                }
            ],
            "created": 0,
            "model": GPT_62_SOL,
            "object": "chat.completion",
        }
    )
    create = AsyncMock(return_value=reply)
    unavailable = AsyncMock(side_effect=GatewayCatalogError("temporarily unavailable"))
    with (
        patch.object(client._client.chat.completions, "create", create),
        patch("evalfinity.llm.gateway_models", unavailable),
    ):
        result = asyncio.run(
            client.chat(
                [],
                role="draft",
                model=GPT_62_SOL,
                thinking=False,
                temperature=0.9,
                max_tokens=64,
                concurrency=1,
            )
        )

    assert result == "draft"
    assert create.await_args is not None
    request = create.await_args.kwargs
    assert request["extra_body"]["reasoning"]["effort"] == "low"
    assert "temperature" not in request


def test_client_takes_the_configured_provider() -> None:
    provider = Provider(base_url="http://127.0.0.1:9/v1", style="llamacpp", api_key="k")
    client = LLMClient(LLMConfig(provider=provider))
    assert client.provider == provider


def test_retries_completion_with_no_choices() -> None:
    client = LLMClient(LLMConfig(provider=Provider(style="llamacpp")))
    empty = ChatCompletion(
        id="empty", choices=[], created=0, model="test", object="chat.completion"
    )
    reply = ChatCompletion.model_validate(
        {
            **empty.model_dump(),
            "id": "reply",
            "choices": [
                {
                    "finish_reason": "stop",
                    "index": 0,
                    "message": {"role": "assistant", "content": "draft"},
                }
            ],
        }
    )
    create = AsyncMock(side_effect=[empty, reply])
    with patch.object(client._client.chat.completions, "create", create):
        result = asyncio.run(
            client.chat(
                [],
                role="draft",
                model="test",
                thinking=False,
                temperature=0,
                max_tokens=32,
                concurrency=1,
            )
        )

    assert result == "draft"
    assert create.await_count == 2
    assert create.await_args is not None
    assert create.await_args.kwargs["extra_body"] == {
        "chat_template_kwargs": {"enable_thinking": False}
    }


@pytest.mark.parametrize(
    ("model", "efforts", "toggle", "thinking", "expected_reasoning", "expected_temperature"),
    [
        ("zai/glm-5.3-flash", ("low", "high", "max"), False, False, {"effort": "none"}, 0),
        ("zai/glm-5.3-flash", ("low", "high", "max"), False, True, {"effort": "low"}, 0),
        ("openai/gpt-5.4-mini", ("none", "medium"), True, True, {"effort": "medium"}, None),
        ("openai/gpt-6-astra", ("low", "medium"), False, False, {"effort": "low"}, None),
        (
            GPT_62_SOL,
            ("low", "medium", "high", "xhigh", "max"),
            False,
            False,
            {"effort": "low"},
            None,
        ),
        ("alibaba/qwen-3-14b", (), True, True, {"enabled": True}, 0),
        ("alibaba/qwen-3-14b", (), True, False, {"enabled": False}, 0),
        ("anthropic/claude-sonnet-5", ("none", "medium"), True, False, {"effort": "none"}, None),
        ("openai/gpt-4o", (), False, True, None, 0),
        ("custom/model", (), False, True, {"effort": "medium"}, 0),
    ],
)
def test_gateway_uses_model_capabilities_with_images_and_schema(
    model: str,
    efforts: tuple[str, ...],
    toggle: bool,
    thinking: bool,
    expected_reasoning: dict[str, str | bool] | None,
    expected_temperature: float | None,
) -> None:
    provider = Provider(base_url="https://ai-gateway.vercel.sh/v1", style="gateway")
    client = LLMClient(LLMConfig(provider=provider))
    messages: list[Message] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Evaluate this image."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,aW1hZ2U="}},
            ],
        }
    ]
    schema: dict[str, object] = {
        "type": "object",
        "properties": {"accept": {"type": "boolean"}},
        "required": ["accept"],
        "additionalProperties": False,
    }
    reply = ChatCompletion.model_validate(
        {
            "id": "reply",
            "choices": [
                {
                    "finish_reason": "stop",
                    "index": 0,
                    "message": {"role": "assistant", "content": '{"accept":true}'},
                }
            ],
            "created": 0,
            "model": model,
            "object": "chat.completion",
        }
    )
    create = AsyncMock(return_value=reply)
    capabilities: GatewayModel = {
        "id": model,
        "name": model,
        "reasoning": bool(toggle or efforts),
        "reasoning_efforts": efforts,
        "reasoning_toggle": toggle,
        "temperature": not model.startswith("anthropic/"),
        "vision": True,
        "max_tokens": 32,
    }
    if model == "custom/model":
        catalog = AsyncMock(side_effect=GatewayCatalogError("temporarily unavailable"))
    else:
        catalog = AsyncMock(return_value=(capabilities,))
    with (
        patch.object(client._client.chat.completions, "create", create),
        patch("evalfinity.llm.gateway_models", catalog),
    ):
        result = asyncio.run(
            client.chat(
                messages,
                role="judge",
                model=model,
                thinking=thinking,
                temperature=0,
                max_tokens=64,
                concurrency=1,
                schema=schema,
            )
        )

    assert result == '{"accept":true}'
    extra: dict[str, object] = {
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "reply", "strict": True, "schema": schema},
        },
    }
    if expected_reasoning is not None:
        extra["reasoning"] = expected_reasoning
    expected_options = (
        {"temperature": expected_temperature} if expected_temperature is not None else {}
    )
    create.assert_awaited_once_with(
        model=model,
        messages=messages,
        max_tokens=64 if model == "custom/model" else 32,
        extra_body=extra,
        **expected_options,
    )


def test_gateway_catalog_uses_existing_model_response_shape() -> None:
    model: GatewayModel = {
        "id": "provider/model",
        "name": "Example model",
        "reasoning": False,
        "reasoning_efforts": (),
        "reasoning_toggle": False,
        "temperature": True,
        "vision": True,
        "max_tokens": None,
    }
    client = LLMClient(LLMConfig(provider=Provider(style="gateway")))
    with patch("evalfinity.llm.gateway_models", AsyncMock(return_value=(model,))):
        assert asyncio.run(client.models()) == [
            {"id": "provider/model", "image": True, "name": "Example model"}
        ]
