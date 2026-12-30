"""Tests del almacén de solo-añadir, la lectura point-in-time y los tramos por fecha."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import AssetClass, Bar, Instrument, LookAheadError
from data.splits import DateSplit, split_bars
from data.store import BarStore, MemoryBackend, ParquetBackend, PointInTimeReader, instrument_file_stem

SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
BTC = Instrument("BTC/USDT", AssetClass.CRYPTO, "USDT", "kraken")
T0 = datetime(2024, 1, 2, 21, 0, tzinfo=UTC)
DELAY = timedelta(hours=1)


def bar(i: int, close: float = 100.0, instrument: Instrument = SPY, delay: timedelta = DELAY) -> Bar:
    ts = T0 + timedelta(days=i)
    return Bar(instrument, ts, ts + delay, close, close + 1, close - 1, close, 1_000)


def store_with(*bars: Bar) -> BarStore:
    store = BarStore(MemoryBackend())
    store.write(list(bars))
    return store


# --- almacén ----------------------------------------------------------------------------------------------------


def test_store_is_append_only_and_counts_conflicts() -> None:
    store = BarStore(MemoryBackend())
    assert store.write([bar(0), bar(1)]).added == 2
    result = store.write([bar(1), bar(1, close=105.0), bar(2)])
    assert (result.added, result.unchanged, result.conflicts, result.moved) == (1, 1, 1, 1)
    retouched = store.write([replace(bar(1), volume=1_160.0, open=100.8), replace(bar(2), close=99.5)])
    assert (retouched.conflicts, retouched.moved) == (2, 0)  # menos de un 1 %: retoque normal del proveedor
    reader = PointInTimeReader(store)
    closes = [b.close for b in reader.bars(SPY, T0, T0 + timedelta(days=2), as_of=T0 + timedelta(days=5))]
    assert closes == [100.0, 100.0, 100.0]  # la revisión no sobrescribió el dato original


def test_store_separates_instruments() -> None:
    store = store_with(bar(0), bar(0, instrument=BTC))
    assert set(store.instruments()) == {SPY, BTC}


def test_file_stem_is_safe_and_unique() -> None:
    a = instrument_file_stem(BTC)
    b = instrument_file_stem(Instrument("BTC_USDT", AssetClass.CRYPTO, "USDT", "kraken"))
    assert "/" not in a
    assert a != b


# --- point-in-time ----------------------------------------------------------------------------------------------


def test_reading_the_future_raises() -> None:
    reader = PointInTimeReader(store_with(bar(0), bar(1)))
    with pytest.raises(LookAheadError):
        reader.bars(SPY, T0, T0 + timedelta(days=1), as_of=T0)


def test_bar_closed_but_not_yet_available_is_hidden() -> None:
    """A las 21:30 la vela de las 21:00 ya cerró, pero con 1 h de retraso aún no se conocía."""
    reader = PointInTimeReader(store_with(bar(0)))
    assert reader.bars(SPY, T0, T0, as_of=T0 + timedelta(minutes=30)) == []
    assert len(reader.bars(SPY, T0, T0, as_of=T0 + DELAY)) == 1


def test_latest_returns_only_known_bars() -> None:
    reader = PointInTimeReader(store_with(*(bar(i) for i in range(5))))
    latest = reader.latest(SPY, as_of=T0 + timedelta(days=2, hours=1), count=10)
    assert [b.timestamp for b in latest] == [T0 + timedelta(days=i) for i in range(3)]
    assert all(b.available_at <= T0 + timedelta(days=2, hours=1) for b in latest)


def test_reader_requires_timezones() -> None:
    reader = PointInTimeReader(store_with(bar(0)))
    with pytest.raises(ValueError):
        reader.bars(SPY, T0, T0, as_of=datetime(2025, 1, 1))


# --- tramos -----------------------------------------------------------------------------------------------------


def make_split(embargo_days: int = 2) -> DateSplit:
    return DateSplit(
        train_start=T0,
        train_end=T0 + timedelta(days=10),
        validation_end=T0 + timedelta(days=20),
        oos_end=T0 + timedelta(days=30),
        embargo=timedelta(days=embargo_days),
    )


def test_split_is_chronological_with_embargo_and_locked_oos() -> None:
    bars = [bar(i) for i in range(30)]
    parts = split_bars(bars, make_split())
    assert parts.oos is None  # cerrado con llave por defecto
    assert max(b.timestamp for b in parts.train) < min(b.timestamp for b in parts.validation)
    gap = min(b.timestamp for b in parts.validation) - max(b.timestamp for b in parts.train)
    assert gap > timedelta(days=2)
    assert parts.embargoed == 4  # días 10-11 y 20-21 caen en los embargos

    unlocked = split_bars(bars, make_split(), unlock_oos=True)
    assert unlocked.oos is not None
    assert max(b.timestamp for b in unlocked.validation) < min(b.timestamp for b in unlocked.oos)


def test_bar_available_after_segment_end_is_excluded() -> None:
    late = bar(9, delay=timedelta(days=3))  # cierra en train pero se conoce ya en validación
    parts = split_bars([late], make_split())
    assert parts.train == ()
    assert parts.embargoed == 1


def test_invalid_split_is_rejected() -> None:
    with pytest.raises(ValueError):
        DateSplit(T0, T0 + timedelta(days=10), T0 + timedelta(days=11), T0 + timedelta(days=30), timedelta(days=2))


# --- Parquet (solo si pyarrow está instalado: en CI sí) ------------------------------------------------------------


def damage(path: Path, how: str) -> None:
    data = path.read_bytes()
    path.write_bytes({"vacío": b"", "ceros": b"\x00" * len(data), "cortado": data[: len(data) // 2]}[how])


@pytest.mark.parametrize("how", ["vacío", "ceros", "cortado"])
def test_a_damaged_file_is_set_aside_and_the_rest_still_works(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], how: str
) -> None:
    """Un corte de luz puede dejar un Parquet así. Antes, un solo valor dañado paraba el motor entero."""
    pytest.importorskip("pyarrow")
    BarStore(ParquetBackend(tmp_path)).write([bar(0), bar(1), bar(0, instrument=BTC)])
    path = next(p for p in tmp_path.glob("*/*.parquet") if p.name.startswith("SPY"))
    damage(path, how)
    store = BarStore(ParquetBackend(tmp_path))
    assert store.instruments() == [BTC]
    reader = PointInTimeReader(store)
    now = T0 + timedelta(days=3)
    assert reader.bars(SPY, T0, T0 + timedelta(days=1), as_of=now) == []
    assert reader.bars(BTC, T0, T0 + timedelta(days=1), as_of=now) == [bar(0, instrument=BTC)]
    assert not path.exists() and path.with_name(path.name + ".roto").exists(), "se guarda, por si hay que mirarlo"
    assert "velas dañadas" in capsys.readouterr().err
    store.write([bar(0), bar(1)])  # se vuelven a bajar
    assert reader.bars(SPY, T0, T0 + timedelta(days=1), as_of=now) == [bar(0), bar(1)]


def test_a_file_that_cannot_be_opened_is_not_a_damaged_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bloqueado por otro programa: el archivo está bien; se deja en su sitio y el error se ve."""
    pq = pytest.importorskip("pyarrow.parquet")
    BarStore(ParquetBackend(tmp_path)).write([bar(0)])
    path = next(tmp_path.glob("*/*.parquet"))

    def denied(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "Acceso denegado")

    with monkeypatch.context() as patch:
        patch.setattr(pq, "read_table", denied)
        with pytest.raises(PermissionError):
            ParquetBackend(tmp_path).load(SPY)
    assert path.exists() and ParquetBackend(tmp_path).load(SPY) == [bar(0)]


