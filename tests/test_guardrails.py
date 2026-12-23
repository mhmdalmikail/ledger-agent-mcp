"""Guardrails hold no matter what the agent asks for."""

import pytest

from ledger_agent.guardrails import GuardrailStore, Policy
from ledger_agent.testing import FakeLedger, tool_error

pytestmark = pytest.mark.anyio

ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
MALLORY = "44444444-4444-4444-4444-444444444444"

POLICY = Policy(max_transfer_cents=100_000, daily_limit_cents=150_000, approval_threshold_cents=20_000,
                allowed_payees=frozenset({BOB}))


@pytest.fixture
def ledger():
    fake = FakeLedger()
    fake.add_account(ALICE, "alice", balance_cents=1_000_000)
    fake.add_account(BOB, "bob")
    fake.add_account(MALLORY, "mallory")
    return fake


@pytest.fixture
def store(tmp_path):
    return GuardrailStore(tmp_path / "guardrails.db")


@pytest.fixture
async def client(ledger, store, mcp_client_for):
    async with mcp_client_for(ledger, policy=POLICY, store=store) as c:
        yield c


def pay(amount, intent, dst=BOB) -> dict:
    return {"intent_id": intent, "from_account_id": ALICE, "to_account_id": dst,
            "amount_cents": amount, "currency": "USD"}


async def test_small_transfer_to_allowed_payee_goes_through(client, ledger):
    result = await client.call_tool("transfer", pay(5_000, "small-payment-1"))
    assert not result.is_error
    assert ledger.accounts[BOB]["balance_cents"] == 5_000


async def test_payee_not_on_allowlist_is_blocked(client, ledger):
    error = tool_error(await client.call_tool("transfer", pay(5_000, "pay-mallory-01", dst=MALLORY)))
    assert error["code"] == "payee_not_allowed"
    assert ledger.transfer_posts == 0


async def test_per_transfer_limit(client, ledger):
    error = tool_error(await client.call_tool("transfer", pay(100_001, "too-big-payment")))
    assert error["code"] == "limit_exceeded"
    assert "do not split" in error["hint"]
    assert ledger.transfer_posts == 0


async def test_large_transfer_waits_for_human_approval(client, ledger, store):
    error = tool_error(await client.call_tool("transfer", pay(50_000, "big-invoice-0042")))
    assert error["code"] == "approval_required"
    approval_id = error["approval_id"]
    assert ledger.transfer_posts == 0

    # Asking again before a human decides changes nothing and creates no second request.
    again = tool_error(await client.call_tool("transfer", pay(50_000, "big-invoice-0042")))
    assert again["approval_id"] == approval_id
    assert len(store.list_approvals()) == 1

    store.decide(approval_id, approve=True)  # a human, via the CLI
    receipt = (await client.call_tool("transfer", pay(50_000, "big-invoice-0042"))).structured_content
    assert receipt["status"] == "completed"
    assert ledger.accounts[BOB]["balance_cents"] == 50_000


async def test_approval_cannot_be_reused_for_a_bigger_amount(client, store):
    error = tool_error(await client.call_tool("transfer", pay(25_000, "approved-invoice")))
    store.decide(error["approval_id"], approve=True)
    swapped = tool_error(await client.call_tool("transfer", pay(99_000, "approved-invoice")))
    assert swapped["code"] == "intent_id_reused"


async def test_denied_transfer_stays_denied(client, ledger, store):
    error = tool_error(await client.call_tool("transfer", pay(30_000, "suspicious-payment")))
    store.decide(error["approval_id"], approve=False)
    denied = tool_error(await client.call_tool("transfer", pay(30_000, "suspicious-payment")))
    assert denied["code"] == "approval_denied"
    assert ledger.transfer_posts == 0


async def test_daily_limit_blocks_splitting_a_payment(client, ledger, store):
    """Splitting 2,000.00 into small payments to dodge approval runs into the 24h budget."""
    results = [await client.call_tool("transfer", pay(19_999, f"split-payment-{i:02d}")) for i in range(10)]
    succeeded = [r for r in results if not r.is_error]
    assert len(succeeded) == 7  # 7 x 199.99 = 1,399.93; an 8th would pass 1,500.00
    assert tool_error(results[-1])["code"] == "daily_limit_exceeded"
    assert ledger.accounts[BOB]["balance_cents"] <= POLICY.daily_limit_cents


async def test_retry_of_completed_transfer_is_not_blocked_by_its_own_spend(client, ledger):
    """7 x 190.00 uses most of the 1,500.00 budget; retrying one must replay it, not fail the limit check."""
    await client.call_tool("transfer", pay(19_000, "near-limit-0001"))
    for i in range(6):
        await client.call_tool("transfer", pay(19_000, f"filler-payment-{i}"))
    retry = await client.call_tool("transfer", pay(19_000, "near-limit-0001"))
    assert retry.structured_content["status"] == "already_completed"


async def test_limits_survive_a_server_restart(ledger, store, mcp_client_for):
    async with mcp_client_for(ledger, policy=POLICY, store=store) as first:
        for i in range(7):
            await first.call_tool("transfer", pay(19_999, f"before-restart-{i}"))
    async with mcp_client_for(ledger, policy=POLICY, store=store) as restarted:
        error = tool_error(await restarted.call_tool("transfer", pay(19_999, "after-restart-01")))
    assert error["code"] == "daily_limit_exceeded"


async def test_agent_has_no_way_to_approve_itself(client):
    names = {t.name for t in (await client.list_tools()).tools}
    assert names == {"get_balance", "list_transactions", "get_spending_limits", "transfer"}
    assert not any("approv" in n for n in names)


async def test_spending_limits_tool(client):
    await client.call_tool("transfer", pay(5_000, "small-payment-2"))
    limits = (await client.call_tool("get_spending_limits", {})).structured_content
    assert limits["spent_last_24h"] == "50.00 USD"
    assert limits["remaining_today"] == "1,450.00 USD"
    assert limits["approval_required_from"] == "200.00 USD"
    assert limits["payee_allowlist_enabled"] is True
