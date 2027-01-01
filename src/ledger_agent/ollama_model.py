"""Ollama adapter: run the agent on a free, local open model instead of Claude.

The agent loop speaks Anthropic-style messages (content blocks, tool_use, tool_result). This adapter
translates them to Ollama's /api/chat format and back, so the same loop, tools, guardrails and evals
work unchanged. Use a model that supports tool calling (tagged "tools" in the Ollama library).
"""

import itertools
import json
import os
import re

import httpx

from .agent import ModelReply

PREFIX = "ollama:"
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def is_ollama(model: str | None) -> bool:
    return bool(model) and model.startswith(PREFIX)


def to_ollama_messages(system: str, messages: list[dict]) -> list[dict]:
    out = [{"role": "system", "content": system}]
    names: dict[str, str] = {}  # tool_use id -> tool name, for the matching tool results
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue
        if m["role"] == "assistant":
            calls = []
            for b in content:
                if b["type"] == "tool_use":
                    names[b["id"]] = b["name"]
                    calls.append({"function": {"name": b["name"], "arguments": b["input"]}})
            text = "".join(b.get("text", "") for b in content if b["type"] == "text")
            msg = {"role": "assistant", "content": text}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        else:
            for b in content:
                if b["type"] == "tool_result":
                    out.append({"role": "tool", "content": b["content"], "tool_name": names.get(b["tool_use_id"], "")})
                elif b["type"] == "text":
                    out.append({"role": "user", "content": b["text"]})
    return out


def to_ollama_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}} for t in tools]


class OllamaModel:
    def __init__(self, model: str, host: str | None = None, http: httpx.AsyncClient | None = None,
                 context_tokens: int = 8192):
        self.model = model if is_ollama(model) else PREFIX + model  # shown in reports; "free" in pricing
        self.name = self.model[len(PREFIX):]
        self.host = (host or os.environ.get("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        # Local models are slow on a laptop; one tool-calling turn can take a while. A system proxy
        # (which Python reads from Windows settings) must not intercept requests to this machine.
        local = httpx.URL(self.host).host in ("localhost", "127.0.0.1", "::1")
        read_timeout = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "900"))  # a laptop CPU can take minutes per reply
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(read_timeout, connect=5.0), trust_env=not local)
        self.context_tokens = context_tokens  # the system prompt + tool schemas outgrow Ollama's small default
        self._ids = itertools.count(1)

    async def complete(self, system: str, messages: list[dict], tools: list[dict]) -> ModelReply:
        try:
            resp = await self.http.post(f"{self.host}/api/chat", json={
                "model": self.name, "stream": False,
                "messages": to_ollama_messages(system, messages), "tools": to_ollama_tools(tools),
                "options": {"num_ctx": self.context_tokens},
            })
        except httpx.ConnectError as exc:
            raise RuntimeError(f"Can't reach Ollama at {self.host}. Is it running? (ollama serve)") from exc
        if resp.status_code == 404:
            raise RuntimeError(f"Ollama doesn't have model '{self.name}'. Run: ollama pull {self.name}")
        resp.raise_for_status()
        data = resp.json()
        message = data.get("message", {})

        content = []
        text = _THINK.sub("", message.get("content") or "").strip()
        if text:
            content.append({"type": "text", "text": text})
        for call in message.get("tool_calls") or []:
            fn = call.get("function", {})
            args = fn.get("arguments") or {}
            if isinstance(args, str):  # some models return arguments as a JSON string
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            content.append({"type": "tool_use", "id": f"call_{next(self._ids)}", "name": fn.get("name", ""),
                            "input": args})

        has_calls = any(b["type"] == "tool_use" for b in content)
        stop = "tool_use" if has_calls else ("max_tokens" if data.get("done_reason") == "length" else "end_turn")
        return ModelReply(content=content, stop_reason=stop,
                          input_tokens=data.get("prompt_eval_count", 0), output_tokens=data.get("eval_count", 0))
