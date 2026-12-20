"""Command line entry point.

    ledger-agent-mcp                  run the MCP server over stdio (what MCP clients launch)
    ledger-agent-mcp chat "TASK"      let Claude do TASK through the server (needs ANTHROPIC_API_KEY)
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

from .guardrails import GuardrailStore, default_store_path
from .server import format_amount


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ledger-agent-mcp")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server over stdio (default)")
    chat = sub.add_parser("chat", help="run a task with Claude through the MCP server")
    chat.add_argument("task", nargs="?", help="what to do; omit for an interactive prompt")
    chat.add_argument("--account", help="your own account id (payments come from here)")
    chat.add_argument("--contacts", help="JSON file mapping names to account ids")
    chat.add_argument("--model", help="Claude model id (default: $ANTHROPIC_MODEL or claude-sonnet-5-5)")
    sub.add_parser("approvals", help="list pending approval requests")
    for name in ("approve", "deny"):
        sub.add_parser(name, help=f"{name} a pending request").add_argument("approval_id")
    args = parser.parse_args(argv)

    if args.command in (None, "serve"):
        from .server import main as serve

        serve()
        return 0

    if args.command == "chat":
        return _chat(args)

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


def print_summary(result) -> None:
    tokens = result.input_tokens + result.output_tokens
    note = "" if result.succeeded else f" · stopped: {result.stopped_because}"
    print(f"[{result.turns} turns · {len(result.tool_calls)} tool calls · {tokens:,} tokens · {result.seconds}s{note}]")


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
            print_summary(result)
            results.append(result)
    return results


def _chat(args) -> int:
    import anyio

    from .agent import build_system_prompt
    from .claude_model import ClaudeModel

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Set ANTHROPIC_API_KEY to use chat.", file=sys.stderr)
        return 2
    contacts = json.loads(open(args.contacts).read()) if args.contacts else {}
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
    anyio.run(run_chat, tasks, ClaudeModel(model=args.model), system)
    return 0


if __name__ == "__main__":
    sys.exit(main())
