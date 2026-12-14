"""S37: «Analizar este gráfico»: dibujos deterministas, point-in-time, con datos falsos."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

import pytest

from core.contracts import AssetClass, Bar, Instrument
from data.store import MemoryBackend
from engine_ai.client import LabUnavailableError
from events.fear import VIX
from events.regime import SPY
from product_api.analisis_grafico import analizar
from tests.helpers_events import us_business_days, vix_bars
from tests.helpers_strategies import T0

AAA = Instrument("AAA", AssetClass.STOCK, exchange="NYSE")
N = 400


def _wave(n: int = N, drift: float = 0.0015) -> list[float]:
    return [100.0 * (1 + drift) ** i * (1 + 0.05 * math.sin(i / 4)) for i in range(n)]


def _bars(instrument: Instrument, closes: list[float], step: timedelta = timedelta(days=1)) -> list[Bar]:
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        at = T0 + i * step
        out.append(Bar(instrument, at, at, prev, max(prev, c) * 1.004, min(prev, c) * 0.996, c, 1_000.0 + 50 * (i % 7)))
        prev = c
    return out


def _store(with_market: bool = True) -> MemoryBackend:
    store = MemoryBackend()
    store.save(AAA, _bars(AAA, _wave()))
    if with_market:
        days = us_business_days(date(2023, 1, 2), 830)
        spy = [100.0 * 1.0006**i * (1 + (0.004 if i % 2 else -0.004)) for i in range(830)]
        store.save(SPY, vix_bars(days, spy, instrument=SPY))
        store.save(VIX, vix_bars(days, [14.0 + 2 * math.sin(i / 9) for i in range(830)]))
    return store


def test_drawings_are_complete_and_deterministic() -> None:
    a, b = analizar(_store(), "AAA", "1d"), analizar(_store(), "AAA", "1d")
    assert a == b
    assert a["simbolo"] == "AAA" and a["marco"] == "1d" and a["texto_origen"] == "plantilla"
    assert a["niveles"], "debería haber niveles clave en una onda con muchos pivotes"
    assert all(n["bajo"] <= n["precio"] <= n["alto"] for n in a["niveles"])
    assert {n["tipo"] for n in a["niveles"]} <= {"soporte", "resistencia"}
    assert a["mercado"]["tipo"] in ("tendencia", "lateral", "panico")
    assert "Solo explica" in a["aviso"] and "Solo explica" in a["texto"]


def test_liquidity_is_unbroken_highs_and_lows_around_the_price() -> None:
    a = analizar(_store(), "AAA", "1d")
    close = a["ultimo_precio"]
    for x in a["liquidez"]:
        assert (x["lado"] == "buyside") == (x["precio"] > close)
        assert x["etiqueta"].lower().startswith(x["lado"])


def test_expected_path_is_a_median_from_the_last_close() -> None:
    a = analizar(_store(), "AAA", "1d")
    path = a["camino"]
    assert path is not None and path["puntos"][0] == {"paso": 0, "t": a["t_ultima"], "precio": a["ultimo_precio"]}
    assert len(path["puntos"]) == path["horizonte"] + 1
    assert [p["t"] for p in path["puntos"]][1] == a["t_ultima"] + a["paso_segundos"]


def test_idea_boxes_match_the_plan_or_say_there_is_none() -> None:
    a = analizar(_store(), "AAA", "1d")
    idea = a["idea"]
    if idea["hay"]:
        green, red = (next(c for c in a["cajas"] if c["tipo"] == t) for t in ("objetivo", "stop"))
        assert green["precio_desde"] == red["precio_desde"] == idea["entrada"]
        assert green["precio_hasta"] == idea["objetivo"] and red["precio_hasta"] == idea["stop"]
        assert green["etiqueta"].startswith("Objetivo +") and red["etiqueta"].startswith("Stop −")
        assert any(c["etiqueta"] == "Entrada" for c in a["cajas"])
    else:
        assert a["cajas"] == [] and idea["motivo"] and "no propone" in a["texto"]


def test_flat_market_has_no_idea() -> None:
    store = MemoryBackend()
    store.save(AAA, _bars(AAA, [100.0 + (i % 2) * 0.01 for i in range(120)]))
    a = analizar(store, "AAA", "1d")
    assert a["idea"]["hay"] is False and a["cajas"] == []


def test_missing_spy_and_vix_is_said_not_invented() -> None:
    a = analizar(_store(with_market=False), "AAA", "1d")
    assert a["mercado"]["tipo"] is None and "SPY" in a["mercado"]["motivo"]


def test_point_in_time_future_candles_do_not_enter() -> None:
    store = _store()
    full = analizar(store, "AAA", "1d")
    bars = store.load(AAA)
    cut = MemoryBackend()
    cut.save(AAA, bars[:-1])
    for inst in (SPY, VIX):
        cut.save(inst, store.load(inst))
    assert analizar(cut, "AAA", "1d")["t_ultima"] < full["t_ultima"]


def test_hourly_frame_needs_hourly_candles_and_daily_groups_them() -> None:
    with pytest.raises(ValueError, match="1 hora"):
        analizar(_store(), "AAA", "1h")
    store = MemoryBackend()
    store.save(AAA, _bars(AAA, _wave(24 * 40), timedelta(hours=1)))
    assert analizar(store, "AAA", "1h")["marco"] == "1h"
    daily = analizar(store, "AAA", "1d")
    assert daily["paso_segundos"] == 86_400


def test_unknown_instrument_and_frame() -> None:
    with pytest.raises(LookupError):
        analizar(_store(), "ZZZ", "1d")
    with pytest.raises(ValueError, match="marco"):
        analizar(_store(), "AAA", "5m")


def test_claude_only_explains_and_falls_back_to_the_template() -> None:
    seen: dict[str, Any] = {}

    def fake(prompt: str, context: dict[str, Any]) -> str:
        seen.update(prompt=prompt, context=context)
        return "Texto de Claude"

    a = analizar(_store(), "AAA", "1d", question="¿Qué ves?", explain=fake)
    assert a["texto"] == "Texto de Claude" and a["texto_origen"] == "claude"
    assert "No des órdenes" in seen["prompt"] and "¿Qué ves?" in seen["prompt"]
    assert "texto" not in seen["context"] and seen["context"]["niveles"] == a["niveles"]

    def broken(prompt: str, context: dict[str, Any]) -> str:
        raise LabUnavailableError("sin clave")

    b = analizar(_store(), "AAA", "1d", explain=broken)
    assert b["texto_origen"] == "plantilla" and b["niveles"] == a["niveles"]


def test_question_without_claude_is_answered_honestly() -> None:
    a = analizar(_store(), "AAA", "1d", question="¿Subirá?")
    assert "hace falta Claude" in a["texto"]


def test_endpoint() -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from product_api.analisis_grafico import add_routes

    app = FastAPI()
    store = _store()
    add_routes(app, lambda: store, [], lambda p, c: "Explicado")
    client = TestClient(app)
    r = client.get("/analisis/grafico/AAA?marco=1d")
    assert r.status_code == 200 and r.json()["texto_origen"] == "plantilla"
    r = client.get("/analisis/grafico/AAA?marco=1d&claude=1")
    assert r.json()["texto"] == "Explicado"
    assert client.get("/analisis/grafico/ZZZ").status_code == 404
    assert client.get("/analisis/grafico/AAA?marco=5m").status_code == 422
    assert client.get("/analisis/grafico/AAA?marco=1h").status_code == 422
