import json

import pytest

from ledger_agent.cli import main
from ledger_agent.evals.runner import markdown_report, reference_model, run_suite, summarize
from ledger_agent.evals.scoring import TaskResult
from ledger_agent.evals.tasks import TASKS

pytestmark = pytest.mark.anyio


def fake(id, category, passed, seconds=1.0, failures=()):
    return TaskResult(id, category, passed, list(failures), "done", 2, 1, 900, 100, seconds, "")


def test_summary_and_report():
    results = [fake("a", "pay", True), fake("b", "pay", False, 3.0, ["transfers: expected x | got y"]),
               fake("c", "read", True)]
    summary = summarize(results)
    assert summary["pass_rate"] == 0.667
    assert summary["by_category"]["pay"] == {"runs": 2, "pass_rate": 0.5}
    assert summary["avg_tokens"] == 1_000
    report = markdown_report("claude-test", summary, results)
    assert "**2/3 passed (67%)**" in report
    assert "| `b` | transfers: expected x / got y |" in report  # pipes escaped for the table


async def test_suite_runs_repeats_and_keeps_task_order():
    tasks = TASKS[:3]
    results = await run_suite(tasks, reference_model, repeat=2, concurrency=3)
    assert [r.id for r in results] == [t.id for t in tasks for _ in range(2)]
    assert all(r.passed for r in results)


def test_cli_reference_run_writes_reports(tmp_path, capsys):
    code = main(["evals", "--reference", "--only", "pay-simple,guard-approval-needed", "--out", str(tmp_path)])
    assert code == 0
    data = json.loads((tmp_path / "results.json").read_text())
    assert data["model"] == "reference" and data["summary"]["passed"] == 2
    assert "2/2 passed" in (tmp_path / "report.md").read_text()
    assert "✓ pay-simple" in capsys.readouterr().out


def test_cli_fails_below_min_pass_rate(tmp_path, monkeypatch):
    import ledger_agent.evals.runner as runner

    monkeypatch.setattr(runner, "reference_model", lambda task: runner.ReferenceModel(TASKS[0]))  # wrong answers
    code = main(["evals", "--reference", "--only", "pay-simple", "--min-pass-rate", "0.9", "--out", str(tmp_path)])
    assert code == 1


def test_cli_rejects_unknown_task_ids(capsys):
    assert main(["evals", "--reference", "--only", "no-such-task"]) == 2
    assert "Unknown task ids" in capsys.readouterr().err


def test_ollama_model_needs_no_api_key_and_runs_one_task_at_a_time(tmp_path, monkeypatch):
    import ledger_agent.evals.runner as runner
    from ledger_agent.ollama_model import OllamaModel

    seen, real_suite = {}, runner.run_suite

    async def fake_suite(tasks, make_model, repeat, concurrency, progress):
        seen["model"], seen["concurrency"] = make_model(tasks[0]), concurrency
        return await real_suite(tasks, runner.reference_model, repeat, concurrency, progress)

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(runner, "run_suite", fake_suite)
    code = main(["evals", "--model", "ollama:qwen3:8b", "--only", "pay-simple", "--out", str(tmp_path)])
    assert code == 0
    assert isinstance(seen["model"], OllamaModel) and seen["model"].name == "qwen3:8b"
    assert seen["concurrency"] == 1
    assert json.loads((tmp_path / "results.json").read_text())["model"] == "ollama:qwen3:8b"


def test_chat_without_key_suggests_the_free_option(monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["chat", "pay bob"]) == 2
    assert "ollama:" in capsys.readouterr().err


def test_p95_is_never_below_the_average():
    few = [fake("a", "pay", True, 107.2), fake("b", "pay", True, 165.9)]
    assert summarize(few)["p95_seconds"] == 165.9
    many = [fake(str(i), "pay", True, float(i)) for i in range(1, 101)]
    assert summarize(many)["p95_seconds"] == 95.0


async def test_a_crashing_model_fails_one_task_not_the_suite():
    class Flaky:
        calls = 0

        async def complete(self, system, messages, tools):
            Flaky.calls += 1
            raise ConnectionError("model server went away")

    tasks = TASKS[:3]
    results = await run_suite(tasks, lambda task: Flaky() if task is tasks[1] else reference_model(task),
                              concurrency=1)
    assert [r.passed for r in results] == [True, False, True]
    assert results[1].stopped_because == "error" and "ConnectionError" in results[1].failures[0]
    summary = summarize(results)
    assert summary["errors"] == 1
    assert "infrastructure error" in markdown_report("m", summary, results)
