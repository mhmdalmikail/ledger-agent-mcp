"""Command line entry point.

    ledger-agent-mcp                  run the MCP server over stdio (what MCP clients launch)
    ledger-agent-mcp chat "TASK"      let Claude do TASK through the server (needs ANTHROPIC_API_KEY)
    ledger-agent-mcp evals            score an agent on the eval suite (--reference needs no API key)
    ledger-agent-mcp approvals        list transfers waiting for a human decision
    ledger-agent-mcp approve ID       approve one
    ledger-agent-mcp deny ID          deny one

Approvals live here, outside MCP, on purpose: the agent cannot reach this command.
"""

import argparse
import datetime as dt
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from .guardrails import GuardrailStore, default_store_path
from .server import format_amount


def _utf8_console() -> None:
    """Windows consoles and pipes often default to a legacy code page that can't print ✓, → or ·."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower() not in ("utf-8", "utf8"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ledger-agent-mcp")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server over stdio (default)")
    chat = sub.add_parser("chat", help="run a task with Claude through the MCP server")
    chat.add_argument("task", nargs="?", help="what to do; omit for an interactive prompt")
    chat.add_argument("--account", help="your own account id (payments come from here)")
    chat.add_argument("--contacts", help="JSON file mapping names to account ids")
    chat.add_argument("--model", help="Claude model id, or ollama:<name> for a free local model "
                                      "(default: $ANTHROPIC_MODEL or claude-sonnet-5-6)")
    evals = sub.add_parser("evals", help="run the eval suite")
    evals.add_argument("--model", help="Claude model id, or ollama:<name> for a free local model "
                                       "(default: $ANTHROPIC_MODEL or claude-sonnet-5-6)")
    evals.add_argument("--reference", action="store_true", help="replay reference solutions (no API key, free)")
    evals.add_argument("--only", help="comma-separated task ids")
    evals.add_argument("--repeat", type=int, default=1, help="run each task N times (models vary run to run)")
    evals.add_argument("--concurrency", type=int, default=None, help="parallel tasks (default 4; 1 for Ollama)")
    evals.add_argument("--min-pass-rate", type=float, default=0.0, help="exit 1 below this rate, e.g. 0.9")
    evals.add_argument("--out", default="eval-results", help="directory for results.json and report.md")
    sub.add_parser("approvals", help="list pending approval requests")
    for name in ("approve", "deny"):
        sub.add_parser(name, help=f"{name} a pending request").add_argument("approval_id")
    args = parser.parse_args(argv)
    if args.command not in (None, "serve"):  # serve's stdout carries the MCP protocol; leave it alone
        _utf8_console()

    if args.command in (None, "serve"):
        from .server import main as serve

        serve()
        return 0

    if args.command == "chat":
        return _chat(args)
    if args.command == "evals":
        return _evals(args)

    store = GuardrailStore(default_store_path())
    if args.command == "approvals":
        pending = store.list_approvals()
        if not pending:
            print("No transfers are waiting for approval.")
        for a in pending:
            when = dt.datetime.fromtimestamp(a.created_at).strftime("%Y-%m-%d %H:%M")
            print(f"{a.approval_id}  {format_amount(a.amount_cents, a.currency):>16}  "
                  f"{a.from_account_id} -> {a.to_account_id}  intent={a.intent_id}  requested {when}")
        return 0

    decision = store.decide(args.approval_id, approve=args.command == "approve")
    if decision is None:
        print(f"No pending request with id {args.approval_id}.", file=sys.stderr)
        return 1
    print(f"{decision.approval_id} {decision.status}: {format_amount(decision.amount_cents, decision.currency)} "
          f"(intent {decision.intent_id}). The agent can now retry with the same intent_id.")
    return 0


def print_event(kind: str, data) -> None:
    if kind == "tool_call":
        print(f"  → {data['name']}({json.dumps(data['arguments'])})")
    elif kind == "tool_result":
        if data["is_error"]:
            text = data["output"]
            code = json.loads(text[text.index("{"):])["error"]["code"] if "{" in text else "error"
            print(f"  ✗ {code}")
        else:
            print("  ✓ ok")
    elif kind == "text":
        print(f"\n{data}\n")


def print_summary(result, model_name: str | None = None) -> None:
    from .pricing import estimate_cost, format_cost

    tokens = result.input_tokens + result.output_tokens
    cost = estimate_cost(model_name or "", result.input_tokens, result.output_tokens)
    price = f" · ~{format_cost(cost)}" if cost is not None else ""
    note = "" if result.succeeded else f" · stopped: {result.stopped_because}"
    print(f"[{result.turns} turns · {len(result.tool_calls)} tool calls · {tokens:,} tokens{price} · "
          f"{result.seconds}s{note}]")


@asynccontextmanager
async def stdio_server_client():
    """Launch this package's MCP server as a subprocess, exactly as an MCP host would."""
    from mcp import Client, StdioServerParameters

    params = StdioServerParameters(command=sys.executable, args=["-m", "ledger_agent.cli", "serve"],
                                   env=dict(os.environ))
    async with Client(params) as client:
        yield client


