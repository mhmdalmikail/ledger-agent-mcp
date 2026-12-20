"""A stand-in for Claude that replies from a script, so agent tests are free and deterministic."""

import itertools

from ledger_agent.agent import ModelReply

_ids = itertools.count(1)


def say(text: str) -> ModelReply:
    return ModelReply(content=[{"type": "text", "text": text}], stop_reason="end_turn",
                      input_tokens=100, output_tokens=20)


def use(name: str, **arguments) -> ModelReply:
    return ModelReply(content=[{"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": arguments}],
                      stop_reason="tool_use", input_tokens=100, output_tokens=20)


class ScriptedModel:
    def __init__(self, *replies: ModelReply):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []  # the messages the model was shown on each turn

    async def complete(self, system: str, messages: list[dict], tools: list[dict]) -> ModelReply:
        self.seen.append([dict(m) for m in messages])
        self.system, self.tools = system, tools
        return self.replies.pop(0) if self.replies else say("(script finished)")

    def last_tool_result(self) -> dict:
        return self.seen[-1][-1]["content"][-1]
