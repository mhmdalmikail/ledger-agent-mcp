import httpx
import pytest
from mcp import Client

from ledger_agent.guardrails import Guardrails, GuardrailStore, Policy
from ledger_agent.ledger_client import LedgerClient
from ledger_agent.server import build_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


# Generous limits so tests about other behaviour aren't blocked by guardrails.
PERMISSIVE = Policy(max_transfer_cents=10**9, daily_limit_cents=10**12, approval_threshold_cents=10**9)


@pytest.fixture
def mcp_client_for(tmp_path):
    """Returns an async context manager: an MCP client connected in-process to a server over `fake`."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _connect(fake, policy: Policy = PERMISSIVE, store: GuardrailStore | None = None):
        store = store or GuardrailStore(tmp_path / "guardrails.db")
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler), base_url="http://ledger") as http:
            async with Client(build_server(LedgerClient(http), Guardrails(policy, store))) as client:
                yield client

    return _connect
