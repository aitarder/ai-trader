"""S24: el motor de paper decidiendo durante toda la sesión con velas de 1 h (sin red: cliente IBKR falso)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from core.config import load_config
from core.contracts import AssetClass, Bar, Instrument
from data.config import load_data_config
from data.store import BarStore, MemoryBackend
from engine.journal import MemoryJournal
from engine.live import (
    LiveAsset,
    LiveConfig,
    build_session,
    check_store_timeframes,
    source_timeframe,
    stored_spacing,
)
from engine.runner import EngineConfig
from tests.helpers_engine import random_walk
from tests.helpers_execution import FakeIbkrClient, make_settings

SPY = Instrument("SPY", AssetClass.ETF)
MARGIN = timedelta(minutes=5)


def hourly_bars(instrument: Instrument, n: int, first_day: date = date(2024, 1, 2)) -> list[Bar]:
    """``n`` velas de 1 h de la sesión de NY (09:30... 15:30-16:00), con ``available_at`` = cierre + margen."""
    session = load_data_config().sessions.close_for(instrument)
    closes = random_walk(n, seed=11, drift=0.0004, vol=0.004)
    out: list[Bar] = []
    day = first_day
    prev = closes[0]
    while len(out) < n:
        for _, close_at in session.hour_bars(day):
            if len(out) == n:
                break
            c = closes[len(out)]
            out.append(
                Bar(instrument, close_at, close_at + MARGIN, prev, max(prev, c) * 1.001, min(prev, c) * 0.999, c, 1e5)
            )
            prev = c
        day += timedelta(days=1)
    return out


def daily_bars(instrument: Instrument, n: int) -> list[Bar]:
    start = datetime(2024, 1, 2, 21, tzinfo=UTC)
    closes = random_walk(n, seed=3)
    return [
        Bar(instrument, start + timedelta(days=i), start + timedelta(days=i, hours=1), c, c, c, c, 1e5)
        for i, c in enumerate(closes)
    ]


def test_marco_temporal_de_cada_fuente() -> None:
    assert source_timeframe("yahoo") == timedelta(days=1)
    assert source_timeframe("yahoo:1h") == timedelta(hours=1)
    assert source_timeframe("ibkr:1h") == timedelta(hours=1)
    assert source_timeframe("ccxt:kraken") == timedelta(days=1)
    assert source_timeframe("ccxt:kraken:1h") == timedelta(hours=1)
    assert source_timeframe("ccxt:binance:15m") == timedelta(minutes=15)
    assert source_timeframe("csv:/tmp/x.csv") is None


def test_config_de_ejemplo_opera_en_1_dia_con_almacen_propio() -> None:
    """Decisión #56: la lista fija y los valores del escáner deciden una vez al día."""
    cfg = LiveConfig.from_dict(load_config("live"))
    assert all(source_timeframe(a.source) == timedelta(days=1) for a in cfg.assets)
    assert cfg.source_of(Instrument("AAPL", AssetClass.STOCK)) == "yahoo:1d"
    assert cfg.store_path is not None and cfg.store_path != load_data_config().store_path
    assert len(cfg.universe) >= 10  # variedad de mercados: bolsa, bonos, oro y sectores


def test_universo_de_ejemplo_es_operable_en_ibkr() -> None:
    from engine.live import check_tradable

    check_tradable(LiveConfig.from_dict(load_config("live")).universe, make_settings(Path("/tmp")))


def test_store_path_es_opcional() -> None:
    entry = {"symbol": "SPY", "asset_class": "etf", "source": "yahoo"}
    assert LiveConfig.from_dict({"universe": [entry]}).store_path is None
    assert LiveConfig.from_dict({"universe": [entry], "store_path": "x/y"}).store_path == Path("x/y")


def test_no_mezcla_velas_diarias_y_de_1h_en_el_mismo_almacen() -> None:
    store = BarStore(MemoryBackend())
    store.write(daily_bars(SPY, 40))
    assert stored_spacing(daily_bars(SPY, 5)) == timedelta(days=1)
    with pytest.raises(ValueError, match="mezclaría marcos temporales.*SPY.*diarias.*yahoo:1h"):
        check_store_timeframes([LiveAsset(SPY, "yahoo:1h")], store, "data_store/bars")
    check_store_timeframes([LiveAsset(SPY, "yahoo")], store, "data_store/bars")  # mismo marco: bien

    hourly = BarStore(MemoryBackend())
    hourly.write(hourly_bars(SPY, 40))
    check_store_timeframes([LiveAsset(SPY, "yahoo:1h")], hourly, "data_store/bars_1h")
    with pytest.raises(ValueError, match="de 1 h"):
        check_store_timeframes([LiveAsset(SPY, "yahoo")], hourly, "data_store/bars_1h")
    check_store_timeframes([LiveAsset(SPY, "yahoo:1h")], BarStore(MemoryBackend()), "vacío")  # almacén vacío: bien


def test_decide_cada_hora_durante_la_sesion(tmp_path: Path) -> None:
    bars = hourly_bars(SPY, 420)
    store = BarStore(MemoryBackend())
    store.write(bars)
    client = FakeIbkrClient()
    client.prices["STK:SPY:USD:SMART"] = bars[-1].close
    journal = MemoryJournal()
    session = build_session(
        client=client,
        config=LiveConfig(assets=(LiveAsset(SPY, "yahoo:1h"),), refresh_data=False, lock_path=tmp_path / "l.lock"),
        store=store,
        data_config=load_data_config(),
        journal=journal,
        settings=make_settings(tmp_path),
        engine_config=EngineConfig(lookback_bars=300, state_path=tmp_path / "state.json"),
        capital=10_000.0,
    )
    last_day = bars[-1].timestamp.date()
    today = [b for b in bars if b.timestamp.date() == last_day]
    assert len(today) >= 3
    evaluated: list[datetime] = []
    for bar in today:
        session.run_once(bar.available_at + timedelta(minutes=1))
        evaluated.append(session.engine._state.last_seen[SPY])
    # Cada vela de 1 h de la sesión se evalúa en cuanto está disponible (no una vez al día) y ninguna es "tardía".
    assert evaluated == [b.timestamp for b in today]
    assert not [n for n in journal.notes if "tarde" in n.message]
