"""
Calls the live server once for a draft and once for a judge verdict
"""

import asyncio
import os
from pathlib import Path

import pytest
from dotenv import load_dotenv

from evalfinity.config import load_settings
from evalfinity.llm import LLMClient
from evalfinity.state import Criterion, Sample
from evalfinity.steps import draft, judge

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.slow
def test_draft_then_judge_an_svg() -> None:
    load_dotenv(ROOT / ".env")
    if not os.environ.get("API_KEY"):
        pytest.skip("API_KEY is not set")
    settings = load_settings(ROOT / "config.toml")
    client = LLMClient(settings.llm)
    loop = settings.loop
    prompt = "A flat red circle icon on a white background"

    async def scenario() -> None:
        text = await draft(client, prompt, [], loop)
        assert text.startswith("<svg")
        sample = Sample(id="s1", round=1, text=text)
        criteria = [Criterion("c1", "must_not", "any lettering or text", 1)]
        cells = await judge(client, prompt, [sample], criteria, loop, "svg")
        assert isinstance(cells["c1"]["s1"], bool)

    asyncio.run(scenario())
