import httpx
import pytest
from mcp import Client

from ledger_agent.ledger_client import LedgerClient
from ledger_agent.server import build_server, format_amount
from tests.fake_ledger import FakeLedger, tool_error

pytestmark = pytest.mark.anyio

ALICE = "11111111-1111-1111-1111-111111111111"
MISSING = "99999999-9999-9999-9999-999999999999"


@pytest.fixture
def ledger():
    fake = FakeLedger()
    fake.add_account(ALICE, "alice", balance_cents=123_456)
    for i in range(1, 31):
        fake.add_entry(ALICE, amount_cents=(-100 * i if i % 2 else 100 * i), transfer_id=f"t{i}")
    return fake


@pytest.fixture
async def client(ledger):
    http = httpx.AsyncClient(transport=httpx.MockTransport(ledger.handler), base_url="http://ledger")
    async with Client(build_server(LedgerClient(http))) as c:
        yield c
    await http.aclose()


async def test_tools_are_listed_as_read_only(client):
    tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"get_balance", "list_transactions"}
    assert all(t.annotations.read_only_hint for t in tools.values())


async def test_get_balance(client):
    result = await client.call_tool("get_balance", {"account_id": ALICE})
    assert not result.is_error
    assert result.structured_content["balance_cents"] == 123_456
    assert result.structured_content["balance"] == "1,234.56 USD"


async def test_list_transactions_newest_first_and_limited(client):
    result = await client.call_tool("list_transactions", {"account_id": ALICE, "limit": 5})
    data = result.structured_content
    assert [e["transfer_id"] for e in data["entries"]] == ["t30", "t29", "t28", "t27", "t26"]
    assert data["entries"][1]["direction"] == "out"
    assert data["total_entries"] == 30


async def test_unknown_account_returns_clean_error(client):
    result = await client.call_tool("get_balance", {"account_id": MISSING})
    assert result.is_error
    error = tool_error(result)
    assert error["code"] == "account_not_found"
    assert error["retryable"] is False
    assert "Never invent" in error["hint"]


async def test_invalid_input_is_rejected_before_calling_ledger(client, ledger):
    ledger.fail_with = 500  # would surface as an outage if the ledger were reached
    bad_id = await client.call_tool("get_balance", {"account_id": "not-a-uuid"})
    bad_limit = await client.call_tool("list_transactions", {"account_id": ALICE, "limit": 1000})
    assert bad_id.is_error and bad_limit.is_error
    assert "ledger_unavailable" not in bad_id.content[0].text


async def test_ledger_outage_is_reported(client, ledger):
    ledger.fail_with = 503
    result = await client.call_tool("get_balance", {"account_id": ALICE})
    error = tool_error(result)
    assert error["code"] == "ledger_unavailable"
    assert error["retryable"] is True


async def test_pagination_reads_every_page(ledger):
    http = httpx.AsyncClient(transport=httpx.MockTransport(ledger.handler), base_url="http://ledger")
    entries = await LedgerClient(http).list_entries(ALICE, limit=7)
    assert len(entries) == 30


@pytest.mark.parametrize("cents,expected", [(0, "0.00 USD"), (5, "0.05 USD"), (-1050, "-10.50 USD"),
                                            (123456789, "1,234,567.89 USD")])
def test_format_amount(cents, expected):
    assert format_amount(cents, "USD") == expected
