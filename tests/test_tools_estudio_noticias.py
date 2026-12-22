"""Estudio de noticias: sentido del titular, medida sin mirar el futuro y descarga histórica aparte."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Bar, Instrument
from events.news.store import NewsItem, NewsStore
from tests.helpers_engine import stock
from tools.estudio_noticias import Event, analyst_direction, download, events_from, lines, measure, report
from tools.probar_noticias_ibkr import Headline

START = datetime(2026, 11, 2, 15, tzinfo=UTC)


def _hourly(instrument: Instrument, closes: Sequence[float]) -> list[Bar]:
    out, previous = [], closes[0]
    for i, close in enumerate(closes):
        at = START + timedelta(hours=i)
        out.append(Bar(instrument, at, at, previous, max(previous, close), min(previous, close), close, 1e6))
        previous = close
    return out


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Apple upgraded to Buy at UBS; tgt lowered to $200", 1),
        ("Intel downgraded to Hold from Buy", -1),
        ("Microsoft tgt raised to $600 at Morgan Stanley", 1),
        ("Pfizer target lowered to $25", -1),
        ("Uber initiated with an Outperform", 0),
        ("Nike target raised at A, target cut at B", 0),
    ],
)
def test_sentido_del_titular(text: str, expected: int) -> None:
    assert analyst_direction(text) == expected


def test_entra_despues_de_la_noticia_y_resta_el_mercado() -> None:
    a, b = stock("AAA"), stock("BBB")
    # AAA salta en la vela 3 (la de la noticia) y luego sube un 10 % en la vela 6; BBB no se mueve.
    closes = [100.0] * 3 + [120.0] * 3 + [132.0] * 10
    bars = {"AAA": _hourly(a, closes), "BBB": _hourly(b, [50.0] * 16)}
    event = Event("AAA", START + timedelta(hours=2, minutes=30), 1)
    (o,) = measure([event], bars)
    assert o.before == pytest.approx(0.20)  # el salto no se puede cobrar
    assert o.after[1] == pytest.approx(0.10)  # de la apertura de la vela 4 en adelante
    assert 3 not in o.after  # faltan velas: no se rellena
    (down,) = measure([Event("AAA", event.at, -1)], bars)
    assert down.after[1] == pytest.approx(-0.10)


def test_almacen_descarga_e_informe(tmp_path: Path) -> None:
    class Api:
        def providers(self) -> Sequence[tuple[str, str]]:
            return [("BRFUPDN", "Analyst Actions")]

        def headlines(self, symbol: str, provider_codes: Sequence[str], count: int) -> Sequence[Headline]:
            if symbol == "BBB":
                raise RuntimeError("sin contrato")
            at = START + timedelta(hours=1)
            return [
                Headline(at, "BRFUPDN", "x1", "{K:0.9}AAA upgraded to Buy"),
                Headline(at, "BRFUPDN", "x2", "AAA initiated with a Hold"),
            ]

        def article(self, provider: str, article_id: str) -> str:
            return ""

    path = tmp_path / "historico.sqlite"
    store = NewsStore(path)
    assert download(Api(), ["AAA", "BBB"], store) == (2, ["BBB: RuntimeError: sin contrato"])
    assert download(Api(), ["AAA"], store) == (0, [])  # no se repite
    late = START + timedelta(hours=2)
    store.add(NewsItem("BRFUPDN:v", "ibkr", START, "AAA downgraded to Sell", "", ("AAA",)), late)
    store.close()
    now = START + timedelta(days=9)
    events, unclear = events_from(path, now, timedelta(minutes=15))
    assert unclear == 1
    # histórica: publicación + margen; grabada en vivo: la hora de llegada
    assert [(e.at, e.direction) for e in events] == [(START + timedelta(hours=1, minutes=15), 1), (late, -1)]
    assert events_from(path, START, timedelta(0)) == ([], 0)  # nada que aún no hubiera llegado
    bars = {s: _hourly(stock(s), [100.0 + i for i in range(20)]) for s in ("AAA", "BBB")}
    outcomes = measure(events, bars)
    text = report(lines(outcomes), outcomes, unclear)
    assert "Aún no se puede concluir nada" in text and "| subidas | 1 sesión(es) | 1 | 1 |" in text
    assert "No hay ninguna noticia" in report([], [], 0)
