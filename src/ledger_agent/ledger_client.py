"""Async HTTP client for the idempotent-ledger API, with timeouts and bounded retries.

Retrying a GET is always safe. Retrying POST /transfers is safe ONLY because every attempt carries the
same Idempotency-Key: if the first attempt succeeded but its response was lost, the retry gets the
original result back instead of paying twice.
"""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

import httpx

logger = logging.getLogger("ledger_agent.ledger_client")

# Statuses that mean "try again shortly": rate limited, or a proxy/ledger that is briefly down.
RETRYABLE_STATUS = {429, 502, 503, 504}


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3        # total attempts per call, including the first
    base_delay: float = 0.2      # seconds before the 2nd attempt; doubles each time
    max_delay: float = 2.0       # cap on a single wait
    deadline: float = 10.0       # give up rather than start a wait that would end past this many seconds
    jitter: bool = True          # randomise waits so many clients don't retry in lockstep

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        wait = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
        if self.jitter:
            wait *= random.uniform(0.5, 1.0)
        return max(wait, retry_after or 0.0)


def _retry_after(resp: httpx.Response) -> float | None:
    try:
        return float(resp.headers["Retry-After"])
    except (KeyError, ValueError):
        return None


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
    def __init__(
        self,
        http: httpx.AsyncClient,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._http = http
        self.retry = retry or RetryPolicy()
        self._sleep = sleep
        self._clock = clock

    async def _send(self, method: str, path: str, **kwargs) -> tuple[httpx.Response, int]:
        """Send with bounded retries. Returns (response, attempts) or raises LedgerUnavailable."""
        started = self._clock()
        attempt = 0
        while True:
            attempt += 1
            retry_after = None
            try:
                resp = await self._http.request(method, path, **kwargs)
                if resp.status_code not in RETRYABLE_STATUS:
                    return resp, attempt
                reason, retry_after = f"HTTP {resp.status_code}", _retry_after(resp)
            except httpx.TransportError as exc:  # connect errors and timeouts
                reason = exc.__class__.__name__

            if attempt >= self.retry.max_attempts:
                break
            wait = self.retry.delay(attempt, retry_after)
            if self._clock() - started + wait > self.retry.deadline:
                break
            logger.warning("ledger call failed, retrying", extra={"method": method, "path": path,
                                                                  "attempt": attempt, "reason": reason,
                                                                  "wait_s": round(wait, 3)})
            await self._sleep(wait)
        raise LedgerUnavailable(f"Ledger unavailable after {attempt} attempt(s): {reason}.")

    async def _get(self, path: str, **params) -> dict | list:
        resp, _ = await self._send("GET", path, params=params or None)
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

    async def create_transfer(self, idempotency_key: str, body: dict) -> tuple[dict, bool, int]:
        """POST a transfer. Returns (transfer, replayed, attempts). Safe to call again with the same key."""
        resp, attempts = await self._send("POST", "/transfers", json=body,
                                          headers={"Idempotency-Key": idempotency_key})
        replayed = resp.headers.get("Idempotent-Replayed") == "true"
        if resp.status_code == 201:
            return resp.json(), replayed, attempts
        if resp.status_code >= 500:
            raise LedgerUnavailable(f"Ledger returned HTTP {resp.status_code}.")
        try:
            error = resp.json()["error"]
        except (ValueError, KeyError, TypeError):
            raise LedgerError(f"Unexpected ledger response: HTTP {resp.status_code}.") from None
        raise _TRANSFER_ERRORS.get(error.get("code"), LedgerError)(error.get("message", "Transfer rejected."))
