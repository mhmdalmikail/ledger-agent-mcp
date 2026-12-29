from ledger_agent.evals.runner import markdown_report, summarize
from ledger_agent.evals.scoring import TaskResult
from ledger_agent.pricing import estimate_cost, format_cost


def test_estimate_uses_input_and_output_rates():
    # 10,000 input at $2/MTok + 1,000 output at $10/MTok = 0.02 + 0.01
    assert estimate_cost("claude-sonnet-5-6", 10_000, 1_000) == 0.03
    assert estimate_cost("claude-haiku-5-5", 1_000_000, 0) == 0.10


def test_unknown_model_gets_no_estimate():
    assert estimate_cost("some-future-model", 1_000, 1_000) is None
    assert format_cost(None) == "cost unknown"


def test_format_cost_keeps_small_amounts_readable():
    assert format_cost(0.00123) == "$0.0012"
    assert format_cost(1.234) == "$1.23"


def test_eval_report_includes_cost_for_known_models():
    results = [TaskResult("a", "pay", True, input_tokens=8_000, output_tokens=500),
               TaskResult("b", "pay", True, input_tokens=12_000, output_tokens=1_500)]
    summary = summarize(results, "claude-sonnet-5-6")
    assert summary["total_cost_usd"] == 0.06 and summary["avg_cost_usd"] == 0.03
    assert "$0.03 per task, $0.06 total" in markdown_report("claude-sonnet-5-6", summary, results)
    assert summarize(results, "reference")["total_cost_usd"] is None


def test_local_models_are_free():
    assert estimate_cost("ollama:qwen3:8b", 50_000, 5_000) == 0.0
    assert format_cost(0.0) == "free (local)"
