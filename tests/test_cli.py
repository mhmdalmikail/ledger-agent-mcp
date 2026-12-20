import pytest

from ledger_agent.cli import main
from ledger_agent.guardrails import GuardrailStore


def test_list_approve_and_deny(tmp_path, monkeypatch, capsys):
    db = tmp_path / "g.db"
    monkeypatch.setenv("GUARDRAIL_DB", str(db))
    store = GuardrailStore(db)
    first = store.request_approval("invoice-0001-big", "fp1", "a", "b", 50_000, "USD")
    second = store.request_approval("invoice-0002-big", "fp2", "a", "b", 75_000, "USD")

    assert main(["approvals"]) == 0
    listing = capsys.readouterr().out
    assert first.approval_id in listing and "500.00 USD" in listing and "750.00 USD" in listing

    assert main(["approve", first.approval_id]) == 0
    assert main(["deny", second.approval_id]) == 0
    assert store.get_approval("invoice-0001-big").status == "approved"
    assert store.get_approval("invoice-0002-big").status == "denied"

    capsys.readouterr()
    main(["approvals"])
    assert "No transfers are waiting" in capsys.readouterr().out


def test_unknown_or_already_decided_id_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GUARDRAIL_DB", str(tmp_path / "g.db"))
    assert main(["approve", "apr_missing"]) == 1
    assert "No pending request" in capsys.readouterr().err


@pytest.mark.anyio
async def test_chat_runs_tasks_and_prints_progress(capsys, mcp_client_for):
    from ledger_agent.cli import run_chat
    from tests.fake_ledger import FakeLedger
    from tests.scripted_model import ScriptedModel, say, use

    alice, bob = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    ledger = FakeLedger()
    ledger.add_account(alice, "alice", balance_cents=10_000)
    ledger.add_account(bob, "bob")
    model = ScriptedModel(
        use("transfer", intent_id="lunch-bob-0001", from_account_id=alice, to_account_id=bob,
            amount_cents=2_500, currency="USD"),
        say("Paid Bob 25.00 USD."),
        use("transfer", intent_id="too-much-00001", from_account_id=alice, to_account_id=bob,
            amount_cents=99_999, currency="USD"),
        say("Not enough money."),
    )
    results = await run_chat(["pay bob 25", "pay bob 999.99"], model, "system",
                             connect=lambda: mcp_client_for(ledger))
    out = capsys.readouterr().out
    assert [r.succeeded for r in results] == [True, True]
    assert "→ transfer(" in out and "✓ ok" in out and "✗ insufficient_funds" in out
    assert "Paid Bob 25.00 USD." in out and "2 turns · 1 tool calls" in out


def test_chat_without_api_key_explains(monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["chat", "pay bob"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
