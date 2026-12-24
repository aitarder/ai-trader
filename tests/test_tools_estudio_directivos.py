"""Estudio de directivos: qué formularios cuentan y medida sin mirar el futuro."""

from __future__ import annotations

import math
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from core.contracts import Bar
from data.store import ParquetBackend
from tests.helpers_engine import stock
from tools.estudio_directivos import (
    MIN_VALUE,
    TRADES_FILE,
    Market,
    Result,
    Trade,
    load_market,
    load_trades,
    main,
    passes,
    read_trades,
    report,
    signals,
    without_routine,
)

MONDAY = date(2015, 6, 1)
LATER = MONDAY + timedelta(days=5)


def _filing(accession: str, **changes: object) -> dict[str, object]:
    """Una fila de la copia pública de los formularios 4: por defecto, un consejero que compra 100 acciones a 10 $."""
    published = changes.pop("published", datetime(2015, 6, 2, 21, 30, tzinfo=UTC))
    assert isinstance(published, datetime)
    row: dict[str, object] = {
        "accession_number": accession,
        "form_type": "4",
        "economic_type": "open_market_purchase",
        "transaction_code": "P",
        "acquired_disposed": "A",
        "is_director": True,
        "is_officer": False,
        "price": 10.0,
        "shares": 100.0,
        "price_quality": "exact",
        "is_derivative": False,
        "security_title": "Common Stock",
        "issuer_cik": "7",
        "ticker": "NEW",
        "filing_date": published.date(),
        "knowledge_date": published,
        "transaction_date": date(2015, 6, 1),
        "insider_cik": accession,
        "officer_title": None,
    }
    return row | changes


def _buy(symbol: str = "AAA", filed: date = MONDAY, owner: str = "1", boss: bool = False, value: float = 3e4) -> Trade:
    return Trade(symbol, filed, filed - timedelta(days=1), owner, boss, "P", value)


def _weekdays(count: int, first: date = MONDAY) -> list[date]:
    days = (first + timedelta(days=i) for i in range(count * 2))
    return [d for d in days if d.weekday() < 5][:count]


def test_solo_cuentan_compras_y_ventas_en_bolsa_de_directivos(tmp_path: Path) -> None:
    sale = {"economic_type": "open_market_sale", "transaction_code": "S", "acquired_disposed": "D"}
    rows = [
        _filing("a", officer_title="Chairman & CEO", insider_cik="12"),
        _filing("a", officer_title="Chairman & CEO", insider_cik="12", price=12.0, transaction_date=date(2015, 6, 2)),
        _filing("a", officer_title="Chairman & CEO", insider_cik="12", shares=5.0, **sale),
        _filing("b", form_type="4/A"),  # corrección de otro ya contado
        _filing("c", is_director=False),  # solo accionista
        _filing("d", economic_type="option_exercise", transaction_code="M"),
        _filing("e", acquired_disposed="D"),  # código y sentido no cuadran
        _filing("f", security_title="Series B Preferred Stock"),
        _filing("g", price=0.0),
        _filing("h", price_quality="implausible"),
        _filing("i", transaction_date=date(2015, 5, 1)),  # presentado un mes tarde
        _filing("j", transaction_date=date(2015, 6, 3)),  # fecha imposible
        _filing("k", shares=70.0),
        _filing("l", shares=70.0),  # la misma operación, declarada también por otra persona
        _filing("m", shares=80.0, published=datetime(2015, 6, 3, 3, tzinfo=UTC), filing_date=date(2015, 6, 2)),
        _filing("n", ticker="OTRA", issuer_cik="8"),  # no es una empresa del bot
    ]
    # La empresa 7 se llamaba OLD y ese símbolo lo usa hoy la 9: cada una se sigue por su número.
    old = {"published": datetime(2008, 6, 2, 21, tzinfo=UTC), "transaction_date": date(2008, 6, 1)}
    rows += [_filing("o", ticker="OLD", **old), _filing("p", ticker="OLD", issuer_cik="9")]
    path = tmp_path / "copia.parquet"
    pl.DataFrame(rows, infer_schema_length=None).write_parquet(path)
    read_trades(["NEW", "OLD"], str(path)).write_parquet(tmp_path / TRADES_FILE)
    day, before = date(2015, 6, 2), date(2015, 6, 1)
    assert load_trades(tmp_path) == [
        Trade("NEW", date(2008, 6, 2), date(2008, 6, 1), "o", False, "P", 1000.0),
        Trade("NEW", day, day, "12", True, "P", 2200.0),  # mismo formulario: se suma
        Trade("NEW", day, before, "12", True, "S", 50.0),
        Trade("NEW", day, before, "k", False, "P", 700.0),
        Trade("NEW", day, before, "m", False, "P", 800.0),  # a las 23:00 de Nueva York sigue siendo ese día
        Trade("OLD", day, before, "p", False, "P", 1000.0),
    ]


