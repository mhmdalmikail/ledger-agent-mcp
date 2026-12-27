"""Claude adapter for the agent loop, using the Anthropic Messages API with tool use."""

import os

from .agent import ModelReply

DEFAULT_MODEL = "claude-sonnet-5-6"


def _block(block) -> dict:
    """A plain view of a block for the agent loop. What goes back to the API is the original block."""
    if block.type == "text":
        return {"type": "text", "text": block.text}
    if block.type == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    return block.model_dump(exclude_none=True)


class ClaudeModel:
    # Adaptive thinking counts toward max_tokens, so a small limit can end a reply before any text or tool
    # call. 16,000 is the documented starting point for agents and stays under the non-streaming cap.
    def __init__(self, model: str | None = None, max_tokens: int = 16_000, client=None):
        if client is None:
            import anthropic

            # Reads ANTHROPIC_API_KEY from the environment. The SDK retries 429/5xx itself.
            client = anthropic.AsyncAnthropic(max_retries=2)
        self.client = client
        self.model = model or os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL)
        self.max_tokens = max_tokens

    async def complete(self, system: str, messages: list[dict], tools: list[dict]) -> ModelReply:
        response = await self.client.messages.create(
            model=self.model, max_tokens=self.max_tokens, system=system, messages=messages, tools=tools,
        )
        return ModelReply(
            content=[_block(b) for b in response.content],
            stop_reason=response.stop_reason,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            raw=list(response.content),
        )
