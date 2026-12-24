"""Tests de C17: eventos de deslistado, aviso de supervivencia y lector del archivo público de Binance."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from urllib.parse import parse_qsl, urlsplit

import pytest

from core.contracts import AssetClass, Instrument
from data.config import load_data_config
from data.delisting import delisting_event, delisting_events, survivorship_check
from data.sources import binance_public as bn
from data.universe import Listing, MemoryUniverse

DEFAULTS = {"NASDAQ": -0.55, "NYSE": -0.30, "AMEX": -0.30, "default": -0.55}
TODAY = date(2026, 12, 7)


def _l(
    id_: str, symbol: str, exchange: str, to: date | None, reason: str = "", frm: date = date(2000, 1, 3)
) -> Listing:
    return Listing(id_, Instrument(symbol, AssetClass.STOCK, exchange=exchange), frm, to, reason)


UNI = MemoryUniverse(
    [
        _l("LEH", "LEH", "NYSE", date(2008, 9, 17), "quiebra"),
        _l("BUY", "BUY", "NASDAQ", date(2015, 6, 1), "compra"),
        _l("DOT", "DOT", "NASDAQ", date(2002, 3, 1), "bankruptcy"),
        _l("XYZ", "XYZ", "LSE", date(2012, 1, 3), "liquidation"),
        _l("AAPL", "AAPL", "NASDAQ", None),
    ]
)


def test_config_defaults_loaded_from_example() -> None:
    cfg = load_data_config()
    assert cfg.delisting_return_default == DEFAULTS
    assert cfg.warn_if_universe_is_current is True


def test_default_return_by_exchange_for_bad_delisting() -> None:
    nyse = delisting_event(UNI.get("LEH"), DEFAULTS, last_price=0.2)  # type: ignore[arg-type]
    assert (nyse.final_return, nyse.return_is_estimated, nyse.last_price) == (-0.30, True, 0.2)
    nasdaq = delisting_event(UNI.get("DOT"), DEFAULTS)  # type: ignore[arg-type]
    assert nasdaq.final_return == -0.55
    other = delisting_event(UNI.get("XYZ"), DEFAULTS)  # type: ignore[arg-type]
    assert other.final_return == -0.55  # bolsa sin entrada → default


def test_real_final_return_wins_and_non_performance_has_none() -> None:
    real = delisting_event(UNI.get("LEH"), DEFAULTS, final_return=-0.9)  # type: ignore[arg-type]
    assert (real.final_return, real.return_is_estimated) == (-0.9, False)
    bought = delisting_event(UNI.get("BUY"), DEFAULTS)  # type: ignore[arg-type]
    assert (bought.final_return, bought.return_is_estimated) == (None, False)


def test_invalid_event_inputs() -> None:
    with pytest.raises(ValueError, match="sigue cotizando"):
        delisting_event(UNI.get("AAPL"), DEFAULTS)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="positivo"):
        delisting_event(UNI.get("LEH"), DEFAULTS, last_price=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="-100"):
        delisting_event(UNI.get("LEH"), DEFAULTS, final_return=-1.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="default"):
        delisting_event(UNI.get("XYZ"), {"NYSE": -0.3})  # type: ignore[arg-type]


def test_events_are_point_in_time_and_sorted() -> None:
    ids = [e.listing_id for e in delisting_events(UNI, date(2010, 1, 4), DEFAULTS)]
    assert ids == ["DOT", "LEH"]  # BUY (2015) y XYZ (2012) aún no han ocurrido
    prices = delisting_events(UNI, date(2010, 1, 4), DEFAULTS, last_prices={"LEH": 0.21})
    assert next(e for e in prices if e.listing_id == "LEH").last_price == 0.21


def test_survivorship_warns_for_todays_list() -> None:
    today_list = MemoryUniverse([_l("A", "A", "NYSE", None), _l("B", "B", "NASDAQ", None)])
    warnings = survivorship_check(today_list, date(2010, 1, 4), today=TODAY)
    assert any("lista de hoy" in w for w in warnings)


def test_survivorship_ok_with_delisted_names() -> None:
    assert survivorship_check(UNI, date(2007, 1, 3), start=date(2001, 1, 2), today=TODAY) == []


def test_survivorship_warns_when_no_delisting_in_period() -> None:
    warnings = survivorship_check(UNI, date(2020, 1, 2), start=date(2016, 1, 4), today=TODAY)
    assert any("entre 2016-01-04 y 2020-01-02" in w for w in warnings)


def test_survivorship_warns_when_members_all_alive_today() -> None:
    # solo sobreviven en 2020, aunque el universo conozca bajas de otras épocas
    warnings = survivorship_check(UNI, date(2020, 1, 2), today=TODAY)
    assert any("siguen cotizando hoy" in w for w in warnings)
    assert survivorship_check(MemoryUniverse(), date(2020, 1, 2), today=TODAY) == [
        "el universo está vacío en 2020-01-02"
    ]


# --- Binance (sin red) -------------------------------------------------------------------------------------------

INDEX_XML = (
    "<ListBucketResult><CommonPrefixes><Prefix>data/spot/monthly/klines/BTCUSDT/</Prefix></CommonPrefixes>"
    "<CommonPrefixes><Prefix>data/spot/monthly/klines/LUNAUSDT/</Prefix></CommonPrefixes>"
    "<CommonPrefixes><Prefix>data/spot/monthly/klines/ETHBTC/</Prefix></CommonPrefixes></ListBucketResult>"
)


def _months_xml(symbol: str, months: list[str]) -> str:
    keys = "".join(
        f"<Contents><Key>data/spot/monthly/klines/{symbol}/1d/{symbol}-1d-{m}.zip</Key></Contents>" for m in months
    )
    keys += f"<Contents><Key>data/spot/monthly/klines/{symbol}/1d/{symbol}-1d-2020-01.zip.CHECKSUM</Key></Contents>"
    return f"<ListBucketResult>{keys}</ListBucketResult>"


def test_binance_symbols_and_pairs() -> None:
    assert bn.parse_symbols(INDEX_XML) == ["BTCUSDT", "ETHBTC", "LUNAUSDT"]
    assert bn.split_pair("ETHBTC") == ("ETH", "BTC")
    with pytest.raises(ValueError):
        bn.split_pair("FOO")


def test_binance_retired_pair_gets_listed_to() -> None:
    months = bn.parse_months(_months_xml("LUNAUSDT", ["2020-08", "2020-09", "2022-05"]))
    assert months == [(2020, 8), (2020, 9), (2022, 5)]  # el .CHECKSUM no cuenta
    luna = bn.listing_from_months("LUNAUSDT", months, TODAY)
    assert (luna.listed_from, luna.listed_to) == (date(2020, 8, 1), date(2022, 5, 31))
    assert luna.instrument == Instrument("LUNA/USDT", AssetClass.CRYPTO, "USDT", "BINANCE")
    live = bn.listing_from_months("BTCUSDT", [(2017, 8), (2026, 11)], TODAY)
    assert live.listed_to is None


def test_binance_klines_zip_ms_and_us() -> None:
    csv_ms = "1609459200000,1,2,0.5,1.5,10,1609545599999,0,0,0,0,0\n"
    csv_us = "open_time,open\n1735689600000000,3,4,2,3.5,20,1735775999999999,0\n"
    (b1,) = bn.parse_klines_csv(csv_ms)
    assert b1.timestamp == datetime(2021, 1, 2, tzinfo=UTC)  # cierre = apertura + 1 día
    assert (b1.open, b1.high, b1.low, b1.close, b1.volume) == (1, 2, 0.5, 1.5, 10)
    (b2,) = bn.parse_klines_csv(csv_us)  # microsegundos (2025) y cabecera ignorada
    assert b2.timestamp == datetime(2025, 1, 2, tzinfo=UTC)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("BTCUSDT-1d-2021-01.csv", csv_ms)
    assert len(bn.parse_klines_zip(buf.getvalue())) == 1


def test_binance_load_listings_with_fake_fetch() -> None:
    def fake(url: str) -> str:
        if "BTCUSDT" in url:
            return _months_xml("BTCUSDT", ["2017-08", "2026-11"])
        if "LUNAUSDT" in url:
            return _months_xml("LUNAUSDT", ["2020-08", "2022-05"])
        return INDEX_XML

    listings = bn.load_listings("USDT", today=TODAY, fetch=fake)
    assert [x.id for x in listings] == ["BINANCE:BTCUSDT", "BINANCE:LUNAUSDT"]
    uni = MemoryUniverse(listings)
    assert [x.id for x in uni.members(date(2023, 1, 2), now=TODAY)] == ["BINANCE:BTCUSDT"]
    assert survivorship_check(uni, date(2021, 1, 4), today=TODAY) == []


def test_binance_listing_follows_every_page() -> None:
    """S3 corta el listado en 1.000 pares: solo se leía la primera página y faltaban dos de cada tres, sin avisar."""
    prefix = "<CommonPrefixes><Prefix>data/spot/monthly/klines/{}/</Prefix></CommonPrefixes>"
    names = [f"A{i:04d}USDT" for i in range(2400)] + ["币安人生USDT"]

    def fake(url: str) -> str:
        url.encode("ascii")  # urlopen no admite otra cosa
        params = dict(parse_qsl(urlsplit(url).query))
        if "delimiter" not in params:
            symbol = params["prefix"].split("/")[-3]
            return _months_xml(symbol, ["2020-08", "2026-11"])
        rest = [n for n in names if f"data/spot/monthly/klines/{n}/" > params.get("marker", "")]
        page = rest[:1000]
        cut = len(rest) > 1000
        head = f"<IsTruncated>{'true' if cut else 'false'}</IsTruncated>"
        head += f"<NextMarker>data/spot/monthly/klines/{page[-1]}/</NextMarker>" if cut else ""
        return f"<ListBucketResult>{head}{''.join(prefix.format(n) for n in page)}</ListBucketResult>"

    assert [x.id for x in bn.load_listings("USDT", today=TODAY, fetch=fake)] == [f"BINANCE:{n}" for n in names]
    stuck = INDEX_XML.replace(
        "<ListBucketResult>",
        "<ListBucketResult><IsTruncated>true</IsTruncated><NextMarker>data/spot/a/</NextMarker>",
    )
    with pytest.raises(ValueError, match="no avanza"):
        bn.load_listings("USDT", today=TODAY, fetch=lambda _: stuck)


def test_fetch_text_rejects_non_https() -> None:
    with pytest.raises(ValueError):
        bn.fetch_text("file:///etc/passwd")
