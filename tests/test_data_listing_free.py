"""Tests de ``data.listing_free`` (bloque C18): LISTING_STATUS de Alpha Vantage → CSV de universo. Sin red."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import pytest

from core.contracts import AssetClass
from data.listing_free import (
    AlphaVantageListingClient,
    ListingStatusClient,
    ListingUnavailable,
    build_universe_csv,
    listings_to_universe_rows,
    parse_listing_csv,
)
from data.universe import CSV_COLUMNS, load_universe_csv

HEADER = "symbol,name,exchange,assetType,ipoDate,delistingDate,status\n"
ACTIVE = HEADER + (
    "AAPL,Apple Inc,NASDAQ,Stock,1980-12-12,null,Active\n"
    "SPY,SPDR S&P 500,NYSE ARCA,ETF,1993-01-22,null,Active\n"
    "NOIPO,Sin fecha,NYSE,Stock,,null,Active\n"
    "WARR,Un warrant,NYSE,Warrant,2020-01-01,null,Active\n"
)
DELISTED = HEADER + (
    "LEH,Lehman Brothers,NYSE,Stock,1994-05-31,2008-09-17,Delisted\n"
    "XYZ,Ticker reutilizado viejo,NYSE,Stock,1995-01-02,2005-06-30,Delisted\n"
    "BAD,Fechas al revés,NYSE,Stock,2010-01-01,2009-01-01,Delisted\n"
    "NODATE,Sin baja,NYSE,Stock,2001-01-01,null,Delisted\n"
)
ACTIVE_XYZ = HEADER + "XYZ,Ticker reutilizado nuevo,NYSE,Stock,2012-03-01,null,Active\n"


class FakeClient:
    def __init__(self, active: str = ACTIVE, delisted: str = DELISTED) -> None:
        self.texts = {"active": active, "delisted": delisted}
        self.calls: list[str] = []

    def listing_status(self, state: str) -> str:
        self.calls.append(state)
        return self.texts[state]


def test_parse_csv_y_respuesta_de_error() -> None:
    rows = parse_listing_csv(ACTIVE)
    assert rows[0] == {
        "symbol": "AAPL",
        "name": "Apple Inc",
        "exchange": "NASDAQ",
        "assettype": "Stock",
        "ipodate": "1980-12-12",
        "delistingdate": "null",
        "status": "Active",
    }
    for bad in ('{"Information": "rate limit 25 requests per day"}', "", "a,b\n1,2\n"):
        with pytest.raises(ListingUnavailable):
            parse_listing_csv(bad)


def test_conversion_basica_y_omisiones() -> None:
    rows, report = listings_to_universe_rows(parse_listing_csv(ACTIVE), parse_listing_csv(DELISTED))
    by_id = {r["id"]: r for r in rows}
    assert set(by_id) == {"av:AAPL:1980-12-12", "av:SPY:1993-01-22", "av:LEH:1994-05-31", "av:XYZ:1995-01-02"}
    assert by_id["av:AAPL:1980-12-12"]["listed_to"] == ""
    assert by_id["av:LEH:1994-05-31"]["listed_to"] == "2008-09-17"
    assert by_id["av:SPY:1993-01-22"]["asset_class"] == "etf" and by_id["av:AAPL:1980-12-12"]["asset_class"] == "stock"
    assert all(r["listed_from_quality"] == "av_ipo_date" and r["currency"] == "USD" for r in rows)
    assert report.converted == 4 and report.assumed_listed_from == 0
    assert report.skipped["sin ipoDate"] == ["NOIPO"]
    assert report.skipped["delistingDate anterior a ipoDate"] == ["BAD"]
    assert report.skipped["deslistado sin delistingDate"] == ["NODATE"]
    assert any("Warrant" in reason for reason in report.skipped)
    assert report.skipped_count == 4


def test_fecha_supuesta_cuando_falta_ipo_date_queda_marcada() -> None:
    rows, report = listings_to_universe_rows(parse_listing_csv(ACTIVE), [], missing_ipo_date=date(2010, 1, 1))
    row = next(r for r in rows if r["symbol"] == "NOIPO")
    assert row["listed_from"] == "2010-01-01" and row["listed_from_quality"] == "assumed"
    assert row["id"] == "av:NOIPO:unknown"
    assert report.assumed_listed_from == 1


def test_ticker_reutilizado_en_dos_empresas_cabe_en_el_universo(tmp_path: Path) -> None:
    out = tmp_path / "universe.csv"
    report = build_universe_csv(FakeClient(ACTIVE_XYZ, DELISTED), out)
    universe = load_universe_csv(out)
    assert {x.id for x in universe.history("XYZ")} == {"av:XYZ:1995-01-02", "av:XYZ:2012-03-01"}
    assert universe.resolve("XYZ", date(2000, 1, 1), now=date(2026, 12, 7)).id == "av:XYZ:1995-01-02"  # type: ignore[union-attr]
    assert universe.resolve("XYZ", date(2008, 1, 1), now=date(2026, 12, 7)) is None
    assert universe.resolve("XYZ", date(2020, 1, 1), now=date(2026, 12, 7)).id == "av:XYZ:2012-03-01"  # type: ignore[union-attr]
    assert report.skipped_count == 2  # BAD y NODATE


def test_periodos_solapados_se_omiten_y_se_cuentan() -> None:
    delisted = (
        HEADER
        + "DUP,Uno,NYSE,Stock,2000-01-01,2010-01-01,Delisted\nDUP,Dos,NYSE,Stock,2005-01-01,2015-01-01,Delisted\n"
    )
    rows, report = listings_to_universe_rows([], parse_listing_csv(delisted))
    assert [r["id"] for r in rows] == ["av:DUP:2000-01-01"]
    assert report.skipped["periodo solapado con otro del mismo ticker y bolsa"] == ["DUP"]


def test_id_repetido_y_simbolo_vacio() -> None:
    twice = (
        HEADER
        + "AA,Uno,NYSE,Stock,2000-01-01,null,Active\n"
        + "AA,Otro,NASDAQ,Stock,2000-01-01,null,Active\n"
        + ",Sin,NYSE,Stock,2000-01-01,null,Active\n"
    )
    rows, report = listings_to_universe_rows(parse_listing_csv(twice), [])
    assert len(rows) == 1
    assert report.skipped["id repetido"] == ["AA"] and report.skipped["sin símbolo"] == ["?"]


def test_csv_resultante_lo_lee_load_universe_csv(tmp_path: Path) -> None:
    out = tmp_path / "universe.csv"
    client: ListingStatusClient = FakeClient()
    report = build_universe_csv(client, out)
    assert isinstance(client, FakeClient) and client.calls == ["active", "delisted"]
    assert out.read_text(encoding="utf-8").splitlines()[0].split(",")[: len(CSV_COLUMNS)] == list(CSV_COLUMNS)
    universe = load_universe_csv(out)
    assert len(universe) == report.converted == 4
    now = date(2026, 12, 7)
    assert {x.instrument.symbol for x in universe.members(date(2007, 1, 1), now=now)} == {"AAPL", "SPY", "LEH"}
    # Sin sesgo de supervivencia: Lehman está en 2007 y ya no en 2009.
    assert "LEH" not in {x.instrument.symbol for x in universe.members(date(2009, 1, 1), now=now)}
    leh = universe.resolve("LEH", date(2008, 9, 17), now=now)
    assert leh is not None and leh.instrument.asset_class is AssetClass.STOCK and leh.delist_reason


# --- Cliente real (sin red) ---------------------------------------------------------------------------------


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_clave_desde_entorno(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALPHAVANTAGE_API_KEY", raising=False)
    with pytest.raises(ValueError, match="ALPHAVANTAGE_API_KEY"):
        AlphaVantageListingClient.from_env()
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", " k ")
    assert isinstance(AlphaVantageListingClient.from_env(), AlphaVantageListingClient)
    with pytest.raises(ValueError, match="clave"):
        AlphaVantageListingClient("")
    with pytest.raises(ValueError, match="https"):
        AlphaVantageListingClient("k", base_url="http://x")


def test_cliente_pide_la_funcion_correcta(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake(request: urllib.request.Request, timeout: float) -> FakeResponse:
        seen["url"] = request.full_url
        return FakeResponse(ACTIVE.encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    client = AlphaVantageListingClient("secreta")
    assert client.listing_status("delisted") == ACTIVE
    assert "function=LISTING_STATUS" in seen["url"] and "state=delisted" in seen["url"]
    with pytest.raises(ValueError, match="state"):
        client.listing_status("todos")


@pytest.mark.parametrize(
    "failure",
    [urllib.error.HTTPError("https://x", 500, "e", None, None), urllib.error.URLError("x"), TimeoutError()],  # type: ignore[arg-type]
)
def test_errores_de_red_no_filtran_la_clave(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    def boom(request: urllib.request.Request, timeout: float) -> FakeResponse:
        raise failure

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(ListingUnavailable) as info:
        AlphaVantageListingClient("secreta").listing_status("active")
    assert "secreta" not in str(info.value)


def test_cliente_que_falla_no_escribe_csv(tmp_path: Path) -> None:
    out = tmp_path / "universe.csv"
    with pytest.raises(ListingUnavailable):
        build_universe_csv(FakeClient('{"Information": "limit"}', DELISTED), out)
    assert not out.exists()
