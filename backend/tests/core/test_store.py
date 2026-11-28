"""SQLite repositories: CRUD, transitions, rules, nonces, tokens, metrics."""

from __future__ import annotations

import time

import pytest

from backend.core.models import (
    Payout,
    PayoutStatus,
    Quote,
    Receipt,
    cngn_for_usdc,
    min_out_for,
    new_id,
    spread_fee_usdc,
)
from backend.core.store import Store

RATE = 1_400_000_000


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "store.db")
    yield instance
    instance.close()


def _quote(store: Store, payer: str, payee_id: str, amount: int = 5_000_000) -> Quote:
    return store.quotes.create(
        Quote(
            id=new_id("qt"),
            payer=payer,
            payee_id=payee_id,
            amount_in_usdc=amount,
            rate_micro=RATE,
            amount_out_cngn=cngn_for_usdc(amount, RATE),
            min_out_cngn=min_out_for(cngn_for_usdc(amount, RATE), 9950),
            fee_usdc=spread_fee_usdc(amount, 200),
            spread_bps=200,
            expires_at=int(time.time()) + 45,
            desk="desk",
        )
    )


def test_payee_crud(store: Store):
    payee = store.payees.create(
        payer="payer-a", name="Ada", wallet="wallet-1", allowlisted=True
    )
    assert payee.id.startswith("payee_")
    assert store.payees.get(payee.id).name == "Ada"
    assert store.payees.get_for_payer(payee.id, "payer-a").id == payee.id
    assert store.payees.get_for_payer(payee.id, "payer-b") is None
    assert [row.id for row in store.payees.list("payer-a")] == [payee.id]
    assert store.payees.list("payer-b") == []
    assert store.payees.find_by_wallet("payer-a", "wallet-1").id == payee.id
    assert store.payees.find_by_wallet("payer-b", "wallet-1") is None

    updated = store.payees.update(
        payee.id, "payer-a", name="Ada Lovelace", allowlisted=False
    )
    assert updated.name == "Ada Lovelace"
    assert updated.allowlisted is False
    # Another payer cannot update it.
    assert store.payees.update(payee.id, "payer-b", name="Hijack") is None

    assert store.payees.delete(payee.id, "payer-b") is False
    assert store.payees.delete(payee.id, "payer-a") is True
    assert store.payees.get(payee.id) is None


def test_quote_repository(store: Store):
    payee = store.payees.create(payer="p", name="Ada", wallet="w")
    quote = _quote(store, "p", payee.id)

    loaded = store.quotes.get(quote.id)
    assert loaded.amount_out_cngn == 7_000_000_000
    assert loaded.min_out_cngn == 6_965_000_000
    assert loaded.status == "live"
    assert store.quotes.get_for_payer(quote.id, "other") is None
    assert [row.id for row in store.quotes.list("p")] == [quote.id]

    store.quotes.set_status(quote.id, "used")
    assert store.quotes.get(quote.id).status == "used"

    store.quotes.set_expires_at(quote.id, 1)
    assert store.quotes.get(quote.id).expires_at == 1


def test_expire_due_only_touches_live_quotes(store: Store):
    payee = store.payees.create(payer="p", name="Ada", wallet="w")
    live = _quote(store, "p", payee.id)
    store.quotes.set_expires_at(live.id, 100)
    used = _quote(store, "p", payee.id)
    store.quotes.set_status(used.id, "used")
    store.quotes.set_expires_at(used.id, 100)

    assert store.quotes.expire_due(200) == 1
    assert store.quotes.get(live.id).status == "expired"
    assert store.quotes.get(used.id).status == "used"


