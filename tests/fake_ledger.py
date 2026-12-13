"""In-memory stand-in for the idempotent-ledger HTTP API."""

import json
import re

import httpx


class FakeLedger:
    def __init__(self):
        self.accounts: dict[str, dict] = {}
        self.entries: dict[str, list[dict]] = {}
        self.fail_with: int | None = None  # set to e.g. 503 to simulate an outage
        self._next_entry = 1

    def add_account(self, account_id: str, name: str, balance_cents: int = 0, currency: str = "USD") -> None:
        self.accounts[account_id] = {"id": account_id, "name": name, "currency": currency,
                                     "balance_cents": balance_cents, "created_at": "2026-12-01T00:00:00Z"}
        self.entries.setdefault(account_id, [])

    def add_entry(self, account_id: str, amount_cents: int, transfer_id: str) -> None:
        self.entries[account_id].append({"id": self._next_entry, "transfer_id": transfer_id,
                                         "amount_cents": amount_cents,
                                         "created_at": f"2026-12-0{min(self._next_entry, 9)}T10:00:00Z"})
        self._next_entry += 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.fail_with:
            return httpx.Response(self.fail_with)
        path = request.url.path
        if m := re.fullmatch(r"/accounts/([^/]+)/entries", path):
            if m[1] not in self.accounts:
                return httpx.Response(404)
            after = int(request.url.params.get("after_id", 0))
            limit = int(request.url.params.get("limit", 50))
            page = [e for e in self.entries[m[1]] if e["id"] > after][:limit]
            return httpx.Response(200, json=page)
        if m := re.fullmatch(r"/accounts/([^/]+)", path):
            account = self.accounts.get(m[1])
            return httpx.Response(200, json=account) if account else httpx.Response(404)
        return httpx.Response(404)


def tool_error(result) -> dict:
    """Extract the structured error from a failed tool result (MCP prefixes the text with context)."""
    assert result.is_error, "expected the tool call to fail"
    text = result.content[0].text
    return json.loads(text[text.index("{"):])["error"]
