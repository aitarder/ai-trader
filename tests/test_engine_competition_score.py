"""Clasificación de la competición: orden, cuentas y cuándo se puede decir que alguien gana de verdad."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from core.contracts import AssetClass, Fill, Instrument
from engine.competition_score import CLEAR_T, Entry, lead_t, max_drawdown, scoreboard
from engine.journal import fill_to_dict, instrument_to_dict
from engine.paper_twin import TwinProfile

NOW = datetime(2026, 12, 25, 22, 0, tzinfo=UTC)
START = date(2026, 11, 2)
AAA = Instrument("AAA", AssetClass.STOCK)


def entry(name: str, returns: list[float], trades: int = 0, capital: float = 10_000.0) -> Entry:
    equity, days = capital, []
    for n, r in enumerate(returns):
        equity *= 1 + r
        days.append({"dia": (START + timedelta(days=n)).isoformat(), "equity": equity})
    fills = []
    for n in range(trades):
        at = datetime(2026, 11, 2, 15, 0, tzinfo=UTC) + timedelta(hours=n)
        fills += [Fill(AAA, at, 1.0, 100.0, 0.5), Fill(AAA, at + timedelta(minutes=30), -1.0, 102.0 - n % 2 * 4, 0.5)]
    broker: dict[str, Any] = {"fills": [fill_to_dict(f) for f in fills], "holdings": []}
    return TwinProfile(name, label=name.upper()), capital, days, broker


def board(*entries: Entry) -> dict[str, Any]:
    return scoreboard(entries, now=NOW, benchmark={}, paper={})


def test_sin_empezar() -> None:
    data = scoreboard([(TwinProfile("a"), 10_000.0, [], None)], now=NOW, benchmark={}, paper={})
    assert data["veredicto"] == "sin_empezar" and data["perfiles"][0]["rentabilidad"] == 0 and data["desde"] is None


def test_orden_por_rentabilidad_y_cuentas() -> None:
    data = board(entry("a", [0.01, -0.02]), entry("b", [0.0, 0.03], trades=3, capital=500.0))
    first, second = data["perfiles"]
    assert (first["id"], second["id"]) == ("b", "a")
    assert first["rentabilidad"] == pytest.approx(0.03) and first["hoy"] == pytest.approx(0.03)
    assert (first["operaciones"], first["ganadoras"]) == (3, 2) and first["costes"] == pytest.approx(3.0)
    assert second["caida_maxima"] == pytest.approx(0.02)
    assert [p["valor"] for p in first["curva"]] == pytest.approx([100.0, 103.0])
    assert "Aún es pronto" in data["texto"] and "«B»" in data["texto"] and "+3,00 %" in data["texto"]


def test_abiertas_y_todos_pierden() -> None:
    one = entry("a", [-0.01])
    holding = {"instrument": instrument_to_dict(AAA), "quantity": -3.0, "avg_price": 100.0, "last": 98.0}
    data = board((one[0], one[1], one[2], {"fills": [], "holdings": [holding]}), entry("b", [-0.02]))
    assert data["perfiles"][0]["abiertas"] == [{"simbolo": "AAA", "cantidad": -3.0, "entrada": 100.0, "precio": 98.0}]
    assert "ninguno gana dinero" in data["texto"]


def test_empate_y_sin_operaciones() -> None:
    assert "ninguna versión ha hecho operaciones" in board(entry("a", [0.0]), entry("b", [0.0]))["texto"]
    assert "empate" in board(entry("a", [0.01], trades=1), entry("b", [0.01], trades=1))["texto"]


def test_solo_es_claro_con_ventaja_dificil_de_explicar_por_suerte() -> None:
    noisy = [0.01 if n % 2 else -0.009 for n in range(30)]
    steady = [0.002 + (0.001 if n % 3 else -0.001) for n in range(30)]
    flat = [0.0] * 30
    lucky = board(entry("a", noisy, trades=25), entry("b", flat, trades=25))
    assert lucky["veredicto"] == "puede_ser_suerte"
    clear = board(entry("a", steady, trades=25), entry("b", flat, trades=25))
    assert clear["veredicto"] == "claro"
    assert (lead_t(entry("a", steady), entry("b", flat)) or 0) > CLEAR_T
    few = board(entry("a", steady, trades=5), entry("b", flat, trades=25))  # pocas operaciones: aún no
    assert few["veredicto"] == "pronto"


def test_referencias_desde_el_dia_anterior() -> None:
    closes = {START - timedelta(days=1): 200.0, START: 202.0, START + timedelta(days=9): 1.0}
    data = scoreboard([entry("a", [0.0, 0.0])], now=NOW, benchmark=closes, paper={START: 9_000.0})
    assert data["referencias"][0]["curva"] == [{"dia": START.isoformat(), "valor": pytest.approx(101.0)}]
    assert data["referencias"][1]["curva"] == []  # sin valor anterior al inicio no hay con qué comparar


def test_caida_maxima() -> None:
    assert max_drawdown([100, 120, 90, 130]) == pytest.approx(0.25) and max_drawdown([]) == 0
