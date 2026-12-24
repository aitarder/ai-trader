"""Estudio de directivos: qué formularios cuentan, medida sin mirar el futuro y descarga que no se repite."""

from __future__ import annotations

import io
import json
import math
import urllib.error
import zipfile
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Bar
from data.store import ParquetBackend
from tests.helpers_engine import stock
from tools.estudio_directivos import (
    MIN_VALUE,
    Market,
    Result,
    Trade,
    download,
    load_market,
    load_trades,
    main,
    passes,
    quarters,
    read_trades,
    report,
    save_trades,
    signals,
    without_routine,
)

MONDAY = date(2015, 6, 1)
LATER = MONDAY + timedelta(days=5)


def _tsv(columns: str, rows: Sequence[str]) -> str:
    return "\n".join(line.replace("|", "\t") for line in (columns, *rows)) + "\n"


def _zip(submissions: Sequence[str], owners: Sequence[str], trades: Sequence[str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "SUBMISSION.tsv",
            _tsv("ACCESSION_NUMBER|FILING_DATE|PERIOD_OF_REPORT|DOCUMENT_TYPE|ISSUERCIK|ISSUERNAME", submissions),
        )
        archive.writestr(
            "REPORTINGOWNER.tsv",
            _tsv("ACCESSION_NUMBER|RPTOWNERCIK|RPTOWNERNAME|RPTOWNER_RELATIONSHIP|RPTOWNER_TITLE", owners),
        )
        archive.writestr(
            "NONDERIV_TRANS.tsv",
            _tsv(
                "ACCESSION_NUMBER|SECURITY_TITLE|TRANS_DATE|TRANS_CODE|EQUITY_SWAP_INVOLVED|TRANS_SHARES|"
                "TRANS_PRICEPERSHARE|TRANS_ACQUIRED_DISP_CD",
                trades,
            ),
        )
    return buffer.getvalue()


def _buy(symbol: str = "AAA", filed: date = MONDAY, owner: str = "1", boss: bool = False, value: float = 3e4) -> Trade:
    return Trade(symbol, filed, filed - timedelta(days=1), owner, boss, "P", value)


def _weekdays(count: int, first: date = MONDAY) -> list[date]:
    days = (first + timedelta(days=i) for i in range(count * 2))
    return [d for d in days if d.weekday() < 5][:count]


def test_solo_cuentan_compras_y_ventas_en_bolsa_de_directivos() -> None:
    def row(accession: str, text: str = "Common Stock|01-JUN-2015|P|0|100|10|A") -> str:
        return f"{accession}|{text}"

    ok = [f"{a}|02-JUN-2015|01-JUN-2015|4|0000320193|APPLE INC" for a in ("a1", "a2", "a4", "a5", "a6", "a7", "a8")]
    content = _zip(
        [
            *ok,
            "a3|02-JUN-2015|01-JUN-2015|4/A|320193|APPLE INC",  # corrección de otro ya contado
            "a9|02-JUL-2015|01-JUN-2015|4|320193|APPLE INC",  # presentado un mes tarde
            "b1|02-JUN-2015|01-JUN-2015|4|999|OTRA",  # no es una empresa del bot
        ],
        [
            "a1|11|Uno|TenPercentOwner|",
            "a1|12|Dos|Officer,Director|Chairman & CEO",
            "a2|13|Tres|TenPercentOwner|",  # solo accionista
            *(f"{a}|14|Cuatro|Director|" for a in ("a3", "a4", "a5", "a6", "a7", "a8", "a9", "b1")),
        ],
        [
            row("a1"),
            row("a1", "Common Stock|02-JUN-2015|P|0|50|12|A"),  # mismo formulario: se suma
            row("a1", "Common Stock|02-JUN-2015|S|false|10|12|D"),
            row("a2"),
            row("a3"),
            row("a4", "Common Stock|01-JUN-2015|M|0|100|10|A"),  # opciones, no es una compra en bolsa
            row("a5", "Series B Preferred Stock|01-JUN-2015|P|0|100|10|A"),
            row("a6", "Common Stock|01-JUN-2015|P|1|100|10|A"),  # con un swap
            row("a7", "Common Stock|01-JUN-2015|P|0|100||A"),  # sin precio
            row("a8", "Common Stock|31-FEB-2015|P|0|100|10|A"),  # fecha imposible
            row("a9"),
            row("b1"),
            "a1|Common Stock",  # fila cortada
        ],
    )
    trades = read_trades(content, {320193: "AAPL"})
    day = date(2015, 6, 2)
    assert trades == [Trade("AAPL", day, day, "12", True, "P", 1600.0), Trade("AAPL", day, day, "12", True, "S", 120.0)]


def test_descarga_una_vez_por_trimestre_y_avisa_del_que_falta(tmp_path: Path) -> None:
    content = _zip(
        ["a1|02-JUN-2006|01-JUN-2006|4|7|EMPRESA"],
        ["a1|12|Dos|Officer|CFO"],
        ["a1|Common Stock|01-JUN-2006|P|0|100|10|A"],
    )
    asked: list[str] = []

    def http_get(url: str) -> bytes:
        asked.append(url)
        if url.endswith("company_tickers.json"):
            return json.dumps({"0": {"cik_str": 7, "ticker": "BRK-B"}, "1": {"cik_str": 7, "ticker": "BRK-A"}}).encode()
        if "2006q1" in url or ("2006q2" in url and "structureddata" in url):
            raise urllib.error.HTTPError(url, 404, "no está", None, None)  # type: ignore[arg-type]
        return content

    until = date(2006, 11, 3)
    assert list(quarters(until)) == [(2006, 1), (2006, 2), (2006, 3)]
    assert download(tmp_path, ["BRK.B", "BRK.A", "ZZZ"], until, http_get, pause=0) == ["2006q1"]
    trades = load_trades(tmp_path)
    assert [(t.symbol, t.filed, t.boss, t.value) for t in trades] == [("BRK.B", date(2006, 6, 2), True, 1000.0)] * 2
    asked.clear()
    assert download(tmp_path, ["BRK.B"], until, http_get, pause=0) == ["2006q1"]
    assert not any("q2" in url or "q3" in url for url in asked)

    def forbidden(url: str) -> bytes:
        raise urllib.error.HTTPError(url, 403, "prohibido", None, None)  # type: ignore[arg-type]

    with pytest.raises(urllib.error.HTTPError):  # un bloqueo no se confunde con «sin publicar»
        download(tmp_path / "otra", ["BRK.B"], until, forbidden, pause=0)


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
    save_trades(tmp_path / "form4_2015q2.json", [_buy()])
    out = tmp_path / "informe.md"
    assert main(["--datos", str(tmp_path), "--salida", str(out), "--final", "compra:5"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "| compra | 5 | 1 | +0 | -55 |" in text
    assert "**No pasa ninguna.**" in text
    assert "Tramo precintado (desde 2023), compra:5" in text
    assert text.strip() in capsys.readouterr().out
    assert "precintado" not in report(load_market(backend), signals([_buy()], ["AAA"]), 55.0)
