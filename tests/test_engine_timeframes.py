"""Decisión #47: velas de 15 min, 30 min, 1 h y 1 día a la vez (reparto del escáner y carpetas por marco)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Bar, Instrument
from data.config import load_data_config
from data.ingest import build_source
from data.sources import YahooSource
from data.store import BarStore, MemoryBackend, PointInTimeReader
from engine.live import LiveAsset, check_store_timeframes, route_assets
from engine.realtime import RealtimeConfig, plan_lines
from engine.timeframes import (
    AnyFrameBackend,
    TimeframeRoutedBackend,
    frame_for_symbol,
    journal_reader,
    parse_timeframes,
    scanner_source_for,
    source_frame,
)

FRAMES = ("15m", "30m", "1h")
T0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)


def stock(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.STOCK)


def bars(instrument: Instrument, step: timedelta, n: int = 3) -> list[Bar]:
    return [
        Bar(instrument, T0 + i * step, T0 + i * step + timedelta(minutes=5), 10, 20, 9, 10 + i, 100) for i in range(n)
    ]


class Pick:
    def __init__(self, symbol: str) -> None:
        self.instrument = stock(symbol)
        self.reason = "volumen"


def test_frame_is_stable_and_spread() -> None:
    symbols = [f"S{i}" for i in range(300)]
    first = [frame_for_symbol(s, FRAMES) for s in symbols]
    assert first == [frame_for_symbol(s.lower(), FRAMES) for s in symbols]  # siempre el mismo
    counts = {f: first.count(f) for f in FRAMES}
    assert all(60 <= n <= 140 for n in counts.values())  # reparto parecido entre los tres


def test_scanner_source_for() -> None:
    aapl = stock("AAPL")
    assert scanner_source_for(aapl, "yahoo:1h", ()) == "yahoo:1h"
    assert scanner_source_for(aapl, "yahoo:1h", FRAMES) == f"yahoo:{frame_for_symbol('AAPL', FRAMES)}"
    assert scanner_source_for(aapl, "ibkr", FRAMES).startswith("ibkr:")
    assert scanner_source_for(aapl, "yahoo", FRAMES) == "yahoo"  # diaria: no se reparte
    assert scanner_source_for(aapl, "ccxt:kraken:1h", FRAMES) == "ccxt:kraken:1h"


def test_velas_de_1_dia_en_el_escaner() -> None:
    aapl = stock("AAPL")
    assert parse_timeframes(["1d"]) == ("1d",)
    assert scanner_source_for(aapl, "yahoo:1h", ("1d",)) == "yahoo:1d"
    assert scanner_source_for(aapl, "ibkr:1h", ("1d",)) == "yahoo:1d", "la fuente de IBKR no da velas diarias"
    four = (*FRAMES, "1d")
    symbols = [f"S{i}" for i in range(400)]
    counts = {f: sum(scanner_source_for(stock(s), "yahoo:1h", four) == f"yahoo:{f}" for s in symbols) for f in four}
    assert all(60 <= n <= 140 for n in counts.values()), counts
    source = build_source("yahoo:1d", load_data_config())
    assert isinstance(source, YahooSource) and source.session_timeframe is None  # la misma descarga diaria de siempre


def test_las_diarias_del_escaner_no_se_mezclan_con_la_raiz(tmp_path: Path) -> None:
    aapl = stock("AAPL")
    routes = TimeframeRoutedBackend(tmp_path)
    store = BarStore(routes)
    store.write(bars(aapl, timedelta(hours=1), n=5))  # hasta ayer iba en 1 h
    daily = [LiveAsset(aapl, "yahoo:1d")]
    route_assets(routes, daily, store, tmp_path)
    assert routes.frame_of(aapl) == "1d" and store.instruments() == []
    store.write(bars(aapl, timedelta(days=1), n=4))
    check_store_timeframes(daily, store, tmp_path)
    assert (tmp_path / "marco_1d").is_dir()
    assert AnyFrameBackend(tmp_path).load(aapl)[-1].timestamp == T0 + timedelta(days=3)  # la app ve las que opera
    routes.set_assets([LiveAsset(aapl, "yahoo")])  # un activo fijo diario sigue en la raíz, con su historia
    assert routes.frame_of(aapl) == ""


def test_source_frame() -> None:
    assert source_frame("yahoo:15m") == "15m"
    assert source_frame("yahoo:1d") == "1d"
    assert source_frame("ibkr") == "1h"
    assert source_frame("yahoo") is None
    assert source_frame("ccxt:kraken:15m") is None


def test_parse_timeframes_and_config() -> None:
    assert parse_timeframes(None) == ()
    assert parse_timeframes("15m, 1h") == ("15m", "1h")
    assert parse_timeframes(["15m", "30m", "1h"]) == FRAMES
    with pytest.raises(ValueError, match="no soportado"):
        parse_timeframes(["5m"])
    with pytest.raises(ValueError, match="repetidos"):
        parse_timeframes(["1h", "1h"])
    cfg = RealtimeConfig.from_dict({"enabled": True, "scanner_source": "yahoo:1h", "scanner_timeframes": list(FRAMES)})
    assert cfg.scanner_timeframes == FRAMES
    assert RealtimeConfig.from_dict({"enabled": True}).scanner_timeframes == ()


def test_plan_lines_gives_each_pick_its_frame_and_keeps_fixed() -> None:
    spy = Instrument("SPY", AssetClass.ETF)
    picks = [Pick(s) for s in ("AAPL", "MSFT", "NVDA", "TSLA", "AMD", "META")]
    plan = plan_lines(
        fixed=[(spy, "yahoo:1h")],
        held=[stock("XOM")],
        picks=picks,
        max_lines=100,
        scanner_source="yahoo:1h",
        scanner_timeframes=FRAMES,
    )
    source = {a.instrument.symbol: a.source for a in plan.assets}
    assert source["SPY"] == "yahoo:1h"
    assert source["XOM"] == f"yahoo:{frame_for_symbol('XOM', FRAMES)}"  # posición abierta: su marco fijo
    for pick in picks:
        assert source[pick.instrument.symbol] == f"yahoo:{frame_for_symbol(pick.instrument.symbol, FRAMES)}"
    assert len({source_frame(s) for s in source.values()}) > 1


def test_routed_backend_keeps_frames_apart() -> None:
    backends = {"": MemoryBackend(), "15m": MemoryBackend(), "30m": MemoryBackend()}
    routes = TimeframeRoutedBackend(Path("x"), backends=backends)
    aapl = stock("AAPL")
    store = BarStore(routes)
    store.write(bars(aapl, timedelta(hours=1)))  # ayer iba en 1 h: raíz
    routes.set_assets([LiveAsset(aapl, "yahoo:15m")])
    assert routes.frame_of(aapl) == "15m"
    assert store.instruments() == []  # sus velas de 1 h no cuentan como historia de 15 min
    store.write(bars(aapl, timedelta(minutes=15)))
    assert len(backends["15m"].load(aapl)) == 3
    assert backends[""].load(aapl)[1].timestamp - backends[""].load(aapl)[0].timestamp == timedelta(hours=1)
    assert store.instruments() == [aapl]
    routes.set_assets([LiveAsset(aapl, "yahoo:1h")])
    assert routes.frame_of(aapl) == "" and store.instruments() == [aapl]


def test_route_assets_restores_previous_on_mix(tmp_path: Path) -> None:
    routes = TimeframeRoutedBackend(tmp_path)
    store = BarStore(routes)
    aapl = stock("AAPL")
    store.write(bars(aapl, timedelta(hours=1)))  # la raíz ya tiene velas de 1 h
    previous = [LiveAsset(aapl, "yahoo:15m")]
    route_assets(routes, previous, store, tmp_path)  # 15 min va a su carpeta: no choca con la raíz
    store.write(bars(aapl, timedelta(minutes=15)))
    check_store_timeframes(previous, store, tmp_path)
    with pytest.raises(ValueError, match="mezclaría"):
        route_assets(routes, [LiveAsset(aapl, "yahoo")], store, tmp_path, previous=previous)  # diario sobre 1 h
    assert routes.frame_of(aapl) == "15m"


def test_any_frame_backend_reads_the_freshest_folder(tmp_path: Path) -> None:
    aapl = stock("AAPL")
    routes = TimeframeRoutedBackend(tmp_path)
    store = BarStore(routes)
    store.write(bars(aapl, timedelta(hours=1), n=2))  # viejo, en la raíz
    routes.set_assets([LiveAsset(aapl, "yahoo:30m")])
    store.write([b for b in bars(aapl, timedelta(minutes=30), n=6)][2:])
    reader = AnyFrameBackend(tmp_path)
    assert reader.instruments() == [aapl]
    loaded = reader.load(aapl)
    assert len(loaded) == 4 and loaded[-1].timestamp == T0 + 5 * timedelta(minutes=30)
    assert reader.last(aapl) == loaded[-1]
    assert reader.last(stock("MSFT")) is None
    with pytest.raises(PermissionError):
        reader.save(aapl, loaded)


def test_the_journal_reader_also_finds_what_left_the_list_of_the_day(tmp_path: Path) -> None:
    """El ML aprende de decisiones de días pasados: casi siempre de valores que hoy ya no están en la lista."""
    gone = stock("AAPL")
    routes = TimeframeRoutedBackend(tmp_path)
    store = BarStore(routes)
    routes.set_assets([LiveAsset(gone, "yahoo:15m")])
    store.write(bars(gone, timedelta(minutes=15)))
    routes.set_assets([LiveAsset(stock("MSFT"), "yahoo:15m")])  # la lista de hoy
    now = T0 + timedelta(hours=1)
    assert PointInTimeReader(store).latest(gone, as_of=now, count=10) == []
    reader = journal_reader(tmp_path)
    assert [b.close for b in reader.latest(gone, as_of=now, count=10)] == [10, 11, 12]
    assert len(reader.latest(gone, as_of=T0 + timedelta(minutes=20), count=10)) == 2  # y sin ver el futuro
    assert reader.latest(stock("MSFT"), as_of=now, count=10) == []
