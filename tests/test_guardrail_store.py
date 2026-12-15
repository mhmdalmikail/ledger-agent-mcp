from ledger_agent.guardrails import DAY_SECONDS, GuardrailStore, Policy


def test_spend_is_counted_over_a_rolling_24h_window(tmp_path):
    store = GuardrailStore(tmp_path / "g.db")
    now = 1_000_000.0
    store.record_spend("old", 5_000, now=now - DAY_SECONDS - 1)
    store.record_spend("recent", 3_000, now=now - 60)
    store.record_spend("recent", 3_000, now=now)  # same intent recorded twice counts once
    assert store.spent_last_24h(now=now) == 3_000
    assert store.is_completed("old") and not store.is_completed("never")


def test_approval_lifecycle(tmp_path):
    store = GuardrailStore(tmp_path / "g.db")
    first = store.request_approval("big-payment-01", "fp", "a", "b", 50_000, "USD")
    again = store.request_approval("big-payment-01", "fp", "a", "b", 50_000, "USD")
    assert first.approval_id == again.approval_id, "asking twice doesn't create a second request"
    assert [a.intent_id for a in store.list_approvals()] == ["big-payment-01"]

    assert store.decide(first.approval_id, approve=True).status == "approved"
    assert store.decide(first.approval_id, approve=False) is None, "decisions are final"
    assert store.list_approvals() == []


def test_store_survives_restart(tmp_path):
    GuardrailStore(tmp_path / "g.db").record_spend("x", 100)
    assert GuardrailStore(tmp_path / "g.db").is_completed("x")


def test_policy_from_env(monkeypatch):
    monkeypatch.setenv("MAX_TRANSFER_CENTS", "123")
    monkeypatch.setenv("ALLOWED_PAYEES", " AAA , bbb ,")
    policy = Policy.from_env()
    assert policy.max_transfer_cents == 123
    assert policy.allowed_payees == {"aaa", "bbb"}
    assert policy.daily_limit_cents == Policy().daily_limit_cents
