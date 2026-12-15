"""Command line entry point.

    ledger-agent-mcp                  run the MCP server over stdio (what MCP clients launch)
    ledger-agent-mcp approvals        list transfers waiting for a human decision
    ledger-agent-mcp approve ID       approve one
    ledger-agent-mcp deny ID          deny one

Approvals live here, outside MCP, on purpose: the agent cannot reach this command.
"""

import argparse
import datetime as dt
import sys

from .guardrails import GuardrailStore, default_store_path
from .server import format_amount


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ledger-agent-mcp")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server over stdio (default)")
    sub.add_parser("approvals", help="list pending approval requests")
    for name in ("approve", "deny"):
        sub.add_parser(name, help=f"{name} a pending request").add_argument("approval_id")
    args = parser.parse_args(argv)

    if args.command in (None, "serve"):
        from .server import main as serve

        serve()
        return 0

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


if __name__ == "__main__":
    sys.exit(main())
