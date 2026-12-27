"""The Claude adapter against a mocked Messages API: checks the request we send and how replies are parsed."""

import json

import anthropic
import httpx2
import pytest

from ledger_agent.claude_model import ClaudeModel

pytestmark = pytest.mark.anyio

REPLY = {
    "id": "msg_01", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6",
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig-abc123"},
        {"type": "text", "text": "Let me check."},
        {"type": "tool_use", "id": "toolu_01", "name": "get_balance", "input": {"account_id": "abc"}},
    ],
    "stop_reason": "tool_use", "stop_sequence": None,
    "usage": {"input_tokens": 512, "output_tokens": 48},
}


@pytest.fixture
def captured():
    return []


@pytest.fixture
def model(captured):
    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(json.loads(request.content))
        return httpx2.Response(200, json=REPLY)

    client = anthropic.AsyncAnthropic(
        api_key="test-key", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), max_retries=0,
    )
    return ClaudeModel(model="claude-sonnet-5-6", client=client)


async def test_request_carries_system_prompt_tools_and_history(model, captured):
    tools = [{"name": "get_balance", "description": "Balance", "input_schema": {"type": "object"}}]
    await model.complete("be careful", [{"role": "user", "content": "balance?"}], tools)
    sent = captured[0]
    assert sent["model"] == "claude-sonnet-5-6"
    assert sent["system"] == "be careful"
    assert sent["tools"] == tools
    assert sent["messages"] == [{"role": "user", "content": "balance?"}]


async def test_reply_is_parsed_into_plain_blocks_and_usage(model):
    reply = await model.complete("s", [{"role": "user", "content": "hi"}], [])
    assert reply.stop_reason == "tool_use"
    assert reply.content == [
        {"type": "thinking", "thinking": "", "signature": "sig-abc123"},
        {"type": "text", "text": "Let me check."},
        {"type": "tool_use", "id": "toolu_01", "name": "get_balance", "input": {"account_id": "abc"}},
    ]
    assert (reply.input_tokens, reply.output_tokens) == (512, 48)


def test_model_can_be_chosen_by_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    assert ClaudeModel(client=object()).model == "claude-haiku-5-5"


async def test_thinking_blocks_are_sent_back_unchanged(model, captured):
    """Sonnet 5.6 signs its thinking blocks; a tool-use loop must return them exactly as received."""
    history = [{"role": "user", "content": "balance?"}]
    reply = await model.complete("s", history, [])
    history += [{"role": "assistant", "content": reply.raw},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_01", "content": "{}"}]}]
    await model.complete("s", history, [])
    resent = captured[1]["messages"][1]["content"]
    assert resent[0] == {"type": "thinking", "thinking": "", "signature": "sig-abc123"}
    assert resent[2] == REPLY["content"][2]


async def test_default_token_limit_leaves_room_for_thinking(model, captured):
    await model.complete("s", [{"role": "user", "content": "hi"}], [])
    assert captured[0]["max_tokens"] == 16_000
    assert "temperature" not in captured[0] and "top_p" not in captured[0]
