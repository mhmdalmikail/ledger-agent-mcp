"""Chaos test: 100 payments while the ledger fails 40% of requests in every way we can simulate.

Plays the agent's part too: on a retryable error it calls transfer again with the same intent_id,
exactly as the error's hint tells it to. Every payment must land exactly once.
"""

import json
import random

import pytest

from ledger_agent.testing import FakeLedger

pytestmark = pytest.mark.anyio

ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
FAULTS = ["503", "502", "504", "429", "timeout", "connect_error", "lost_response"]


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_every_payment_lands_exactly_once_under_chaos(seed, mcp_client_for):
    rng = random.Random(seed)
    ledger = FakeLedger()
    ledger.add_account(ALICE, "alice", balance_cents=10_000_000)
    ledger.add_account(BOB, "bob")
    ledger.faults = [rng.choice(FAULTS) if rng.random() < 0.4 else "ok" for _ in range(5_000)]

    payments = {f"chaos-{seed}-{i:03d}": rng.randint(1, 50_000) for i in range(100)}
    agent_retries = 0
    async with mcp_client_for(ledger) as client:
        for intent, amount in payments.items():
            args = {"intent_id": intent, "from_account_id": ALICE, "to_account_id": BOB,
                    "amount_cents": amount, "currency": "USD"}
            for _ in range(10):
                result = await client.call_tool("transfer", args)
                if not result.is_error:
                    break
                text = result.content[0].text
                assert json.loads(text[text.index("{"):])["error"]["retryable"], text
                agent_retries += 1
            else:
                pytest.fail(f"{intent} never completed")

    total = sum(payments.values())
    assert ledger.accounts[BOB]["balance_cents"] == total
    assert ledger.accounts[ALICE]["balance_cents"] == 10_000_000 - total
    completed = [k for k, (_, status, _) in ledger.idempotency.items() if status == 201]
    assert len(completed) == 100
    assert ledger.transfer_posts > 100, "faults really happened"
