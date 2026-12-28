"""Motor más rápido: velas en memoria, solo descargar lo que puede tener vela nueva, Yahoo en paralelo y ritmo fijo."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from core.contracts import AssetClass, Bar, Instrument
from data.config import DataConfig, load_data_config
from data.models import RawBar
from data.store import BarStore, MemoryBackend, ParquetBackend, PointInTimeReader
from engine.live import LiveAsset, bar_due, last_daily_close, next_step_pause, refresh_bars

T0 = datetime(2024, 3, 4, 15, 30, tzinfo=UTC)  # lunes, 10:30 en Nueva York (cierre de la primera vela de 1 h)


def stock(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.STOCK)


def bar(instrument: Instrument, ts: datetime, close: float = 100.0) -> Bar:
    return Bar(instrument, ts, ts + timedelta(minutes=5), close, close + 1, close - 1, close, 1_000)


# --- velas en memoria ----------------------------------------------------------------------------------------------


def test_parquet_lee_de_memoria_y_nota_si_otro_proceso_cambia_el_archivo(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    aapl = stock("AAPL")
    backend = ParquetBackend(tmp_path)
    BarStore(backend).write([bar(aapl, T0)])
    reads: list[Path] = []
    original = backend._read

    def counting(path: Path, instrument: Instrument, only: Literal["first", "last"] | None = None) -> list[Bar]:
        reads.append(path)
        return original(path, instrument, only)

    backend._read = counting  # type: ignore[method-assign]
    for _ in range(50):
        assert backend.load(aapl) == [bar(aapl, T0)]
    assert reads == [], "lo recién guardado ya está en memoria: no se relee el archivo"
    # Otro proceso (p. ej. la app) reescribe el archivo: se nota por la fecha y el tamaño y se relee.
    other = ParquetBackend(tmp_path, cache_bars=0)
    BarStore(other).write([bar(aapl, T0 + timedelta(hours=1))])
    stamp = time.time() + 5  # por si el sistema de archivos guarda la hora con poca precisión
    for file in (tmp_path / "stock").glob("*.parquet"):
        os.utime(file, (stamp, stamp))
    assert [b.timestamp for b in backend.load(aapl)] == [T0, T0 + timedelta(hours=1)]
    assert len(reads) == 1


def test_lo_devuelto_se_puede_modificar_sin_estropear_la_memoria(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    aapl = stock("AAPL")
    backend = ParquetBackend(tmp_path)
    BarStore(backend).write([bar(aapl, T0)])
    backend.load(aapl).clear()
    assert backend.load(aapl) == [bar(aapl, T0)]


def test_tope_de_memoria_olvida_lo_menos_usado(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    backend = ParquetBackend(tmp_path, cache_bars=2)
    store = BarStore(backend)
    for symbol in ("A", "B", "C"):
        store.write([bar(stock(symbol), T0)])
    assert backend._cached <= 2
    assert backend.load(stock("A")) == [bar(stock("A"), T0)], "lo olvidado se vuelve a leer del disco"


def test_lector_recuerda_el_paso_y_ve_las_escrituras_nuevas() -> None:
    aapl = stock("AAPL")
    store = BarStore(MemoryBackend())
    store.write([bar(aapl, T0)])
    reader = PointInTimeReader(store)
    now = T0 + timedelta(hours=2)
    assert len(reader.latest(aapl, as_of=now, count=10)) == 1
    store.write([bar(aapl, T0 + timedelta(hours=1))])
    assert len(reader.latest(aapl, as_of=now, count=10)) == 2, "tras escribir no se usa lo recordado"
    assert len(reader.latest(aapl, as_of=T0 + timedelta(minutes=5), count=10)) == 1, "otro ahora, otra respuesta"


# --- qué descargar ---------------------------------------------------------------------------------------------------


def test_solo_se_descarga_si_puede_haber_vela_nueva() -> None:
    last = T0
    assert bar_due(None, timedelta(minutes=15), T0)
    assert bar_due(last, None, T0)
    assert not bar_due(last, timedelta(minutes=15), last + timedelta(minutes=14))
    assert bar_due(last, timedelta(minutes=15), last + timedelta(minutes=15))
    # 1 h: se mira cada media hora (la última vela de la sesión de EE. UU. dura 30 min).
    assert not bar_due(last, timedelta(hours=1), last + timedelta(minutes=29))
    assert bar_due(last, timedelta(hours=1), last + timedelta(minutes=30))
    assert not bar_due(last, timedelta(days=1), last + timedelta(hours=23))


def test_la_vela_diaria_se_pide_solo_tras_cada_cierre() -> None:
    cfg = load_data_config()
    aapl = stock("AAPL")

    def close(day: int, month: int = 3) -> datetime:
        return cfg.sessions.close_for(aapl).close_utc(date(2024, month, day))

    def due(last: datetime, now: datetime) -> bool:
        return bar_due(last, timedelta(days=1), now, last_daily_close(aapl, now, cfg))

    friday, monday, ready = close(1), close(4), cfg.delay_for(AssetClass.STOCK)
    assert not due(friday, monday - timedelta(hours=6)), "el lunes por la mañana no hay vela nueva: es la del viernes"
    assert not due(friday, monday + ready - timedelta(minutes=1)), "aún no es definitiva"
    assert due(friday, monday + ready)
    assert not due(monday, monday + ready + timedelta(hours=12))
    assert due(friday, close(5) - timedelta(hours=1)), "si ayer falló la descarga, se pide en cuanto se puede"
    assert not due(close(28), close(1, 4) - timedelta(hours=1)), "Viernes Santo (29-3-2024) no hay vela"
    btc = Instrument("BTC/USD", AssetClass.CRYPTO)
    assert last_daily_close(btc, monday, cfg) is None  # cripto: como siempre, un día después de la última


class SlowSource:
    """Fuente que tarda y cuenta cuántas descargas van a la vez."""

    name = "yahoo"
    session_timeframe = "1h"
    dropped_off_session = 0
    lock = threading.Lock()
    running = 0
    peak = 0
    calls: list[str] = []

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
        cls = type(self)
        with cls.lock:
            cls.running += 1
            cls.peak = max(cls.peak, cls.running)
            cls.calls.append(instrument.symbol)
        time.sleep(0.05)
        with cls.lock:
            cls.running -= 1
        if instrument.symbol == "FAIL":
            raise ConnectionError("Yahoo no responde")
        return []


def test_yahoo_en_paralelo_avisos_en_orden_y_se_salta_lo_que_no_toca() -> None:
    SlowSource.calls = []
    SlowSource.peak = 0
    store = BarStore(MemoryBackend())
    now = T0 + timedelta(minutes=10)
    fresh = stock("FRESH")
    store.write([bar(fresh, T0)])  # su vela siguiente (1 h) no puede existir aún
    symbols = ["FAIL", *(f"S{i}" for i in range(8)), "FRESH"]
    assets = [LiveAsset(stock(s), "yahoo:1h") for s in symbols]
    cfg: DataConfig = load_data_config()
    notes = refresh_bars(
        assets, store, cfg, now, refresh_days=10, history_start=T0 - timedelta(days=30),
        source_factory=lambda spec, c: SlowSource(), workers=4,
    )  # fmt: skip
    assert "FRESH" not in SlowSource.calls
    assert sorted(SlowSource.calls) == sorted(symbols[:-1])
    assert 1 < SlowSource.peak <= 4
    assert len(notes) == 1 and "FAIL" in notes[0]


def test_un_valor_que_vuelve_a_la_lista_no_se_queda_con_un_hueco() -> None:
    asked: dict[str, datetime] = {}

    class Recorder(SlowSource):
        def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
            asked[instrument.symbol] = start
            return []

    store = BarStore(MemoryBackend())
    now, gone, always = T0 + timedelta(days=30), stock("GONE"), stock("ALWAYS")
    store.write([bar(gone, T0), bar(always, now - timedelta(days=1))])
    refresh_bars(
        [LiveAsset(gone, "yahoo:1h"), LiveAsset(always, "yahoo:1h")], store, load_data_config(), now, refresh_days=10,
        history_start=T0 - timedelta(days=90), source_factory=lambda spec, c: Recorder(),
    )  # fmt: skip
    assert asked["GONE"] == T0, "un mes fuera de la lista: se pide desde su última vela, no solo los últimos 10 días"
    assert asked["ALWAYS"] == now - timedelta(days=10)


class SlowYahoo:
    """Cada petición cuesta ``seconds`` del reloj de mentira (compartido) y trae ``bars``."""

    name = "yahoo"
    session_timeframe = "1h"

    def __init__(self, seconds: float, bars: Sequence[RawBar] = ()) -> None:
        self.seconds, self.bars = seconds, list(bars)
        self.now = 0.0
        self.asked: list[str] = []
        self._lock = threading.Lock()

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        with self._lock:
            self.now += self.seconds
            self.asked.append(instrument.symbol)
        return self.bars


def test_si_yahoo_no_contesta_el_paso_no_pasa_del_tiempo_del_vigilante() -> None:
    """Con Yahoo mudo, 90 valores eran 31 minutos: el vigilante cerraba el motor a los 20, una y otra vez."""
    store = BarStore(MemoryBackend())
    cfg: DataConfig = load_data_config()

    def step(yahoo: SlowYahoo, count: int) -> list[str]:
        assets = [LiveAsset(stock(f"S{i}"), "yahoo:1h") for i in range(count)]
        return refresh_bars(
            assets, store, cfg, T0 + timedelta(minutes=10), refresh_days=10, history_start=T0 - timedelta(days=30),
            source_factory=lambda spec, c: yahoo, clock=lambda: yahoo.now,
        )  # fmt: skip

    mute = SlowYahoo(20.0)
    notes = step(mute, 90)
    assert len(mute.asked) <= 8 and mute.now <= 160.0
    assert notes and all("Yahoo no contesta" in note for note in notes)
    refused = SlowYahoo(0.2)  # contesta enseguida que no hay nada: se pregunta por todos
    assert step(refused, 90) == [] and len(refused.asked) == 90
    slow = SlowYahoo(12.0, [RawBar(T0, 10.0, 11.0, 9.0, 10.5, 100.0)])  # lento, pero trae velas
    assert step(slow, 30) == [] and len(slow.asked) == 30
    endless = SlowYahoo(60.0, slow.bars)
    assert step(endless, 90) and endless.now <= 480.0 + 5 * 60.0


# --- ritmo fijo ------------------------------------------------------------------------------------------------------


def test_los_pasos_caen_justo_tras_cada_vela() -> None:
    five = timedelta(minutes=5)
    # Un paso que acaba a las 15:07:00 espera hasta las 15:10:20 (no hasta las 15:12).
    assert next_step_pause(datetime(2024, 3, 4, 15, 7, tzinfo=UTC), five) == timedelta(minutes=3, seconds=20)
    # Justo después del momento del paso: la vuelta entera.
    assert next_step_pause(datetime(2024, 3, 4, 15, 10, 21, tzinfo=UTC), five) == timedelta(minutes=4, seconds=59)
    # Nunca menos de 5 s.
    assert next_step_pause(datetime(2024, 3, 4, 15, 10, 18, tzinfo=UTC), five) == timedelta(seconds=5)
