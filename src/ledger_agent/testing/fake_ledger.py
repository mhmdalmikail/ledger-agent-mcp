"""In-memory stand-in for the idempotent-ledger HTTP API."""

import json
import re

import httpx


class FakeLedger:
    def __init__(self):
        self.accounts: dict[str, dict] = {}
        self.entries: dict[str, list[dict]] = {}
        self.fail_with: int | None = None  # set to e.g. 503 to simulate a lasting outage
        # One-shot faults, consumed one per request in order:
        #   "503" / "502" / "504"  return that status without processing
        #   "429"                  rate limited, with Retry-After: 1
        #   "timeout"              the request times out before the ledger sees it
        #   "connect_error"        the connection is refused
        #   "lost_response"        the ledger PROCESSES the request, then the response is lost (timeout)
        self.faults: list[str] = []
        self.transfer_faults: list[str] = []  # same fault names, consumed only by POST /transfers
        self.transfer_faults: list[str] = []  # same kinds, but only consumed by POST /transfers
        self.requests = 0
        self._next_entry = 1
        self.idempotency: dict[str, tuple[str, int, dict]] = {}  # key -> (body fingerprint, status, response)
        self.transfer_posts = 0  # how many POST /transfers reached the ledger

    def add_account(self, account_id: str, name: str, balance_cents: int = 0, currency: str = "USD") -> None:
        self.accounts[account_id] = {"id": account_id, "name": name, "currency": currency,
                                     "balance_cents": balance_cents, "created_at": "2026-12-01T00:00:00Z"}
        self.entries.setdefault(account_id, [])

    def add_entry(self, account_id: str, amount_cents: int, transfer_id: str, memo: str | None = None) -> None:
        self.entries[account_id].append({"id": self._next_entry, "transfer_id": transfer_id,
                                         "amount_cents": amount_cents, "memo": memo,
                                         "created_at": f"2026-12-0{min(self._next_entry, 9)}T10:00:00Z"})
        self._next_entry += 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        fault = self.faults.pop(0) if self.faults else None
        if request.method == "POST" and self.transfer_faults:
            fault = self.transfer_faults.pop(0)
        if fault is None and self.transfer_faults and request.method == "POST":
            fault = self.transfer_faults.pop(0)
        if fault == "timeout":
            raise httpx.ReadTimeout("simulated timeout", request=request)
        if fault == "connect_error":
            raise httpx.ConnectError("simulated connection refused", request=request)
        if fault == "429":
            return httpx.Response(429, headers={"Retry-After": "1"})
        if fault and fault.isdigit():
            return httpx.Response(int(fault))
        if self.fail_with:
            return httpx.Response(self.fail_with)
        response = self._route(request)
        if fault == "lost_response":
            raise httpx.ReadTimeout("simulated lost response", request=request)
        return response

    def _route(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/transfers":
            return self._transfer(request)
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

    def _transfer(self, request: httpx.Request) -> httpx.Response:
        """Mirrors idempotent-ledger: stored responses (including rejections) are replayed per key."""
        self.transfer_posts += 1
        key = request.headers["Idempotency-Key"]
        body = json.loads(request.content)
        fingerprint = json.dumps(body, sort_keys=True)
        if key in self.idempotency:
            stored_fp, status, response = self.idempotency[key]
            if stored_fp != fingerprint:
                return _error(422, "idempotency_key_reused", "Key used with a different body.")
            return httpx.Response(status, json=response, headers={"Idempotent-Replayed": "true"})

        src, dst = self.accounts.get(body["from_account_id"]), self.accounts.get(body["to_account_id"])
        if not src or not dst:
            status, response = 404, {"error": {"code": "account_not_found", "message": "Unknown account."}}
        elif not (src["currency"] == dst["currency"] == body["currency"]):
            status, response = 422, {"error": {"code": "currency_mismatch", "message": "Currency mismatch."}}
        elif src["balance_cents"] < body["amount_cents"]:
            status, response = 422, {"error": {"code": "insufficient_funds", "message": "Balance too low."}}
        else:
            transfer_id = f"tr-{len(self.idempotency) + 1}"
            src["balance_cents"] -= body["amount_cents"]
            dst["balance_cents"] += body["amount_cents"]
            self.add_entry(src["id"], -body["amount_cents"], transfer_id, body.get("memo"))
            self.add_entry(dst["id"], body["amount_cents"], transfer_id, body.get("memo"))
            status, response = 201, {**body, "id": transfer_id, "created_at": "2026-12-13T12:00:00Z"}
        self.idempotency[key] = (fingerprint, status, response)
        return httpx.Response(status, json=response)


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message}})


def tool_error(result) -> dict:
    """Extract the structured error from a failed tool result (MCP prefixes the text with context)."""
    assert result.is_error, "expected the tool call to fail"
    text = result.content[0].text
    return json.loads(text[text.index("{"):])["error"]
