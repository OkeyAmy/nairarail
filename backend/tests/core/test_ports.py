"""The default ports fail closed when B2 is not importable."""

from __future__ import annotations

import pytest

from backend.config import Config
from backend.core.errors import NairaError
from backend.core.ports import LazyChainPort, LazyDeskPort


@pytest.fixture
def config(tmp_path) -> Config:
    return Config(db=str(tmp_path / "ports.db"))


def _missing(monkeypatch, name: str) -> None:
    def raiser(module_name, *args, **kwargs):
        if module_name == name:
            raise ModuleNotFoundError(f"No module named {name!r}")
        raise AssertionError(f"unexpected import: {module_name}")

    monkeypatch.setattr("backend.core.ports.importlib.import_module", raiser)


def test_desk_missing_is_typed_503(config, monkeypatch):
    _missing(monkeypatch, "backend.desk.service")
    port = LazyDeskPort(config)
    with pytest.raises(NairaError) as excinfo:
        port.state()
    assert excinfo.value.code == "CHAIN_UNAVAILABLE"
    assert excinfo.value.status == 503


def test_chain_missing_is_typed_503(config, monkeypatch):
    _missing(monkeypatch, "backend.chain.client")
    port = LazyChainPort(config)
    with pytest.raises(NairaError) as excinfo:
        port.health()
    assert excinfo.value.code == "CHAIN_UNAVAILABLE"
    assert excinfo.value.status == 503


def test_desk_quote_missing_is_typed_503(config, monkeypatch):
    _missing(monkeypatch, "backend.desk.service")
    port = LazyDeskPort(config)
    with pytest.raises(NairaError) as excinfo:
        port.quote(1_000_000)
    assert excinfo.value.code == "CHAIN_UNAVAILABLE"


def test_port_calls_are_not_attempted_when_missing(config, monkeypatch):
    calls: list[str] = []

    def raiser(module_name, *args, **kwargs):
        calls.append(module_name)
        raise ModuleNotFoundError(module_name)

    monkeypatch.setattr("backend.core.ports.importlib.import_module", raiser)
    with pytest.raises(NairaError):
        LazyDeskPort(config).build("p", "r", {})
    assert calls == ["backend.desk.service"]
