import pytest

from ledger_agent.testing import FakeLedger, tool_error

pytestmark = pytest.mark.anyio

ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
EURO = "33333333-3333-3333-3333-333333333333"


@pytest.fixture
def ledger():
    fake = FakeLedger()
    fake.add_account(ALICE, "alice", balance_cents=10_000)
    fake.add_account(BOB, "bob")
    fake.add_account(EURO, "euro", currency="EUR")
    return fake


@pytest.fixture
async def client(ledger, mcp_client_for):
    async with mcp_client_for(ledger) as c:
        yield c


def pay(amount=2_500, intent="rent-dec-2026-bob", src=ALICE, dst=BOB, currency="USD") -> dict:
    return {"intent_id": intent, "from_account_id": src, "to_account_id": dst,
            "amount_cents": amount, "currency": currency}


async def test_transfer_moves_money_and_returns_receipt(client, ledger):
    result = await client.call_tool("transfer", pay())
    receipt = result.structured_content
    assert not result.is_error
    assert receipt["status"] == "completed"
    assert receipt["amount"] == "25.00 USD"
    assert ledger.accounts[ALICE]["balance_cents"] == 7_500
    assert ledger.accounts[BOB]["balance_cents"] == 2_500


async def test_retrying_same_intent_pays_once(client, ledger):
    """The agent timed out and called again: same intent_id means the same payment."""
    first = (await client.call_tool("transfer", pay())).structured_content
    retry = (await client.call_tool("transfer", pay())).structured_content
    assert retry["status"] == "already_completed"
    assert retry["transfer_id"] == first["transfer_id"]
    assert ledger.accounts[ALICE]["balance_cents"] == 7_500


async def test_new_intent_is_a_new_payment(client, ledger):
    await client.call_tool("transfer", pay(intent="coffee-monday-0001"))
    await client.call_tool("transfer", pay(intent="coffee-tuesday-002"))
    assert ledger.accounts[ALICE]["balance_cents"] == 5_000


async def test_intent_reused_for_different_payment_is_rejected(client, ledger):
    await client.call_tool("transfer", pay(amount=1_000))
    error = tool_error(await client.call_tool("transfer", pay(amount=9_000)))
    assert error["code"] == "intent_id_reused"
    assert ledger.accounts[ALICE]["balance_cents"] == 9_000


async def test_insufficient_funds_is_not_retryable(client):
    error = tool_error(await client.call_tool("transfer", pay(amount=50_000)))
    assert error["code"] == "insufficient_funds"
    assert error["retryable"] is False
    assert "Do not retry" in error["hint"]


async def test_currency_mismatch(client):
    error = tool_error(await client.call_tool("transfer", pay(dst=EURO)))
    assert error["code"] == "currency_mismatch"


@pytest.mark.parametrize("bad_args", [
    pay(amount=10.5),                        # dollars instead of cents: rejected, never rounded
    pay(amount="2500"),                      # strings are not silently coerced
    pay(amount=0),
    pay(amount=-100),
    pay(amount=100_000_001),                 # above the sanity cap
    pay(currency="usd"),
    pay(intent="x"),                         # too short
    pay(intent="Rent Payment!"),             # invalid characters
    pay(src="alice"),                        # not a UUID
    {k: v for k, v in pay().items() if k != "intent_id"},
], ids=["float", "string", "zero", "negative", "too-large", "lowercase-currency", "short-intent",
        "bad-intent-chars", "non-uuid", "missing-intent"])
async def test_invalid_input_never_reaches_the_ledger(client, ledger, bad_args):
    result = await client.call_tool("transfer", bad_args)
    assert result.is_error
    assert ledger.transfer_posts == 0
    assert ledger.accounts[ALICE]["balance_cents"] == 10_000


async def test_same_source_and_destination_is_rejected(client, ledger):
    error = tool_error(await client.call_tool("transfer", pay(dst=ALICE)))
    assert error["code"] == "invalid_request"
    assert ledger.transfer_posts == 0


async def test_outage_is_retryable_and_retry_is_safe(client, ledger):
    ledger.fail_with = 503
    error = tool_error(await client.call_tool("transfer", pay()))
    assert error["code"] == "ledger_unavailable"
    assert error["retryable"] is True
    assert "SAME intent_id" in error["hint"]

    ledger.fail_with = None
    await client.call_tool("transfer", pay())
    await client.call_tool("transfer", pay())
    assert ledger.accounts[ALICE]["balance_cents"] == 7_500


async def test_transfer_tool_is_flagged_as_moving_money(client):
    tool = next(t for t in (await client.list_tools()).tools if t.name == "transfer")
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.idempotent_hint is True
