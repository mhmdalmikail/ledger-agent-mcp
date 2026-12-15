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
