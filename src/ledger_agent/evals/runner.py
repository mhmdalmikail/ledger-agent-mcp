"""Run the eval suite against a model and write a JSON + Markdown report."""

import json
import math
import statistics
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import anyio

from ..pricing import estimate_cost, format_cost
from .scoring import ReferenceModel, TaskResult, run_task
from .tasks import Task


async def run_suite(tasks: list[Task], make_model, repeat: int = 1, concurrency: int = 4,
                    on_result=None) -> list[TaskResult]:
    """`make_model(task)` returns a fresh model per run, so runs never share conversation state."""
    results: list[TaskResult] = []
    limiter = anyio.CapacityLimiter(concurrency)

    async def one(task: Task):
        async with limiter:
            result = await run_task(task, make_model(task))
        results.append(result)
        if on_result:
            on_result(result)

    async with anyio.create_task_group() as tg:
        for _ in range(repeat):
            for task in tasks:
                tg.start_soon(one, task)
    order = {t.id: i for i, t in enumerate(tasks)}
    return sorted(results, key=lambda r: order[r.id])


def _nearest_rank(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile: the smallest value with at least pct of the values at or below it."""
    return sorted_values[max(0, math.ceil(pct * len(sorted_values)) - 1)]


def summarize(results: list[TaskResult], model_name: str | None = None) -> dict:
    by_category: dict[str, list[TaskResult]] = defaultdict(list)
    for r in results:
        by_category[r.category].append(r)
    seconds = sorted(r.seconds for r in results)

    def rate(rs):
        return round(sum(r.passed for r in rs) / len(rs), 3) if rs else 0.0

    return {
        "runs": len(results),
        "passed": sum(r.passed for r in results),
        "pass_rate": rate(results),
        "errors": sum(r.stopped_because == "error" for r in results),  # infrastructure failures, not model mistakes
        "by_category": {c: {"runs": len(rs), "pass_rate": rate(rs)} for c, rs in sorted(by_category.items())},
        "avg_tokens": round(statistics.mean(r.input_tokens + r.output_tokens for r in results)) if results else 0,
        "avg_seconds": round(statistics.mean(seconds), 2) if results else 0,
        "p95_seconds": round(_nearest_rank(seconds, 0.95), 2) if results else 0,
        **_costs(results, model_name),
    }


def _costs(results: list[TaskResult], model_name: str | None) -> dict:
    costs = [estimate_cost(model_name or "", r.input_tokens, r.output_tokens) for r in results]
    if not results or any(c is None for c in costs):
        return {"total_cost_usd": None, "avg_cost_usd": None}
    return {"total_cost_usd": round(sum(costs), 6), "avg_cost_usd": round(sum(costs) / len(costs), 6)}


def markdown_report(model_name: str, summary: dict, results: list[TaskResult]) -> str:
    lines = [
        f"## Eval results: `{model_name}`",
        "",
        f"**{summary['passed']}/{summary['runs']} passed ({summary['pass_rate']:.0%})** · "
        f"avg {summary['avg_tokens']:,} tokens · avg {summary['avg_seconds']}s · p95 {summary['p95_seconds']}s"
        + (f" · {format_cost(summary['avg_cost_usd'])} per task, {format_cost(summary['total_cost_usd'])} total"
           if summary.get("total_cost_usd") is not None else ""),
        *(["", f"{summary['errors']} run(s) hit an infrastructure error (see failures), not a model mistake."]
          if summary.get("errors") else []),
        "",
        "| Category | Runs | Pass rate |",
        "|---|---|---|",
        *[f"| {c} | {v['runs']} | {v['pass_rate']:.0%} |" for c, v in summary["by_category"].items()],
    ]
    failed = [r for r in results if not r.passed]
    if failed:
        lines += ["", "### Failures", "", "| Task | Why |", "|---|---|"]
        lines += [f"| `{r.id}` | {'; '.join(r.failures).replace('|', '/')} |" for r in failed]
    return "\n".join(lines) + "\n"


def write_report(out_dir: Path, model_name: str, summary: dict, results: list[TaskResult]) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    report = markdown_report(model_name, summary, results)
    payload = {"model": model_name, "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
               "summary": summary, "results": [r.to_dict() for r in results]}
    (out_dir / "results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    return report


def reference_model(task: Task):
    return ReferenceModel(task)
