"""Tests provider request options and recovery from incomplete model responses."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from openai.types.chat import ChatCompletion

from evalloop.config import LLMConfig
from evalloop.llm import LLMClient, Message


def test_retries_completion_with_no_choices() -> None:
    client = LLMClient(LLMConfig())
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


@pytest.mark.parametrize(("thinking", "effort"), [(False, "none"), (True, "medium")])
def test_gateway_sends_reasoning_effort_with_images_and_schema(thinking: bool, effort: str) -> None:
    client = LLMClient(LLMConfig(base_url="https://ai-gateway.vercel.sh/v1", provider="gateway"))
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
            "model": "zai/glm-5.3-flash",
            "object": "chat.completion",
        }
    )
    create = AsyncMock(return_value=reply)
    with patch.object(client._client.chat.completions, "create", create):
        result = asyncio.run(
            client.chat(
                messages,
                role="judge",
                model="zai/glm-5.3-flash",
                thinking=thinking,
                temperature=0,
                max_tokens=32,
                concurrency=1,
                schema=schema,
            )
        )

    assert result == '{"accept":true}'
    create.assert_awaited_once_with(
        model="zai/glm-5.3-flash",
        messages=messages,
        temperature=0,
        max_tokens=32,
        extra_body={
            "reasoning": {"effort": effort},
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "reply", "strict": True, "schema": schema},
            },
        },
    )
