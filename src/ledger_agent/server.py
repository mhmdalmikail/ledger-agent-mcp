"""MCP server exposing the ledger to AI agents. Milestone 1: read-only tools."""

import os
from typing import Annotated
from uuid import UUID

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from .ledger_client import LedgerClient, LedgerError

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

INSTRUCTIONS = """Tools for a double-entry payment ledger.
Amounts are integers in minor units (cents): 1050 means 10.50.
Account ids are UUIDs; never guess one. Ask the user if you don't have it."""


def format_amount(cents: int, currency: str) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100:,}.{abs(cents) % 100:02d} {currency}"


class Balance(BaseModel):
    account_id: str
    name: str
    balance_cents: int
    balance: str = Field(description="Human-readable amount, e.g. '1,234.56 USD'")
    currency: str


class Entry(BaseModel):
    transfer_id: str
    amount_cents: int
    amount: str
    direction: str = Field(description="'in' or 'out'")
    created_at: str


class Transactions(BaseModel):
    account_id: str
    currency: str
    entries: list[Entry]
    total_entries: int


def build_server(ledger: LedgerClient) -> MCPServer:
    server = MCPServer(name="ledger", instructions=INSTRUCTIONS, version="0.1.0")

    async def call(coro):
        try:
            return await coro
        except LedgerError as exc:
            # Agents get a short, actionable message, never a stack trace.
            raise ToolError(f"{exc.code}: {exc}") from exc

    @server.tool(annotations=READ_ONLY)
    async def get_balance(account_id: Annotated[UUID, Field(description="Account UUID")]) -> Balance:
        """Get an account's current balance."""
        account = await call(ledger.get_account(account_id))
        return Balance(
            account_id=account["id"],
            name=account["name"],
            balance_cents=account["balance_cents"],
            balance=format_amount(account["balance_cents"], account["currency"]),
            currency=account["currency"],
        )

    @server.tool(annotations=READ_ONLY)
    async def list_transactions(
        account_id: Annotated[UUID, Field(description="Account UUID")],
        limit: Annotated[int, Field(ge=1, le=100, description="How many entries to return")] = 20,
    ) -> Transactions:
        """List an account's most recent ledger entries, newest first.

        Negative amounts are money leaving the account; positive amounts are money arriving.
        """
        account = await call(ledger.get_account(account_id))
        entries = await call(ledger.list_entries(account_id))
        recent = sorted(entries, key=lambda e: e["id"], reverse=True)[:limit]
        return Transactions(
            account_id=account["id"],
            currency=account["currency"],
            entries=[
                Entry(
                    transfer_id=e["transfer_id"],
                    amount_cents=e["amount_cents"],
                    amount=format_amount(e["amount_cents"], account["currency"]),
                    direction="out" if e["amount_cents"] < 0 else "in",
                    created_at=e["created_at"],
                )
                for e in recent
            ],
            total_entries=len(entries),
        )

    return server


def main() -> None:
    base_url = os.environ.get("LEDGER_URL", "http://localhost:8000")
    timeout = float(os.environ.get("LEDGER_TIMEOUT_SECONDS", "5"))
    http = httpx.AsyncClient(base_url=base_url, timeout=timeout)
    build_server(LedgerClient(http)).run("stdio")


if __name__ == "__main__":
    main()
