"""Storage behaviour: additive schema, consumption, binding, bot mirror."""

from __future__ import annotations

import sqlite3

from backend.link.store import LinkStore, clear_store_cache, get_store


def _table_names(path) -> set[str]:
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    finally:
        connection.close()
    return {str(row[0]) for row in rows}


def test_schema_is_additive_and_does_not_drop_other_tables(tmp_path):
    path = tmp_path / "shared.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE keep_me (id INTEGER PRIMARY KEY, value TEXT)")
    connection.execute("INSERT INTO keep_me (value) VALUES ('still here')")
    connection.commit()
    connection.close()

    store = LinkStore(path)
    try:
        tables = _table_names(path)
        assert {"link_codes", "wallet_links", "keep_me"} <= tables
        assert store.get_code("ABC234XY") is None
    finally:
        store.close()

    connection = sqlite3.connect(path)
    try:
        row = connection.execute("SELECT value FROM keep_me").fetchone()
    finally:
        connection.close()
    assert row == ("still here",)


def test_create_and_consume_code_is_single_use(store):
    store.create_code("ABC234XY", 42, 1_000)
    record = store.get_code("abc234xy")  # lookup is case-insensitive
    assert record is not None
    assert record.code == "ABC234XY"
    assert record.telegram_user_id == 42
    assert record.expires_at == 1_000
    assert record.used is False

    assert store.consume_code("ABC234XY", 500) is True
    assert store.get_code("ABC234XY").used_at == 500
    assert store.consume_code("ABC234XY", 500) is False


def test_consume_refuses_expired_or_unknown_codes(store):
    store.create_code("ABC234XY", 42, 1_000)
    assert store.consume_code("ABC234XY", 1_000) is False  # expires_at <= now
    assert store.consume_code("ZZZZZZZZ", 500) is False
    assert store.get_code("ABC234XY").used is False


def test_duplicate_code_raises_integrity_error(store):
    store.create_code("ABC234XY", 1, 1_000)
    try:
        store.create_code("ABC234XY", 2, 2_000)
    except sqlite3.IntegrityError:
        pass
    else:  # pragma: no cover - the insert must not silently succeed
        raise AssertionError("duplicate code was accepted")


def test_wallet_links_upsert_and_find(store):
    store.link_wallet(42, "wallet-one")
    assert store.wallet_for(42) == "wallet-one"
    assert store.find_by_wallet("wallet-one") == [42]

    store.link_wallet(42, "wallet-two")
    assert store.wallet_for(42) == "wallet-two"
    assert store.find_by_wallet("wallet-one") == []
    assert store.find_by_wallet("wallet-two") == [42]

    assert store.unlink_wallet(42) is True
    assert store.wallet_for(42) is None
    assert store.unlink_wallet(42) is False


def test_mirror_is_skipped_when_bot_table_is_absent(store):
    assert store.mirror_telegram_link(42, "wallet-one") is False
    assert "telegram_links" not in _table_names(store.path)
    assert store.telegram_wallet_for(42) is None


def test_mirror_updates_the_bot_table_when_it_exists(tmp_path):
    path = tmp_path / "bot.db"
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE telegram_links (
            telegram_user_id INTEGER PRIMARY KEY,
            payer_wallet     TEXT NOT NULL,
            created_at       TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "INSERT INTO telegram_links VALUES (42, 'old-wallet', '2025-01-01T00:00:00Z')"
    )
    connection.commit()
    connection.close()

    store = LinkStore(path)
    try:
        assert store.mirror_telegram_link(42, "new-wallet") is True
        assert store.telegram_wallet_for(42) == "new-wallet"
    finally:
        store.close()


def test_get_store_caches_by_path(tmp_path):
    path = tmp_path / "cached.db"
    first = get_store(path)
    second = get_store(path)
    assert first is second
    assert first.path == str(path)

    clear_store_cache()
    third = get_store(path)
    try:
        assert third is not first
    finally:
        clear_store_cache()
