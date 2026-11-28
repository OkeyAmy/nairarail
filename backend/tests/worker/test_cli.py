"""CLI: schedule management, ``--once`` output, and exit codes."""

from __future__ import annotations

import json
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace

import pytest

from backend.worker.__main__ import (
    EXIT_API_UNAVAILABLE,
    EXIT_OK,
    EXIT_RUNNER_ERROR,
    EXIT_USAGE,
    b58encode,
    main,
    payer_from_keypair,
    resolve_payer,
)
from backend.worker.models import Schedule, iso, utcnow
from backend.worker.state import WorkerState

from support import FakeBackend, rule


def run(argv, *, backend_factory=None):
    out, err = StringIO(), StringIO()
    code = main(argv, backend_factory=backend_factory, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def json_lines(stdout: str) -> list[dict]:
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("NR_WORKER_PAYER", "NR_PAYER", "NR_TEST_PAYER_KEYPAIR", "NR_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)


def test_add_list_and_remove_schedule(tmp_path):
    state_path = str(tmp_path / "state.json")

    code, out, _err = run(
        [
            "--add-schedule",
            "--state",
            state_path,
            "--payer",
            "payer_wallet",
            "--payee-id",
            "payee_1",
            "--amount-usdc",
            "0.1",
            "--cadence",
            "weekly",
            "--due-at",
            "now",
            "--id",
            "sch_demo",
        ]
    )
    assert code == EXIT_OK
    payload = json_lines(out)[0]
    assert payload["ok"] is True
    assert payload["schedule"]["amount_in_usdc"] == 100_000
    assert payload["schedule"]["payer"] == "payer_wallet"
    assert payload["schedule"]["active"] is True

    code, out, _err = run(["--list-schedules", "--state", state_path])
    assert code == EXIT_OK
    listing = json_lines(out)[0]
    assert listing["count"] == 1
    assert listing["schedules"][0]["id"] == "sch_demo"

    code, out, _err = run(["--remove-schedule", "sch_demo", "--state", state_path])
    assert code == EXIT_OK
    assert json_lines(out)[0]["removed"] == "sch_demo"

    code, out, _err = run(["--remove-schedule", "sch_demo", "--state", state_path])
    assert code == EXIT_RUNNER_ERROR
    assert json_lines(out)[0]["ok"] is False


def test_add_schedule_requires_an_amount(tmp_path):
    code, out, _err = run(
        [
            "--add-schedule",
            "--state",
            str(tmp_path / "state.json"),
            "--payer",
            "payer",
            "--payee-id",
            "payee_1",
        ]
    )
    assert code == EXIT_USAGE
    assert json_lines(out)[0]["code"] == "USAGE"


def test_add_schedule_rejects_more_than_six_decimals(tmp_path):
    code, out, _err = run(
        [
            "--add-schedule",
            "--state",
            str(tmp_path / "state.json"),
            "--payer",
            "payer",
            "--payee-id",
            "payee_1",
            "--amount-usdc",
            "0.0000001",
        ]
    )
    assert code == EXIT_USAGE
    assert "decimals" in json_lines(out)[0]["message"]


def test_once_builds_and_prints_one_json_summary(tmp_path):
    state_path = tmp_path / "state.json"
    state = WorkerState(state_path).load()
    state.upsert_schedule(
        Schedule(
            id="sch_1",
            payer="payer",
            payee_id="payee_1",
            amount_in_usdc=100_000,
            cadence="weekly",
            due_at=iso(utcnow() - timedelta(hours=1)),
        )
    )
    state.save()

    fake = FakeBackend(rules=[rule()], quote_expires_at=iso(utcnow() + timedelta(minutes=5)))

    code, out, _err = run(
        ["--once", "--state", str(state_path), "--payer", "payer"],
        backend_factory=lambda **_kwargs: fake,
    )

    assert code == EXIT_OK
    payload = json_lines(out)[0]
    assert payload["ok"] is True
    assert payload["counts"] == {"built": 1}
    assert payload["outcomes"][0]["payout_id"] == "pay_1"
    assert len(fake.created_payouts) == 1


def test_once_dry_run_builds_nothing(tmp_path):
    state_path = tmp_path / "state.json"
    state = WorkerState(state_path).load()
    state.upsert_schedule(
        Schedule(
            id="sch_1",
            payer="payer",
            payee_id="payee_1",
            amount_in_usdc=100_000,
            cadence="weekly",
            due_at=iso(utcnow() - timedelta(hours=1)),
        )
    )
    state.save()
    fake = FakeBackend(rules=[rule()], quote_expires_at=iso(utcnow() + timedelta(minutes=5)))

    code, out, _err = run(
        ["--once", "--dry-run", "--state", str(state_path), "--payer", "payer"],
        backend_factory=lambda **_kwargs: fake,
    )

    assert code == EXIT_OK
    assert json_lines(out)[0]["counts"] == {"planned": 1}
    assert fake.created_payouts == []


def test_once_reports_api_unavailable(tmp_path):
    state_path = tmp_path / "state.json"
    state = WorkerState(state_path).load()
    state.upsert_schedule(
        Schedule(
            id="sch_1",
            payer="payer",
            payee_id="payee_1",
            amount_in_usdc=100_000,
            cadence="weekly",
            due_at=iso(utcnow() - timedelta(hours=1)),
        )
    )
    state.save()

    def refused():
        raise ConnectionError("connection refused")

    stub = SimpleNamespace(api=SimpleNamespace(health=refused))

    code, out, _err = run(
        ["--once", "--state", str(state_path), "--payer", "payer"],
        backend_factory=lambda **_kwargs: stub,
    )

    assert code == EXIT_API_UNAVAILABLE
    payload = json_lines(out)[0]
    assert payload["code"] == "API_UNAVAILABLE"


def test_once_without_a_payer_or_schedule_is_a_usage_error(tmp_path):
    code, out, _err = run(["--once", "--state", str(tmp_path / "state.json")])
    assert code == EXIT_USAGE
    assert json_lines(out)[0]["code"] == "NO_PAYER"


def test_interval_floor_is_a_usage_error(tmp_path):
    code, out, _err = run(
        ["--interval", "1", "--state", str(tmp_path / "state.json"), "--payer", "payer"]
    )
    assert code == EXIT_USAGE
    assert "interval" in json_lines(out)[0]["message"]


def test_payer_from_a_64_byte_keypair(tmp_path):
    nacl = pytest.importorskip("nacl.signing")
    signing_key = nacl.SigningKey.generate()
    keypair = bytes(signing_key) + signing_key.verify_key.encode()
    path = tmp_path / "payer.json"
    path.write_text(json.dumps(list(keypair)))

    assert payer_from_keypair(path) == b58encode(signing_key.verify_key.encode())


def test_payer_from_a_32_byte_seed(tmp_path):
    nacl = pytest.importorskip("nacl.signing")
    signing_key = nacl.SigningKey.generate()
    path = tmp_path / "seed.json"
    path.write_text(json.dumps(list(bytes(signing_key))))

    assert payer_from_keypair(path) == b58encode(signing_key.verify_key.encode())


def test_resolve_payer_env(monkeypatch):
    monkeypatch.setenv("NR_WORKER_PAYER", "wallet_from_env")
    assert resolve_payer(None) == "wallet_from_env"
    assert resolve_payer("explicit") == "explicit"


def test_b58encode_zero_padding():
    assert b58encode(b"\x00" * 4) == "1111"
    assert b58encode(b"\x01") == "2"
