"""Tests de C16: universo point-in-time con id permanente y tickers reutilizados."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from core.contracts import AssetClass, Instrument, LookAheadError
from data.universe import Listing, MemoryUniverse, UniverseError, load_universe_csv

CSV = """id,symbol,asset_class,exchange,currency,listed_from,listed_to,delist_reason
LEH,LEH,stock,NYSE,USD,1994-05-31,2008-09-17,quiebra
GOOG1,GOOG,stock,NASDAQ,USD,2004-08-19,,
TKR_A,TKR,stock,NYSE,USD,1990-01-02,2005-06-30,compra
TKR_B,TKR,stock,NYSE,USD,2010-03-01,,
BTC,BTC/USDT,crypto,,USDT,2017-08-17,,
"""


def _csv(tmp_path: Path, text: str = CSV) -> Path:
    p = tmp_path / "universe.csv"
    p.write_text(text, encoding="utf-8")
    return p


def test_delisted_company_is_in_2007_but_not_in_2009(tmp_path: Path) -> None:
    uni = load_universe_csv(_csv(tmp_path))
    assert "LEH" in [x.id for x in uni.members(date(2007, 1, 3))]
    assert "LEH" not in [x.id for x in uni.members(date(2009, 1, 2))]


def test_bounds_are_inclusive_and_listing_not_yet_listed_is_excluded(tmp_path: Path) -> None:
    uni = load_universe_csv(_csv(tmp_path))
    assert "LEH" in [x.id for x in uni.members(date(2008, 9, 17))]  # último día de cotización
    assert "LEH" not in [x.id for x in uni.members(date(2008, 9, 18))]
    assert "GOOG1" not in [x.id for x in uni.members(date(2004, 8, 18))]
    assert "GOOG1" in [x.id for x in uni.members(date(2004, 8, 19))]


def test_reused_ticker_gives_two_distinct_listings(tmp_path: Path) -> None:
    uni = load_universe_csv(_csv(tmp_path))
    assert [x.id for x in uni.history("TKR")] == ["TKR_A", "TKR_B"]
    first, second = uni.resolve("TKR", date(2000, 1, 3)), uni.resolve("TKR", date(2020, 1, 3))
    assert first is not None and second is not None
    assert (first.id, second.id) == ("TKR_A", "TKR_B")
    assert first.instrument == second.instrument  # mismo Instrument, distinto valor: por eso hace falta el id
    assert uni.resolve("TKR", date(2007, 1, 3)) is None  # hueco entre ambos
    assert "TKR_A" not in [x.id for x in uni.members(date(2007, 1, 3))]


def test_csv_fields_parsed(tmp_path: Path) -> None:
    uni = load_universe_csv(_csv(tmp_path))
    leh = uni.get("LEH")
    assert leh is not None
    assert leh.instrument == Instrument("LEH", AssetClass.STOCK, "USD", "NYSE")
    assert leh.delist_reason == "quiebra"
    btc = uni.get("BTC")
    assert btc is not None
    assert btc.instrument.exchange is None
    assert btc.instrument.currency == "USDT"
    assert btc.listed_to is None


def test_future_date_raises_lookahead(tmp_path: Path) -> None:
    uni = load_universe_csv(_csv(tmp_path))
    with pytest.raises(LookAheadError):
        uni.members(date(2030, 1, 1), now=date(2025, 1, 1))
    assert uni.members(date(2025, 1, 1), now=date(2025, 1, 1))


def test_overlapping_ticker_or_duplicate_id_is_rejected() -> None:
    inst = Instrument("AAA", AssetClass.STOCK, exchange="NYSE")
    a = Listing("A", inst, date(2000, 1, 1), date(2010, 1, 1))
    with pytest.raises(UniverseError, match="a la vez"):
        MemoryUniverse([a, Listing("B", inst, date(2009, 1, 1))])
    with pytest.raises(UniverseError, match="id repetido"):
        MemoryUniverse([a, Listing("A", Instrument("BBB", AssetClass.STOCK), date(2000, 1, 1))])
    # mismo ticker en otra bolsa no choca
    MemoryUniverse([a, Listing("C", Instrument("AAA", AssetClass.STOCK, exchange="LSE"), date(2005, 1, 1))])


def test_invalid_listing_dates() -> None:
    with pytest.raises(UniverseError):
        Listing("X", Instrument("X", AssetClass.STOCK), date(2010, 1, 1), date(2009, 1, 1))
    with pytest.raises(UniverseError):
        Listing(" ", Instrument("X", AssetClass.STOCK), date(2010, 1, 1))


def test_bad_csv_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(UniverseError, match="faltan columnas"):
        load_universe_csv(_csv(tmp_path, "id,symbol\nA,A\n"))
    bad_date = "id,symbol,asset_class,exchange,currency,listed_from,listed_to\nA,A,stock,NYSE,USD,01/02/2000,\n"
    with pytest.raises(UniverseError, match="fecha no válida"):
        load_universe_csv(_csv(tmp_path, bad_date))
    bad_class = "id,symbol,asset_class,exchange,currency,listed_from,listed_to\nA,A,bono,NYSE,USD,2000-01-02,\n"
    with pytest.raises(UniverseError, match="asset_class"):
        load_universe_csv(_csv(tmp_path, bad_class))


def test_listing_rellena_instrument_id_sin_cambiar_la_igualdad(tmp_path: Path) -> None:
    uni = load_universe_csv(_csv(tmp_path))
    old = uni.get("TKR_A")
    new = uni.get("TKR_B")
    assert old is not None and new is not None
    assert old.instrument.instrument_id == "TKR_A"
    assert new.instrument.instrument_id == "TKR_B"
    # mismo ticker reutilizado: distinto id, pero el Instrument sigue comparando igual (compatibilidad)
    assert old.instrument == new.instrument
    assert hash(old.instrument) == hash(new.instrument)
    assert Instrument("TKR", AssetClass.STOCK, exchange="NYSE") == old.instrument


def test_listing_con_instrument_id_distinto_falla() -> None:
    inst = Instrument("X", AssetClass.STOCK, instrument_id="OTRO")
    with pytest.raises(UniverseError):
        Listing(id="X1", instrument=inst, listed_from=date(2000, 1, 1))
    assert Instrument("X", AssetClass.STOCK).instrument_id is None
