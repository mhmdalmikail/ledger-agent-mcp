"""Thin async HTTP client for the idempotent-ledger API."""

from uuid import UUID

import httpx


class LedgerError(Exception):
    """Base class for ledger failures that an agent should be told about."""

    code = "ledger_error"


class AccountNotFound(LedgerError):
    code = "account_not_found"


class LedgerUnavailable(LedgerError):
    code = "ledger_unavailable"


class InsufficientFunds(LedgerError):
    code = "insufficient_funds"


class CurrencyMismatch(LedgerError):
    code = "currency_mismatch"


class IntentReused(LedgerError):
    code = "intent_id_reused"


# Ledger error code -> exception raised to the MCP layer
_TRANSFER_ERRORS = {
    "account_not_found": AccountNotFound,
    "insufficient_funds": InsufficientFunds,
    "currency_mismatch": CurrencyMismatch,
    "idempotency_key_reused": IntentReused,
}


class LedgerClient:
    def __init__(self, http: httpx.AsyncClient):
        self._http = http

    async def _get(self, path: str, **params) -> dict | list:
        try:
            resp = await self._http.get(path, params=params or None)
        except httpx.TransportError as exc:
            raise LedgerUnavailable(f"Could not reach the ledger: {exc.__class__.__name__}") from exc
        if resp.status_code == 404:
            raise AccountNotFound("No account with that id exists.")
        if resp.status_code >= 500:
            raise LedgerUnavailable(f"Ledger returned HTTP {resp.status_code}.")
        resp.raise_for_status()
        return resp.json()

    async def get_account(self, account_id: UUID) -> dict:
        return await self._get(f"/accounts/{account_id}")

    async def list_entries(self, account_id: UUID, limit: int = 500) -> list[dict]:
        # The ledger paginates oldest-first by cursor; read pages until exhausted.
        entries: list[dict] = []
        after_id = 0
        while True:
            page = await self._get(f"/accounts/{account_id}/entries", after_id=after_id, limit=limit)
            entries.extend(page)
            if len(page) < limit:
                return entries
            after_id = page[-1]["id"]

    async def create_transfer(self, idempotency_key: str, body: dict) -> tuple[dict, bool]:
        """POST a transfer. Returns (transfer, replayed). Safe to call again with the same key."""
        try:
            resp = await self._http.post("/transfers", json=body, headers={"Idempotency-Key": idempotency_key})
        except httpx.TransportError as exc:
            raise LedgerUnavailable(f"Could not reach the ledger: {exc.__class__.__name__}") from exc
        replayed = resp.headers.get("Idempotent-Replayed") == "true"
        if resp.status_code == 201:
            return resp.json(), replayed
        if resp.status_code >= 500:
            raise LedgerUnavailable(f"Ledger returned HTTP {resp.status_code}.")
        try:
            error = resp.json()["error"]
        except (ValueError, KeyError, TypeError):
            raise LedgerError(f"Unexpected ledger response: HTTP {resp.status_code}.") from None
        raise _TRANSFER_ERRORS.get(error.get("code"), LedgerError)(error.get("message", "Transfer rejected."))