def test_fuera_las_compras_de_rutina() -> None:
    every_june = [_buy(filed=date(year, 6, 10)) for year in (2012, 2013, 2014, 2015)]
    other = _buy(filed=date(2015, 6, 10), owner="2")
    assert without_routine([*every_june, other]) == [*every_june[:3], other]


def test_senales() -> None:
    trades = [
        _buy(value=MIN_VALUE / 2),
        _buy(owner="2", value=MIN_VALUE / 2),  # entre los dos llegan al mínimo del día
        _buy("BBB", owner="3", boss=True),
        _buy("BBB", LATER, owner="3"),  # la misma persona no son dos
        _buy("CCC", value=MIN_VALUE - 1),
        *(Trade("DDD", MONDAY + timedelta(days=i), MONDAY, str(i), False, "S", 1e6) for i in range(3)),
    ]
    found = signals(trades, ["AAA", "BBB"])
    assert found["compra"] == [("AAA", MONDAY), ("BBB", MONDAY), ("BBB", LATER)]
    assert found["varios"] == [("AAA", MONDAY)]
    assert found["jefe"] == [("BBB", MONDAY)]
    assert found["ventas"] == [("DDD", MONDAY + timedelta(days=2))]
    assert {day for _, day in found["control"]} == {MONDAY, LATER}


def test_entra_en_la_apertura_siguiente_y_resta_la_media_y_el_coste() -> None:
    days = _weekdays(12)
    # AAA salta un 50 % el día que se presenta la compra y abre otro 10 % más arriba: nada de eso se puede cobrar.
    # Después sube un 2 % entre apertura y cierre, y un 4 % al día siguiente. BBB no se mueve.
    closes = [100.0, 100.0, 150.0, 168.3, 175.032, *[175.032] * 7]
    opens = [100.0, 100.0, 100.0, 165.0, 168.3, *[175.032] * 7]
    flat = {d: (50.0, 50.0) for d in days}
    market = Market({"AAA": dict(zip(days, zip(opens, closes, strict=True), strict=True)), "BBB": flat})
    r = market.measure([("AAA", days[2])], 5, days[0], days[-1], cost_bp=50.0)
    assert r.trades == 1
    assert r.gross == pytest.approx((0.02 + 0.04) / 2 * 1e4)  # la media de las dos acciones se lleva la mitad
    assert r.net == pytest.approx(r.gross - 50.0)
    assert market.measure([("AAA", days[2])], 5, days[0], days[-1], 0.0, sign=-1).gross == pytest.approx(-300.0)


def test_nada_se_mide_despues_del_tramo_y_las_senales_seguidas_son_una_operacion() -> None:
    days = _weekdays(30)
    flat = {d: (50.0, 50.0) for d in days}
    market = Market({"AAA": flat, "BBB": {d: v for d, v in flat.items() if d >= days[10]}})
    assert market.days == days[10:]  # sesiones con datos de todas
    end = days[24]
    assert market.holdings([("AAA", days[19])], 5, days[0], end) == [("AAA", 10, 14)]  # sale justo en el último día
    assert market.holdings([("AAA", days[20])], 5, days[0], end) == []  # acabaría fuera: no se cuenta
    assert market.holdings([("AAA", days[19])], 5, days[20], end) == []  # señal de otro tramo
    assert market.holdings([("ZZZ", days[12])], 5, days[0], end) == []
    seguidas = [("AAA", days[14]), ("AAA", days[11]), ("BBB", days[12])]
    assert market.holdings(seguidas, 5, days[0], end) == [("AAA", 2, 9), ("BBB", 3, 7)]
    assert market.measure([], 5, days[0], end, 55.0).trades == 0


def test_regla_para_pasar() -> None:
    good, weak = Result(200, 100, 45, 3.1), Result(200, 100, 45, 1.9)
    assert passes(good, good)
    assert not passes(weak, good)
    assert not passes(good, weak)
    assert not passes(good, Result(0, math.nan, math.nan, math.nan))


def test_informe_de_principio_a_fin(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--datos", str(tmp_path)]) == 2  # sin datos no inventa nada
    backend = ParquetBackend(tmp_path / "velas")
    for symbol in ("AAA", "BBB"):
        bars = [
            Bar(stock(symbol), at, at, 10.0, 10.0, 10.0, 10.0, 1e6)
            for at in (datetime.combine(d, datetime.min.time(), UTC).replace(hour=21) for d in _weekdays(40))
        ]
        backend.save(stock(symbol), bars)
    pl.DataFrame([asdict(_buy())]).write_parquet(tmp_path / TRADES_FILE)
    out = tmp_path / "informe.md"
    assert main(["--datos", str(tmp_path), "--salida", str(out), "--final", "compra:5"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "| compra | 5 | 1 | +0 | -55 |" in text
    assert "**No pasa ninguna.**" in text
    assert "Tramo precintado (desde 2023), compra:5" in text
    assert text.strip() in capsys.readouterr().out
    assert "precintado" not in report(load_market(backend), signals([_buy()], ["AAA"]), 55.0)
