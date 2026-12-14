"""Tests del universo multiactivo (C26)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core.contracts import AssetClass
from scanner.multiasset import (
    MultiAssetError,
    approve,
    build_universe,
    load_approved,
    load_multiasset,
    revoke,
)

SESSIONS: dict[str, Any] = {"default": {}, "ARCA": {}, "BME": {}, "LSE": {}}
COSTS: dict[str, Any] = {"BME": {}, "LSE": {}}


def _raw(**groups: Any) -> dict[str, Any]:
    return {"locked_classes": ["crypto", "future", "forex"], "groups": groups}


def test_example_config_loads_and_nothing_operable_without_approval() -> None:
    uni = load_multiasset()
    watched = uni.watched()
    assert any(i.symbol == "TLT" for i in watched)
    assert any(i.symbol == "SAN" and i.exchange == "BME" and i.currency == "EUR" for i in watched)
    assert all(i.asset_class not in (AssetClass.CRYPTO, AssetClass.FUTURE, AssetClass.FOREX) for i in watched)
    assert {"crypto", "micro_futures", "forex"} <= set(uni.disabled_groups)
    entry = uni.entry("SAP")
    assert entry is not None and entry.yahoo == "SAP.DE" and entry.instrument.exchange == "XETRA"


def test_locked_class_cannot_be_enabled() -> None:
    raw = _raw(crypto={"enabled": True, "asset": "crypto", "exchange": "PAXOS", "symbols": ["BTC/USD"]})
    with pytest.raises(MultiAssetError, match="bloqueada"):
        build_universe(raw, sessions=SESSIONS, cost_exchanges=COSTS)


def test_non_usd_needs_costs_of_its_exchange() -> None:
    raw = _raw(
        eu={
            "enabled": True,
            "asset": "stock",
            "instruments": [{"symbol": "SAP", "exchange": "XETRA", "currency": "EUR"}],
        }
    )
    with pytest.raises(MultiAssetError, match="sesión"):
        build_universe(raw, sessions=SESSIONS, cost_exchanges=COSTS)
    with pytest.raises(MultiAssetError, match="costes"):
        build_universe(raw, sessions={**SESSIONS, "XETRA": {}}, cost_exchanges=COSTS)
    uni = build_universe(raw, sessions={**SESSIONS, "XETRA": {}}, cost_exchanges={"IBIS": {}})
    assert uni.watched()[0].exchange == "XETRA"


def test_ibkr_alias_is_canonical_and_duplicates_rejected() -> None:
    raw = _raw(
        eu={"enabled": True, "asset": "stock", "instruments": [{"symbol": "SAN", "exchange": "BM", "currency": "EUR"}]}
    )
    uni = build_universe(raw, sessions=SESSIONS, cost_exchanges=COSTS)
    assert uni.watched()[0].exchange == "BME"
    dup = _raw(
        a={"enabled": True, "asset": "etf", "exchange": "ARCA", "symbols": ["GLD"]},
        b={"enabled": True, "asset": "etf", "exchange": "ARCA", "symbols": ["GLD"]},
    )
    with pytest.raises(MultiAssetError, match="dos veces"):
        build_universe(dup, sessions=SESSIONS, cost_exchanges=COSTS)


def test_approval_gates_operable(tmp_path: Path) -> None:
    path = tmp_path / "ok.json"
    raw = _raw(b={"enabled": True, "asset": "etf", "exchange": "ARCA", "symbols": ["TLT", "IEF"]})
    raw["approved_path"] = str(path)
    uni = build_universe(raw, sessions=SESSIONS, cost_exchanges=COSTS)
    assert uni.operable() == [] and not uni.is_operable("TLT")
    with pytest.raises(MultiAssetError, match="motivo"):
        approve(path, "TLT", " ", datetime(2026, 12, 14, tzinfo=UTC))
    approve(path, "TLT", "walk-forward OK", datetime(2026, 12, 14, tzinfo=UTC))
    approve(path, "XYZ", "no está en el universo", datetime(2026, 12, 14, tzinfo=UTC))
    uni = build_universe(raw, sessions=SESSIONS, cost_exchanges=COSTS)
    assert [i.symbol for i in uni.operable()] == ["TLT"]
    assert uni.is_operable("TLT") and not uni.is_operable("XYZ")
    revoke(path, "TLT")
    assert load_approved(path) == frozenset({"XYZ"})


def test_bad_config_errors() -> None:
    with pytest.raises(MultiAssetError, match="clase"):
        build_universe(
            _raw(x={"enabled": True, "asset": "bono", "symbols": ["A"]}), sessions=SESSIONS, cost_exchanges=COSTS
        )
    with pytest.raises(MultiAssetError, match="no tiene activos"):
        build_universe(_raw(x={"enabled": True, "asset": "etf"}), sessions=SESSIONS, cost_exchanges=COSTS)
