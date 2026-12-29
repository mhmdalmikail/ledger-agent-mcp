"""Published Claude API prices, used to estimate what an agent run costs.

USD per million tokens (input, output), base rates without caching or batch discounts. Checked on
2026-12-27 against https://platform.claude.com/docs/en/about-claude/pricing. Update this table when
prices change; unknown models get no estimate rather than a wrong one.
"""

PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),  # for prompts up to 100k tokens; this agent's are far smaller
}


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    if model.startswith("ollama:"):
        return 0.0  # runs on your own machine
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    return (input_tokens * prices[0] + output_tokens * prices[1]) / 1_000_000


def format_cost(usd: float | None) -> str:
    if usd is None:
        return "cost unknown"
    if usd == 0:
        return "free (local)"
    return f"${usd:.4f}" if usd < 0.01 else f"${usd:.2f}"