def test_last_is_the_last_bar_without_reading_the_rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("pyarrow")
    import data.store as store_module

    assert ParquetBackend(tmp_path).last(SPY) is None  # sin archivo
    ParquetBackend(tmp_path).save(SPY, [bar(k, close=100.0 + k) for k in range(50)])
    ParquetBackend(tmp_path).save(BTC, [])
    assert ParquetBackend(tmp_path).last(BTC) is None  # vacío
    made: list[Bar] = []

    def counting(**kw: Any) -> Bar:
        made.append(Bar(**kw))
        return made[-1]

    monkeypatch.setattr(store_module, "Bar", counting)
    assert ParquetBackend(tmp_path).last(SPY) == bar(49, close=149.0)
    assert len(made) == 1
    loaded = ParquetBackend(tmp_path)
    assert loaded.last(SPY) == loaded.load(SPY)[-1] == loaded.last(SPY)  # sin caché, y con ella


def test_parquet_roundtrip(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    store = BarStore(ParquetBackend(tmp_path))
    store.write([bar(0), bar(1), bar(0, instrument=BTC)])
    again = BarStore(ParquetBackend(tmp_path))  # releer desde disco
    reader = PointInTimeReader(again)
    loaded = reader.bars(SPY, T0, T0 + timedelta(days=1), as_of=T0 + timedelta(days=3))
    assert loaded == [bar(0), bar(1)]
    assert set(again.instruments()) == {SPY, BTC}
    assert again.write([bar(1)]).unchanged == 1