def test_payout_lifecycle_and_transitions(store: Store):
    payee = store.payees.create(payer="p", name="Ada", wallet="w")
    quote = _quote(store, "p", payee.id)
    payout = store.payouts.create(
        Payout(
            id=new_id("po"),
            quote_id=quote.id,
            payer="p",
            payee_id=payee.id,
            amount_in_usdc=quote.amount_in_usdc,
            amount_out_cngn=quote.amount_out_cngn,
            status=PayoutStatus.QUOTED,
        )
    )
    assert payout.status == "quoted"

    built = store.payouts.transition(
        payout.id, PayoutStatus.BUILT, unsigned_tx="unsigned"
    )
    assert built.status == "built"
    assert built.unsigned_tx == "unsigned"

    submitted = store.payouts.transition(payout.id, PayoutStatus.SUBMITTED, txid="tx1")
    assert submitted.txid == "tx1"

    settled = store.payouts.transition(
        payout.id, PayoutStatus.SETTLED, receipt_id="rc_1"
    )
    assert settled.status == "settled"

    with pytest.raises(ValueError):
        store.payouts.transition(payout.id, PayoutStatus.BUILT)

    with pytest.raises(KeyError):
        store.payouts.transition("po_missing", PayoutStatus.BUILT)


def test_weekly_spend_counts_money_moved_only(store: Store):
    payee = store.payees.create(payer="p", name="Ada", wallet="w")
    statuses = ["built", "settled", "held", "failed", "unknown"]
    total = 0
    for index, status in enumerate(statuses):
        quote = _quote(store, "p", payee.id, amount=1_000_000)
        payout = store.payouts.create(
            Payout(
                id=new_id("po"),
                quote_id=quote.id,
                payer="p",
                payee_id=payee.id,
                amount_in_usdc=1_000_000,
                amount_out_cngn=quote.amount_out_cngn,
                status=PayoutStatus.QUOTED,
            )
        )
        if status == "built":
            store.payouts.transition(payout.id, "built")
            total += 1_000_000
        elif status == "settled":
            store.payouts.transition(payout.id, "built")
            store.payouts.transition(payout.id, "submitted")
            store.payouts.transition(payout.id, "settled")
            total += 1_000_000
        elif status == "unknown":
            store.payouts.transition(payout.id, "built")
            store.payouts.transition(payout.id, "unknown")
            total += 1_000_000
        elif status == "held":
            store.payouts.transition(payout.id, "held")
        elif status == "failed":
            store.payouts.transition(payout.id, "failed")

    since = "2000-01-01T00:00:00+00:00"
    assert store.payouts.weekly_spend("p", since_iso=since) == total
    assert store.payouts.weekly_spend("other", since_iso=since) == 0


def test_weekly_spend_releases_an_unsigned_build_after_the_ttl(store: Store):
    payee = store.payees.create(payer="p", name="Ada", wallet="w")
    quote = _quote(store, "p", payee.id, amount=1_000_000)
    built = store.payouts.create(
        Payout(
            id=new_id("po"),
            quote_id=quote.id,
            payer="p",
            payee_id=payee.id,
            amount_in_usdc=1_000_000,
            amount_out_cngn=quote.amount_out_cngn,
            status=PayoutStatus.BUILT,
        )
    )
    since = "2000-01-01T00:00:00+00:00"
    assert store.payouts.weekly_spend("p", since_iso=since) == 1_000_000

    # An abandoned unsigned build stops reserving the cap once it is stale.
    with store._lock:
        store._conn.execute(
            "UPDATE payouts SET created_at = ? WHERE id = ?",
            ("2000-01-02T00:00:00+00:00", built.id),
        )
        store._conn.commit()
    assert store.payouts.weekly_spend("p", since_iso=since) == 0


def test_payout_listing_and_aggregates(store: Store):
    payee = store.payees.create(payer="p", name="Ada", wallet="w")
    quote = _quote(store, "p", payee.id)
    payout = store.payouts.create(
        Payout(
            id=new_id("po"),
            quote_id=quote.id,
            payer="p",
            payee_id=payee.id,
            amount_in_usdc=quote.amount_in_usdc,
            amount_out_cngn=quote.amount_out_cngn,
            status=PayoutStatus.QUOTED,
        )
    )
    store.payouts.transition(payout.id, "built")
    store.payouts.transition(payout.id, "submitted")
    store.payouts.transition(payout.id, "settled")

    assert store.payouts.count("settled") == 1
    assert store.payouts.sum_settled() == (5_000_000, 7_000_000_000)
    assert store.payouts.list("p")[0].id == payout.id
    assert store.payouts.list("other") == []
    assert store.payouts.get_by_quote(quote.id).id == payout.id


