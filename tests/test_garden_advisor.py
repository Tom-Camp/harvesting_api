"""Run the real pydantic-ai Anthropic model with only the SDK's network call stubbed.

Other tests mock get_latin_name and get_plant_tips outright, so nothing else exercises how
pydantic-ai builds the Anthropic request. That is where an incompatible anthropic SDK release
fails (anthropic 2.x: TypeError: 'typing.Union' object is not callable), before any request.
"""

from typing import Any
from unittest.mock import AsyncMock, patch

from anthropic.types.beta import BetaMessage, BetaToolUseBlock, BetaUsage

from app.ai import garden_advisor


def _tool_reply(tool_input: dict[str, Any]) -> BetaMessage:
    # pydantic-ai returns structured output through its "final_result" output tool.
    return BetaMessage(
        id="msg_test",
        type="message",
        role="assistant",
        model="claude-haiku-4-5",
        content=[BetaToolUseBlock(type="tool_use", id="toolu_test", name="final_result", input=tool_input)],
        stop_reason="tool_use",
        stop_sequence=None,
        usage=BetaUsage(input_tokens=10, output_tokens=10),
    )


def _patch_create(reply: BetaMessage) -> Any:
    return patch.object(
        garden_advisor.model.client.beta.messages, "create", new=AsyncMock(return_value=reply)
    )


async def test_get_latin_name_through_anthropic_model():
    with _patch_create(_tool_reply({"latin_name": "Solanum lycopersicum"})) as create:
        latin_name = await garden_advisor.get_latin_name(plant_type="vegetable", species="tomato")

    assert latin_name == "Solanum lycopersicum"
    create.assert_awaited_once()


async def test_get_plant_tips_through_anthropic_model():
    reply = _tool_reply(
        {"care": "Water weekly", "summary": "Easy to grow", "latin_name": "Ocimum basilicum"}
    )
    with _patch_create(reply) as create:
        tips = await garden_advisor.get_plant_tips(plant_type="herb", species="basil", location="Leeds")

    assert tips.care == "Water weekly"
    assert tips.latin_name == "Ocimum basilicum"
    create.assert_awaited_once()