async def run_chat(tasks, model, system: str, connect=stdio_server_client) -> list:
    from .agent import run_agent

    results = []
    async with connect() as client:
        for task in tasks:
            result = await run_agent(task, client, model, system=system, on_event=print_event)
            if not result.succeeded:
                print(result.final_text)
            print_summary(result, getattr(model, "model", None))
            results.append(result)
    return results


def _chat(args) -> int:
    import anyio

    from .agent import build_system_prompt
    from .claude_model import ClaudeModel
    from .ollama_model import OllamaModel, is_ollama

    if is_ollama(args.model):
        model = OllamaModel(args.model)
    elif os.environ.get("ANTHROPIC_API_KEY"):
        model = ClaudeModel(model=args.model)
    else:
        print("Set ANTHROPIC_API_KEY, or use a free local model with --model ollama:<name>.", file=sys.stderr)
        return 2
    contacts = json.loads(open(args.contacts, encoding="utf-8").read()) if args.contacts else {}
    system = build_system_prompt(args.account, contacts)

    def interactive():
        print("Type a task (Ctrl-D to quit). Each task is handled independently.")
        while True:
            try:
                line = input("> ").strip()
            except EOFError:
                return
            if line:
                yield line

    tasks = [args.task] if args.task else interactive()
    anyio.run(run_chat, tasks, model, system)
    return 0


def _evals(args) -> int:
    import logging

    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per HTTP request drowns the progress output
    import anyio

    from .evals.runner import reference_model, run_suite, summarize, write_report
    from .evals.tasks import TASKS

    tasks = TASKS
    if args.only:
        wanted = set(args.only.split(","))
        tasks = [t for t in TASKS if t.id in wanted]
        if unknown := wanted - {t.id for t in tasks}:
            print(f"Unknown task ids: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2

    from .ollama_model import OllamaModel, is_ollama

    if args.concurrency is None:
        args.concurrency = 1 if is_ollama(args.model) else 4  # a laptop runs one local model call at a time
    if args.reference:
        model_name, make_model = "reference", reference_model
    elif is_ollama(args.model):
        model_name = OllamaModel(args.model).model

        def make_model(_task):
            return OllamaModel(args.model)
    else:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("Set ANTHROPIC_API_KEY, use --reference, or use a free local model with --model ollama:<name>.",
                  file=sys.stderr)
            return 2
        from .claude_model import ClaudeModel

        model_name = ClaudeModel(model=args.model, client=object()).model

        def make_model(_task):
            return ClaudeModel(model=args.model)

    def progress(result):
        mark = "✓" if result.passed else "✗"
        print(f"  {mark} {result.id}" + ("" if result.passed else f": {'; '.join(result.failures)}"))

    print(f"Running {len(tasks)} task(s) x{args.repeat} with {model_name}")
    results = anyio.run(lambda: run_suite(tasks, make_model, args.repeat, args.concurrency, progress))
    summary = summarize(results, model_name)
    report = write_report(Path(args.out), model_name, summary, results)
    print("\n" + report)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(report)
    return 0 if summary["pass_rate"] >= args.min_pass_rate else 1


if __name__ == "__main__":
    sys.exit(main())
