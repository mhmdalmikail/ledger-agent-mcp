"""The Ollama adapter against a mocked /api/chat: request translation, reply parsing, and a full agent run."""

import json

import httpx
import pytest

from ledger_agent.agent import run_agent
from ledger_agent.ollama_model import OllamaModel, to_ollama_messages
from ledger_agent.testing.fake_ledger import FakeLedger

pytestmark = pytest.mark.anyio

ALICE = "11111111-1111-1111-1111-111111111111"


def mock_ollama(*replies, captured=None, status=200):
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(json.loads(request.content))
        if status != 200:
            return httpx.Response(status, json={"error": "model not found"})
        return httpx.Response(200, json=queue.pop(0))

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def reply(content="", tool_calls=None, done_reason="stop"):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"message": message, "done": True, "done_reason": done_reason, "prompt_eval_count": 900, "eval_count": 40}


def test_history_is_translated_to_ollama_messages():
    history = [
        {"role": "user", "content": "balance?"},
        {"role": "assistant", "content": [{"type": "text", "text": "Checking."},
                                          {"type": "tool_use", "id": "call_1", "name": "get_balance",
                                           "input": {"account_id": ALICE}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": '{"balance": "1.00"}',
                                      "is_error": False}]},
    ]
    assert to_ollama_messages("be careful", history) == [
        {"role": "system", "content": "be careful"},
        {"role": "user", "content": "balance?"},
        {"role": "assistant", "content": "Checking.",
         "tool_calls": [{"function": {"name": "get_balance", "arguments": {"account_id": ALICE}}}]},
        {"role": "tool", "content": '{"balance": "1.00"}', "tool_name": "get_balance"},
    ]


async def test_request_uses_function_tools_larger_context_and_no_streaming():
    captured = []
    model = OllamaModel("qwen3:8b", host="http://ollama", http=mock_ollama(reply("hi"), captured=captured))
    tools = [{"name": "get_balance", "description": "Balance", "input_schema": {"type": "object"}}]
    await model.complete("sys", [{"role": "user", "content": "hello"}], tools)
    sent = captured[0]
    assert sent["model"] == "qwen3:8b" and sent["stream"] is False
    assert sent["tools"] == [{"type": "function", "function": {"name": "get_balance", "description": "Balance",
                                                              "parameters": {"type": "object"}}}]
    assert sent["options"]["num_ctx"] == 8192
    assert model.model == "ollama:qwen3:8b"


async def test_tool_calls_are_parsed_including_string_arguments():
    calls = [{"function": {"name": "get_balance", "arguments": {"account_id": "a"}}},
             {"function": {"name": "list_transactions", "arguments": '{"account_id": "b", "limit": 3}'}}]
    model = OllamaModel("m", http=mock_ollama(reply("<think>plan</think>", tool_calls=calls)))
    r = await model.complete("s", [{"role": "user", "content": "x"}], [])
    assert r.stop_reason == "tool_use"
    assert [b["type"] for b in r.content] == ["tool_use", "tool_use"]  # thinking text stripped
    assert r.content[1]["input"] == {"account_id": "b", "limit": 3}
    assert r.content[0]["id"] != r.content[1]["id"]
    assert (r.input_tokens, r.output_tokens) == (900, 40)


async def test_length_cutoff_is_reported():
    model = OllamaModel("m", http=mock_ollama(reply("partial", done_reason="length")))
    assert (await model.complete("s", [{"role": "user", "content": "x"}], [])).stop_reason == "max_tokens"


async def test_missing_model_gives_a_clear_fix():
    model = OllamaModel("tiny", http=mock_ollama(status=404))
    with pytest.raises(RuntimeError, match="ollama pull tiny"):
        await model.complete("s", [{"role": "user", "content": "x"}], [])


async def test_full_agent_run_through_mcp(mcp_client_for):
    ledger = FakeLedger()
    ledger.add_account(ALICE, "alice", balance_cents=4_200)
    model = OllamaModel("m", http=mock_ollama(
        reply(tool_calls=[{"function": {"name": "get_balance", "arguments": {"account_id": ALICE}}}]),
        reply("You have 42.00 USD."),
    ))
    async with mcp_client_for(ledger) as client:
        result = await run_agent("What's my balance?", client, model)
    assert result.succeeded and result.final_text == "You have 42.00 USD."
    assert result.tool_calls[0].name == "get_balance" and not result.tool_calls[0].is_error


def test_local_ollama_ignores_system_proxies():
    assert OllamaModel("m").http._trust_env is False
    assert OllamaModel("m", host="http://gpu-box.internal:11434").http._trust_env is True
