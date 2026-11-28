"""Public receipt JSON and HTML receipt page."""

from __future__ import annotations

import sqlite3


def test_receipt_json_is_public(client, seed):
    response = client.get("/v1/public/receipts/r1")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    receipt = body["receipt"]
    assert receipt["id"] == "r1"
    assert receipt["payout_id"] == "pay1"
    assert receipt["txid"] == seed["txid"][1]
    assert receipt["memo_hash"] == seed["hash"][1]
    assert receipt["amount_in_usdc"] == "5000000"
    assert receipt["amount_out_cngn"] == "7000000000"
    assert receipt["payer"] == seed["payer"]
    assert receipt["recipient"] == seed["payee1"]
    assert receipt["payee_name"] == "Ada"
    assert receipt["rate_micro"] == 1_400_000_000
    assert receipt["slot"] == seed["slot"]
    assert len(receipt["legs"]) == 2
    assert receipt["legs"][0]["mint"] == seed["usdc_mint"]
    assert body["verify_url"] == "/r/r1"


def test_receipt_json_lookup_by_txid(client, seed):
    response = client.get(f"/v1/public/receipts/{seed['txid'][1]}")
    assert response.status_code == 200
    assert response.json()["receipt"]["id"] == "r1"


def test_receipt_json_not_found(client):
    response = client.get("/v1/public/receipts/nope")
    assert response.status_code == 404
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "NOT_FOUND"
    assert "nope" in body["message"]


def test_receipt_page_verified(client, seed, fake_chain):
    fake_chain.ok(
        seed["memo"][1],
        seed["hash"][1],
        legs=seed["legs"][1],
        slot=seed["slot"],
    )
    response = client.get("/r/r1")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    assert 'data-state="verified"' in html
    assert "7,000.00" in html
    assert "5.00" in html
    assert "1,400" in html
    assert seed["txid"][1] in html
    assert seed["usdc_mint"] in html
    assert seed["cngn_mint"] in html
    assert seed["hash"][1] in html
    assert "test funds" in html
    assert "explorer.solana.com/tx/" in html
    assert str(seed["slot"]) in html


def test_receipt_page_verified_calls_chain_with_stored_hash(client, seed, fake_chain):
    fake_chain.ok(seed["memo"][1], seed["hash"][1], legs=seed["legs"][1], slot=seed["slot"])
    client.get("/r/r1")
    assert fake_chain.calls == [
        {"txid": seed["txid"][1], "memo_hash": seed["hash"][1]}
    ]


def test_receipt_page_mismatch_when_chain_hash_differs(client, seed, fake_chain):
    fake_chain.ok(seed["memo"][1], "0" * 64, legs=seed["legs"][1], slot=seed["slot"])
    response = client.get("/r/r1")
    assert response.status_code == 200
    html = response.text
    assert 'data-state="mismatch"' in html
    assert 'data-state="verified"' not in html
    assert "memo hashes disagree" in html


def test_receipt_page_mismatch_when_stored_memo_was_changed(client, db, seed, fake_chain):
    conn = sqlite3.connect(db)
    conn.execute("UPDATE receipts SET memo = ? WHERE id = 'r1'", ('{"v":1,"usdc":"1"}',))
    conn.commit()
    conn.close()

    # The chain still has the real memo and hash.
    fake_chain.ok(seed["memo"][1], seed["hash"][1], legs=seed["legs"][1], slot=seed["slot"])
    response = client.get("/r/r1")
    assert response.status_code == 200
    html = response.text
    assert 'data-state="mismatch"' in html
    assert "the stored memo does not hash to the stored memo_hash" in html


def test_receipt_page_mismatch_when_chain_says_not_ok(client, seed, fake_chain):
    fake_chain.install(
        "ok",
        {
            "ok": False,
            "error": "memo not found in transaction",
            "memo": seed["memo"][1],
            "memo_hash": seed["hash"][1],
            "legs": seed["legs"][1],
            "slot": seed["slot"],
        },
    )
    response = client.get("/r/r1")
    assert response.status_code == 200
    assert 'data-state="mismatch"' in response.text
    assert "memo not found in transaction" in response.text


def test_receipt_page_mismatch_when_chain_legs_differ(client, seed, fake_chain):
    wrong_legs = [
        {
            "program": "spl-token",
            "info": {
                "mint": seed["usdc_mint"],
                "amount": "1",
                "decimals": 6,
            },
        }
    ]
    fake_chain.ok(seed["memo"][1], seed["hash"][1], legs=wrong_legs, slot=seed["slot"])
    response = client.get("/r/r1")
    assert response.status_code == 200
    html = response.text
    assert 'data-state="mismatch"' in html
    assert "transfer legs differ" in html


def test_receipt_page_chain_unavailable_is_not_verified(client, seed, fake_chain):
    fake_chain.unavailable("connection refused")
    response = client.get("/r/r1")
    assert response.status_code == 200
    html = response.text
    assert 'data-state="unavailable"' in html
    assert 'data-state="verified"' not in html
    assert "connection refused" in html
    # The stored amounts are still shown, clearly unverified.
    assert "7,000.00" in html
    assert "not chain-verified" in html


def test_receipt_page_chain_not_found(client, seed, fake_chain):
    fake_chain.not_found("the chain has no transaction with this txid")
    response = client.get("/r/r1")
    assert response.status_code == 200
    assert 'data-state="not-found"' in response.text


def test_receipt_page_chain_without_hash_is_not_verified(client, seed, fake_chain):
    fake_chain.install(
        "ok",
        {"ok": True, "legs": seed["legs"][1], "slot": seed["slot"]},
    )
    response = client.get("/r/r1")
    assert response.status_code == 200
    html = response.text
    assert 'data-state="mismatch"' in html
    assert "the chain did not return a memo hash" in html


def test_receipt_page_without_memo_is_not_verified(client, db, seed, fake_chain):
    conn = sqlite3.connect(db)
    conn.execute("UPDATE receipts SET memo = NULL, memo_hash = NULL WHERE id = 'r1'")
    conn.commit()
    conn.close()

    fake_chain.ok(seed["memo"][1], seed["hash"][1], legs=seed["legs"][1], slot=seed["slot"])
    response = client.get("/r/r1")
    assert response.status_code == 200
    html = response.text
    assert 'data-state="mismatch"' in html
    assert "no memo to hash" in html


def test_receipt_page_unknown_id_is_404(client):
    response = client.get("/r/does-not-exist")
    assert response.status_code == 404
    assert 'data-state="not-found"' in response.text


def test_receipt_page_escapes_memo(client, seed, fake_chain):
    fake_chain.ok(seed["memo"][3], seed["hash"][3], legs=[], slot=seed["slot"])
    response = client.get("/r/r3")
    assert response.status_code == 200
    html = response.text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_store_missing_returns_503(client, monkeypatch, tmp_path):
    monkeypatch.setenv("NR_DB", str(tmp_path / "absent.db"))
    page = client.get("/r/r1")
    assert page.status_code == 503
    assert "Cannot read" in page.text

    payload = client.get("/v1/public/receipts/r1")
    assert payload.status_code == 503
    assert payload.json()["code"] == "UNAVAILABLE"
