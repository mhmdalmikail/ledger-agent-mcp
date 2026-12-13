import httpx
import pytest
from mcp import Client

from ledger_agent.ledger_client import LedgerClient
from ledger_agent.server import build_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def mcp_client_for():
    """Returns an async context manager: an MCP client connected in-process to a server over `fake`."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _connect(fake):
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler), base_url="http://ledger") as http:
            async with Client(build_server(LedgerClient(http))) as client:
                yield client

    return _connect
