import httpx
import pytest
from mcp import Client

from ledger_agent.guardrails import Guardrails, GuardrailStore, Policy
from ledger_agent.ledger_client import LedgerClient, RetryPolicy
from ledger_agent.server import build_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


# Generous limits so tests about other behaviour aren't blocked by guardrails.
PERMISSIVE = Policy(max_transfer_cents=10**9, daily_limit_cents=10**12, approval_threshold_cents=10**9)


@pytest.fixture
def sleeps():
    """Waits the client asked for. Tests record them instead of actually sleeping."""
    return []


@pytest.fixture
def fake_sleep(sleeps):
    async def _sleep(seconds: float) -> None:
        sleeps.append(seconds)
    return _sleep


@pytest.fixture
def mcp_client_for(tmp_path, fake_sleep):
    """Returns an async context manager: an MCP client connected in-process to a server over `fake`."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _connect(fake, policy: Policy = PERMISSIVE, store: GuardrailStore | None = None):
        store = store or GuardrailStore(tmp_path / "guardrails.db")
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler), base_url="http://ledger") as http:
            ledger = LedgerClient(http, retry=RetryPolicy(jitter=False), sleep=fake_sleep)
            async with Client(build_server(ledger, Guardrails(policy, store))) as client:
                yield client

    return _connect
