"""Tests recovery from incomplete model responses."""

import asyncio
from unittest.mock import AsyncMock, patch

from openai.types.chat import ChatCompletion

from evalloop.config import LLMConfig
from evalloop.llm import LLMClient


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
