"""The server recovers from transient failures by itself, and never pays twice while doing so."""

import httpx
import pytest

from ledger_agent.ledger_client import CircuitBreaker, CircuitOpen, LedgerClient, LedgerUnavailable, RetryPolicy
from ledger_agent.testing import FakeLedger, tool_error

pytestmark = pytest.mark.anyio

ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def ledger():
    fake = FakeLedger()
    fake.add_account(ALICE, "alice", balance_cents=10_000)
    fake.add_account(BOB, "bob")
    return fake


@pytest.fixture
async def client(ledger, mcp_client_for):
    async with mcp_client_for(ledger) as c:
        yield c


def pay(intent="invoice-0001-bob", amount=2_500) -> dict:
    return {"intent_id": intent, "from_account_id": ALICE, "to_account_id": BOB,
            "amount_cents": amount, "currency": "USD"}


async def test_lost_response_is_recovered_without_double_payment(client, ledger):
    """The worst case: the ledger moved the money, but the reply never arrived.

    A naive client retries and pays again. Ours retries with the same Idempotency-Key and gets
    the original transfer back.
    """
    ledger.faults = ["lost_response"]
    receipt = (await client.call_tool("transfer", pay())).structured_content
    assert receipt["attempts"] == 2
    assert ledger.transfer_posts == 2
    assert ledger.accounts[ALICE]["balance_cents"] == 7_500
    assert ledger.accounts[BOB]["balance_cents"] == 2_500


@pytest.mark.parametrize("fault", ["503", "502", "504", "timeout", "connect_error"])
async def test_transient_failures_are_retried(client, ledger, fault):
    ledger.faults = [fault]
    receipt = (await client.call_tool("transfer", pay())).structured_content
    assert receipt["status"] == "completed"
    assert receipt["attempts"] == 2


async def test_backoff_doubles_between_attempts(client, ledger, sleeps):
    ledger.faults = ["503", "503"]
    receipt = (await client.call_tool("transfer", pay())).structured_content
    assert receipt["attempts"] == 3
    assert sleeps == [0.2, 0.4]


async def test_rate_limit_honours_retry_after(client, ledger, sleeps):
    ledger.faults = ["429"]
    await client.call_tool("transfer", pay())
    assert sleeps == [1.0]


async def test_retries_are_bounded(client, ledger):
    """A ledger that stays down gets 3 attempts, then the agent is told, not left hanging."""
    ledger.fail_with = 503
    error = tool_error(await client.call_tool("transfer", pay()))
    assert error["code"] == "ledger_unavailable"
    assert error["retryable"] is True
    assert "after 3 attempt(s)" in error["message"]
    assert ledger.requests == 3


async def test_business_errors_are_not_retried(client, ledger):
    error = tool_error(await client.call_tool("transfer", pay(amount=999_999)))
    assert error["code"] == "insufficient_funds"
    assert ledger.transfer_posts == 1


async def test_reads_are_retried_too(client, ledger):
    ledger.faults = ["timeout", "503"]
    result = await client.call_tool("get_balance", {"account_id": ALICE})
    assert result.structured_content["balance_cents"] == 10_000


async def test_deadline_stops_retries_early(ledger):
    """With a 1s budget, the client won't start a 2s wait just to try once more."""
    now = [0.0]

    async def advancing_sleep(seconds):
        now[0] += seconds

    http = httpx.AsyncClient(transport=httpx.MockTransport(ledger.handler), base_url="http://ledger")
    client = LedgerClient(http, retry=RetryPolicy(max_attempts=10, base_delay=0.5, deadline=1.0, jitter=False),
                          sleep=advancing_sleep, clock=lambda: now[0])
    ledger.fail_with = 503
    with pytest.raises(LedgerUnavailable, match="after 2 attempt"):
        await client.get_account(ALICE)
    assert ledger.requests == 2


def test_jitter_stays_within_bounds():
    policy = RetryPolicy(base_delay=0.2)
    waits = [policy.delay(attempt=2) for _ in range(200)]
    assert all(0.2 <= w <= 0.4 for w in waits)
    assert len({round(w, 4) for w in waits}) > 1, "waits are randomised"


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def direct_client(ledger, clock, threshold=3, cooldown=30.0) -> LedgerClient:
    async def no_sleep(_):
        pass

    http = httpx.AsyncClient(transport=httpx.MockTransport(ledger.handler), base_url="http://ledger")
    return LedgerClient(http, retry=RetryPolicy(max_attempts=2, jitter=False), sleep=no_sleep, clock=clock,
                        breaker=CircuitBreaker(threshold=threshold, cooldown=cooldown, clock=clock))


async def test_circuit_opens_after_repeated_failures_and_fails_fast(ledger):
    clock = FakeClock()
    client = direct_client(ledger, clock)
    ledger.fail_with = 503
    for _ in range(3):
        with pytest.raises(LedgerUnavailable):
            await client.get_account(ALICE)
    assert client.breaker.state == "open"
    calls_so_far = ledger.requests

    with pytest.raises(CircuitOpen) as exc:
        await client.get_account(ALICE)
    assert ledger.requests == calls_so_far, "an open circuit doesn't touch the ledger"
    assert exc.value.details["retry_after_seconds"] == 30


async def test_circuit_trial_call_after_cooldown(ledger):
    clock = FakeClock()
    client = direct_client(ledger, clock)
    ledger.fail_with = 503
    for _ in range(3):
        with pytest.raises(LedgerUnavailable):
            await client.get_account(ALICE)

    clock.now = 31
    assert client.breaker.state == "half_open"
    with pytest.raises(LedgerUnavailable):  # trial fails -> open again immediately
        await client.get_account(ALICE)
    assert client.breaker.state == "open"

    clock.now = 62
    ledger.fail_with = None
    assert (await client.get_account(ALICE))["balance_cents"] == 10_000
    assert client.breaker.state == "closed"


async def test_success_resets_the_failure_count(ledger):
    client = direct_client(ledger, FakeClock())
    for _ in range(5):
        ledger.faults = ["503", "503"]  # one failed call (both attempts fail)...
        with pytest.raises(LedgerUnavailable):
            await client.get_account(ALICE)
        await client.get_account(ALICE)  # ...then a success
    assert client.breaker.state == "closed"


async def test_agent_is_told_how_long_to_wait(ledger, mcp_client_for):
    async with mcp_client_for(ledger) as c:
        ledger.fail_with = 503
        for _ in range(5):
            await c.call_tool("get_balance", {"account_id": ALICE})
        error = tool_error(await c.call_tool("transfer", pay()))
    assert error["code"] == "ledger_circuit_open"
    assert error["retryable"] is True
    assert 0 < error["retry_after_seconds"] <= 30
    assert "delayed, not failed" in error["hint"]
