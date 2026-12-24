"""Motor más rápido: velas en memoria, solo descargar lo que puede tener vela nueva, Yahoo en paralelo y ritmo fijo."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from core.contracts import AssetClass, Bar, Instrument
from data.config import DataConfig, load_data_config
from data.models import RawBar
from data.store import BarStore, MemoryBackend, ParquetBackend, PointInTimeReader
from engine.live import LiveAsset, bar_due, next_step_pause, refresh_bars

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


# --- ritmo fijo ------------------------------------------------------------------------------------------------------


def test_los_pasos_caen_justo_tras_cada_vela() -> None:
    five = timedelta(minutes=5)
    # Un paso que acaba a las 15:07:00 espera hasta las 15:10:20 (no hasta las 15:12).
    assert next_step_pause(datetime(2024, 3, 4, 15, 7, tzinfo=UTC), five) == timedelta(minutes=3, seconds=20)
    # Justo después del momento del paso: la vuelta entera.
    assert next_step_pause(datetime(2024, 3, 4, 15, 10, 21, tzinfo=UTC), five) == timedelta(minutes=4, seconds=59)
    # Nunca menos de 5 s.
    assert next_step_pause(datetime(2024, 3, 4, 15, 10, 18, tzinfo=UTC), five) == timedelta(seconds=5)
