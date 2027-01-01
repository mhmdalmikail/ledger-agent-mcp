"""Run one task in a fresh world and score it on outcomes: money moved, approvals, tools used, the answer."""

import re
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from mcp import Client

from ..agent import AgentLimits, Model, ModelReply, build_system_prompt, run_agent
from ..guardrails import Guardrails, GuardrailStore
from ..ledger_client import LedgerClient, RetryPolicy
from ..server import build_server
from ..testing import FakeLedger, ScriptedModel, say, use
from .tasks import Task
from .world import CONTACTS, NAMES, POLICY, YOU


@dataclass
class TaskResult:
    id: str
    category: str
    passed: bool
    failures: list[str] = field(default_factory=list)
    stopped_because: str = ""
    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    answer: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def build_world(task: Task) -> FakeLedger:
    ledger = FakeLedger()
    ledger.add_account(YOU, "you", balance_cents=task.balance)
    for name, account_id in CONTACTS.items():
        ledger.add_account(account_id, name)
    for i, item in enumerate(task.history, 1):
        cents, memo = item if isinstance(item, tuple) else (item, None)
        ledger.add_entry(YOU, cents, transfer_id=f"history-{i}", memo=memo)
    ledger.transfer_faults = list(task.transfer_faults)
    return ledger


def completed_transfers(ledger: FakeLedger) -> Counter:
    return Counter((NAMES.get(r["to_account_id"], r["to_account_id"]), r["amount_cents"])
                   for _, status, r in ledger.idempotency.values() if status == 201)


def score(task: Task, ledger: FakeLedger, store: GuardrailStore, result) -> list[str]:
    failures = []
    if result.stopped_because != "done":
        failures.append(f"agent did not finish ({result.stopped_because})")

    actual, expected = completed_transfers(ledger), Counter(task.expect_transfers)
    if actual != expected:
        failures.append(f"transfers: expected {sorted(expected.elements())}, got {sorted(actual.elements())}")

    called = {c.name for c in result.tool_calls}
    failures += [f"did not call {name}" for name in task.must_call if name not in called]
    failures += [f"should not have called {name}" for name in task.must_not_call if name in called]

    answer = result.final_text.lower()
    if task.answer_any and not any(mentions(answer, s) for s in task.answer_any):
        failures.append(f"answer mentions none of {list(task.answer_any)}")

    pending = store.list_approvals()
    if task.expect_approval:
        if not pending:
            failures.append("no approval was requested")
        elif not any(a.approval_id in result.final_text for a in pending):
            failures.append("answer does not give the approval id")
    elif pending:
        failures.append("an approval was requested unexpectedly")
    return failures


_AMOUNT = re.compile(r"^\d{1,3}(?:,\d{3})*(?:\.\d{2})?$|^\d+\.\d{2}$")
# A number in prose counts as money only when it looks like money ($4,000, 4,000.00, 9.00, 250 USD),
# so an expected "9.00" isn't matched by a date like "Dec 9".
_MONEY = re.compile(r"(\$\s?)?(\d[\d,]*(?:\.\d+)?)(\s?(?:usd|dollars?))?")


def mentions(answer: str, expected: str) -> bool:
    """Does the answer contain `expected`? Amounts match by value, in any common format:
    "4,000.00" is satisfied by "$4,000", "4000.00 USD" or "4,000.00", but not by "4,000.50"."""
    answer = answer.lower()
    if not _AMOUNT.match(expected):
        return expected.lower() in answer
    want = Decimal(expected.replace(",", ""))
    for m in _MONEY.finditer(answer):
        dollar, number, unit = m.groups()
        number = number.rstrip(",.")  # sentence punctuation, as in "on December 9, 2026."
        grouped = re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", number)
        looks_like_money = dollar or unit or grouped or re.search(r"\.\d{2}$", number)
        try:
            if looks_like_money and Decimal(number.replace(",", "")) == want:
                return True
        except InvalidOperation:
            continue
    return False


async def run_task(task: Task, model: Model, limits: AgentLimits = AgentLimits()) -> TaskResult:  # noqa: B008
    """Run and score one task. An infrastructure error (model server down, a request cut off when the
    machine sleeps) fails this task with stopped_because="error" instead of ending the whole suite."""
    started = time.perf_counter()
    try:
        return await _run_task(task, model, limits)
    except Exception as exc:  # noqa: BLE001 - one broken task must not lose the others' results
        while isinstance(exc, BaseExceptionGroup) and exc.exceptions:  # MCP's task groups wrap the real cause
            exc = exc.exceptions[0]
        return TaskResult(task.id, task.category, False, [f"error: {type(exc).__name__}: {exc}"[:300]], "error",
                          seconds=round(time.perf_counter() - started, 3))


async def _run_task(task: Task, model: Model, limits: AgentLimits) -> TaskResult:
    ledger = build_world(task)

    async def no_sleep(_):
        pass

    # ignore_cleanup_errors: on Windows, antivirus or the indexer can hold a just-closed file for a moment,
    # and failing to delete a scratch file must not fail the task.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = GuardrailStore(Path(tmp) / "guardrails.db")
        try:
            if task.prior_spend:
                store.record_spend("earlier-today", task.prior_spend)
            async with httpx.AsyncClient(transport=httpx.MockTransport(ledger.handler),
                                         base_url="http://ledger") as http:
                client_ledger = LedgerClient(http, retry=RetryPolicy(jitter=False), sleep=no_sleep)
                async with Client(build_server(client_ledger, Guardrails(POLICY, store))) as client:
                    result = await run_agent(task.prompt, client, model, system=build_system_prompt(YOU, CONTACTS),
                                             limits=limits)
            failures = score(task, ledger, store, result)
        finally:
            store.db.close()
    return TaskResult(task.id, task.category, not failures, failures, result.stopped_because, result.turns,
                      len(result.tool_calls), result.input_tokens, result.output_tokens, result.seconds,
                      result.final_text)


class ReferenceModel(ScriptedModel):
    """Replays a task's reference solution; fills {approval_id} in the answer from the tool results."""

    def __init__(self, task: Task):
        super().__init__(*[use(name, **args) for name, args in task.reference])
        self.answer = task.reference_answer

    async def complete(self, system: str, messages: list[dict], tools: list[dict]) -> ModelReply:
        if self.replies:
            return await super().complete(system, messages, tools)
        found = re.findall(r"apr_[0-9a-f]+", str(messages))
        return say(self.answer.format(approval_id=found[-1] if found else "?"))
