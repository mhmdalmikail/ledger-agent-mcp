"""MCP server exposing the ledger to AI agents."""

import os
from typing import Annotated
from uuid import UUID

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from .errors import AgentError
from .ledger_client import LedgerClient, LedgerError

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
# Moves money, but repeating a call with the same intent_id is safe, so it is still idempotent.
MOVES_MONEY = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)

MAX_TRANSFER_CENTS = 100_000_000  # absolute sanity cap (1,000,000.00); business limits arrive in M3

IntentId = Annotated[str, Field(
    pattern=r"^[a-z0-9][a-z0-9-]{7,63}$",
    description="Your own id for THIS payment, e.g. 'rent-dec-2026-alice'. 8-64 chars: a-z, 0-9, '-'. "
                "Reuse the same intent_id when retrying the same payment; use a new one for a new payment.",
)]
Cents = Annotated[int, Field(
    strict=True, gt=0, le=MAX_TRANSFER_CENTS,
    description="Whole number of cents. 10.50 USD is 1050. Decimals are rejected, never rounded.",
)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$", description="ISO 4217 code, e.g. USD")]

INSTRUCTIONS = """Tools for a double-entry payment ledger.
Amounts are integers in minor units (cents): 1050 means 10.50.
Account ids are UUIDs; never guess one. Ask the user if you don't have it.
Errors are JSON with `code`, `retryable` and `hint`; follow the hint."""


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


class TransferReceipt(BaseModel):
    transfer_id: str
    status: str = Field(description="'completed', or 'already_completed' if this intent_id was processed before")
    from_account_id: str
    to_account_id: str
    amount_cents: int
    amount: str
    currency: str
    created_at: str


def build_server(ledger: LedgerClient) -> MCPServer:
    server = MCPServer(name="ledger", instructions=INSTRUCTIONS, version="0.2.0")

    async def call(coro):
        try:
            return await coro
        except LedgerError as exc:
            # Agents get a short, actionable message, never a stack trace.
            raise AgentError(exc.code, str(exc)) from exc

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

    @server.tool(annotations=MOVES_MONEY)
    async def transfer(
        intent_id: IntentId,
        from_account_id: Annotated[UUID, Field(description="Account the money leaves")],
        to_account_id: Annotated[UUID, Field(description="Account the money arrives in")],
        amount_cents: Cents,
        currency: Currency,
    ) -> TransferReceipt:
        """Move money between two accounts.

        Exactly-once: if the call times out or fails with a retryable error, call again with the SAME
        intent_id. The ledger guarantees the payment happens at most once per intent_id.
        """
        if from_account_id == to_account_id:
            raise AgentError("invalid_request", "from_account_id and to_account_id must be different accounts.")
        body = {"from_account_id": str(from_account_id), "to_account_id": str(to_account_id),
                "amount_cents": amount_cents, "currency": currency}
        result, replayed = await call(ledger.create_transfer(f"agent-intent:{intent_id}", body))
        return TransferReceipt(
            transfer_id=result["id"],
            status="already_completed" if replayed else "completed",
            from_account_id=result["from_account_id"],
            to_account_id=result["to_account_id"],
            amount_cents=result["amount_cents"],
            amount=format_amount(result["amount_cents"], result["currency"]),
            currency=result["currency"],
            created_at=result["created_at"],
        )

    return server


def main() -> None:
    base_url = os.environ.get("LEDGER_URL", "http://localhost:8000")
    timeout = float(os.environ.get("LEDGER_TIMEOUT_SECONDS", "5"))
    http = httpx.AsyncClient(base_url=base_url, timeout=timeout)
    build_server(LedgerClient(http)).run("stdio")


if __name__ == "__main__":
    main()
