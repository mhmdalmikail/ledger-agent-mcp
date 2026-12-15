"""Guardrails: rules an agent cannot talk its way past.

The policy is enforced in code, outside the model. Prompt instructions ("don't send more than $1,000")
can be ignored or overridden by injected text; these checks cannot. The agent has no tool to approve
its own transfers. Approval happens out-of-band, through the CLI, by a human.
"""

import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

DAY_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class Policy:
    max_transfer_cents: int = 100_000          # hard ceiling per transfer (1,000.00)
    daily_limit_cents: int = 500_000           # rolling 24h total the agent may send (5,000.00)
    approval_threshold_cents: int = 20_000     # transfers at or above this need a human (200.00)
    allowed_payees: frozenset[str] = field(default_factory=frozenset)  # empty = any payee allowed

    @classmethod
    def from_env(cls) -> "Policy":
        env = os.environ.get
        payees = {p.strip().lower() for p in env("ALLOWED_PAYEES", "").split(",") if p.strip()}
        return cls(
            max_transfer_cents=int(env("MAX_TRANSFER_CENTS", cls.max_transfer_cents)),
            daily_limit_cents=int(env("DAILY_LIMIT_CENTS", cls.daily_limit_cents)),
            approval_threshold_cents=int(env("APPROVAL_THRESHOLD_CENTS", cls.approval_threshold_cents)),
            allowed_payees=frozenset(payees),
        )


@dataclass(frozen=True)
class Approval:
    approval_id: str
    intent_id: str
    fingerprint: str
    from_account_id: str
    to_account_id: str
    amount_cents: int
    currency: str
    status: str  # pending | approved | denied
    created_at: float


class GuardrailStore:
    """SQLite file shared by the MCP server and the approvals CLI. Survives restarts."""

    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS spend (
                intent_id TEXT PRIMARY KEY, amount_cents INTEGER NOT NULL, completed_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS approvals (
                approval_id TEXT PRIMARY KEY, intent_id TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL,
                from_account_id TEXT NOT NULL, to_account_id TEXT NOT NULL, amount_cents INTEGER NOT NULL,
                currency TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL,
                decided_at REAL);
        """)

    # --- spending ---------------------------------------------------------------------------
    def is_completed(self, intent_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM spend WHERE intent_id = ?", (intent_id,)).fetchone() is not None

    def record_spend(self, intent_id: str, amount_cents: int, now: float | None = None) -> None:
        self.db.execute("INSERT OR IGNORE INTO spend VALUES (?, ?, ?)", (intent_id, amount_cents, now or time.time()))

    def spent_last_24h(self, now: float | None = None) -> int:
        since = (now or time.time()) - DAY_SECONDS
        row = self.db.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM spend WHERE completed_at > ?", (since,))
        return row.fetchone()[0]

    # --- approvals --------------------------------------------------------------------------
    def get_approval(self, intent_id: str) -> Approval | None:
        row = self.db.execute("SELECT * FROM approvals WHERE intent_id = ?", (intent_id,)).fetchone()
        return _approval(row) if row else None

    def request_approval(self, intent_id: str, fingerprint: str, from_account_id: str, to_account_id: str,
                         amount_cents: int, currency: str) -> Approval:
        approval_id = "apr_" + secrets.token_hex(4)
        self.db.execute(
            "INSERT OR IGNORE INTO approvals (approval_id, intent_id, fingerprint, from_account_id, to_account_id, "
            "amount_cents, currency, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (approval_id, intent_id, fingerprint, from_account_id, to_account_id, amount_cents, currency, time.time()),
        )
        return self.get_approval(intent_id)

    def list_approvals(self, status: str | None = "pending") -> list[Approval]:
        sql, args = "SELECT * FROM approvals", ()
        if status:
            sql, args = sql + " WHERE status = ?", (status,)
        return [_approval(r) for r in self.db.execute(sql + " ORDER BY created_at", args)]

    def decide(self, approval_id: str, approve: bool) -> Approval | None:
        """Approve or deny a pending request. Returns None if no pending request has that id."""
        cur = self.db.execute(
            "UPDATE approvals SET status = ?, decided_at = ? WHERE approval_id = ? AND status = 'pending'",
            ("approved" if approve else "denied", time.time(), approval_id),
        )
        if cur.rowcount == 0:
            return None
        row = self.db.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
        return _approval(row)


def _approval(row: sqlite3.Row) -> Approval:
    return Approval(**{k: row[k] for k in Approval.__dataclass_fields__})


def default_store_path() -> Path:
    return Path(os.environ.get("GUARDRAIL_DB", Path.home() / ".ledger-agent" / "guardrails.db"))


@dataclass
class Guardrails:
    policy: Policy
    store: GuardrailStore