def test_receipt_roundtrip(store: Store):
    receipt = store.receipts.create(
        Receipt(
            id=new_id("rc"),
            payout_id="po_1",
            txid="tx_1",
            memo_hash="abc",
            memo='{"a":1}',
            legs=[{"asset": "USDC", "amount": 5_000_000}],
            slot=42,
            verified=True,
        )
    )
    loaded = store.receipts.get(receipt.id)
    assert loaded.memo == '{"a":1}'
    assert loaded.legs == [{"asset": "USDC", "amount": 5_000_000}]
    assert loaded.verified is True
    assert store.receipts.get_by_payout("po_1").id == receipt.id


def test_rule_versions_and_json_fields(store: Store):
    payee = store.payees.create(payer="p", name="Ada", wallet="w")
    first = store.rules.create(
        payer="p",
        per_payout_cap_usdc=5_000_000,
        weekly_cap_usdc=20_000_000,
        min_rate_micro=1_390_000_000,
        payee_allowlist=[payee.id],
        signature="sig-1",
    )
    assert first.version == 1
    assert first.payee_allowlist == [payee.id]
    assert store.rules.latest("p").id == first.id

    second = store.rules.create(
        payer="p",
        per_payout_cap_usdc=2_000_000,
        weekly_cap_usdc=10_000_000,
        approval_threshold_usdc=1_000_000,
    )
    assert second.version == 2
    assert store.rules.latest("p").id == second.id
    listed = store.rules.list("p")
    assert [row.version for row in listed] == [2, 1]
    assert store.rules.get(first.id).active is False
    assert store.rules.deactivate("p") == 1
    assert store.rules.latest("p") is None


def test_nonce_and_token_repositories(store: Store):
    store.nonces.create(
        nonce="n1", wallet="w", message="m", expires_at=int(time.time()) + 60
    )
    loaded = store.nonces.get("n1")
    assert loaded["message"] == "m"
    assert loaded["used"] is False
    assert store.nonces.consume("n1", "other", int(time.time())) is False
    assert store.nonces.consume("n1", "w", int(time.time())) is True
    assert store.nonces.consume("n1", "w", int(time.time())) is False
    assert store.nonces.get("n1")["used"] is True

    now = int(time.time())
    store.tokens.create(token_hash="hash", payer="w", expires_at=now + 60)
    assert store.tokens.get("hash", now) == "w"
    assert store.tokens.get("hash", now + 120) is None
    assert store.tokens.revoke("hash") is True
    assert store.tokens.revoke("hash") is False


def test_nonce_and_token_purge(store: Store):
    now = int(time.time())
    store.nonces.create(nonce="old", wallet="w", message="m", expires_at=now - 1)
    store.tokens.create(token_hash="old", payer="w", expires_at=now - 1)
    assert store.nonces.purge(now) == 1
    assert store.tokens.purge(now) == 1


def test_metrics_counters(store: Store):
    store.metrics.incr("payments")
    store.metrics.incr("payments", 4)
    store.metrics.incr("volume", 1_000_000)
    assert store.metrics.get("payments") == 5
    assert store.metrics.get("missing", 7) == 7
    assert store.metrics.all()["volume"] == 1_000_000


def test_data_survives_reopen(tmp_path):
    path = tmp_path / "persist.db"
    first = Store(path)
    payee = first.payees.create(payer="p", name="Ada", wallet="w")
    first.metrics.incr("x", 3)
    first.close()

    second = Store(path)
    try:
        assert second.payees.get(payee.id).name == "Ada"
        assert second.metrics.get("x") == 3
    finally:
        second.close()
