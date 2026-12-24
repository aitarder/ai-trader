"""Pantalla «Por qué» (``product_api/justificaciones.py``): compras, ventas, descartes y holdeos explicados."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.contracts import (
    AssetClass,
    DecisionRecord,
    Direction,
    Fill,
    Horizon,
    Instrument,
    RiskDecision,
    RiskVerdict,
    Signal,
    TradeProposal,
)
from engine.journal import JsonlJournal, Note
from product_api import justificaciones as jus
from product_api.app import ApiSettings, create_app
from tests.test_portfolio_ml_weights import T0

AAPL = Instrument("AAPL", AssetClass.STOCK)
MSFT = Instrument("MSFT", AssetClass.STOCK)
REASON = (
    "long: votación +0.420 → p=0.700 [tsmom_v1+trend_v2=+0.80×0.60]; Monte Carlo medium p=0.580 "
    "(media +1.20%, stop 18% de caminos); stop 3.70%; costes ida y vuelta 0.100%"
)


def sig(sid: str, direction: Direction, inst: Instrument = AAPL, strength: float = 0.8) -> Signal:
    return Signal(sid, inst, T0, direction, strength, 1.0, Horizon.MEDIUM, f"motivo de {sid}")


def rec(
    inst: Instrument,
    direction: Direction,
    *,
    at_h: float = 0,
    qty: float = 10.0,
    price: float = 100.0,
    reason: str = REASON,
    decision: RiskDecision = RiskDecision.APPROVE,
    reasons: tuple[str, ...] = ("ok",),
    signals: tuple[Signal, ...] = (),
) -> DecisionRecord:
    at = T0 + timedelta(hours=at_h)
    stop = 0.0 if direction is Direction.FLAT else 0.037
    frac = 0.0 if direction is Direction.FLAT else 0.005
    p = TradeProposal(inst, at, direction, 0.58, frac, stop, signals, reason)
    v = RiskVerdict(p, decision, qty, reasons, 1.0)
    return DecisionRecord(at, v, "paper", notes=f"{inst.symbol} x → y {qty:g} @ ~{price:g} (p=0.58); {reason}")


def write(tmp: Path, records: list[DecisionRecord], fills: list[Fill], notes: Sequence[Note] = ()) -> Path:
    path = tmp / "j.jsonl"
    j = JsonlJournal(path)
    for r in records:
        j.record(r)
    for f in fills:
        j.record_fill(f, "paper")
    for n in notes:
        j.record_note(n, "paper")
    j.close()
    return path


def status(tmp: Path, positions: list[dict[str, object]]) -> Path:
    path = tmp / "status.json"
    as_of = (T0 + timedelta(days=3)).isoformat()
    path.write_text(json.dumps({"as_of": as_of, "positions": positions}), encoding="utf-8")
    return path


def test_compra_con_votos_probabilidad_stop_y_resultado(tmp_path: Path) -> None:
    signals = (sig("tsmom_v1", Direction.LONG), sig("trend_v2", Direction.LONG), sig("breakout_v1", Direction.SHORT))
    entry = rec(AAPL, Direction.LONG, signals=signals)
    exit_ = rec(AAPL, Direction.FLAT, at_h=30, reason="cerrar posición larga: la votación se vuelve en contra (x)")
    fills = [Fill(AAPL, T0 + timedelta(hours=1), 10, 100.0, 1.0), Fill(AAPL, T0 + timedelta(hours=31), -10, 105.0, 1.0)]
    out = jus.justifications(write(tmp_path, [entry, exit_], fills), tmp_path / "no.json")

    assert out["conteo"] == {"compra": 1, "venta": 1, "no_entra": 0, "mantener": 0}
    venta, compra = out["eventos"]  # lo más reciente primero
    assert compra["tipo"] == "compra" and compra["accion"] == "abrir largo"
    assert compra["que"] == "Compró 10 acciones de AAPL a unos 100,00 $ (≈1.000,00 $)."
    assert [f["estrategia"] for f in compra["a_favor"]] == ["Tsmom v1", "Trend v2"]
    assert compra["en_contra"][0]["que_mira"].startswith("detecta cuándo el precio rompe")
    texto = " ".join(compra["puntos"])
    assert "unas 6 de cada 10" in texto and "58 %" in texto
    assert "tocaba el stop en 18 %" in texto and "hasta unos 96,30 $" in texto
    assert compra["resultado"]["neto"] == pytest.approx(48.0)  # +50 bruto − 2 de costes
    assert compra["resultado"]["texto"].startswith("Ganó 48,00 $ después de costes")

    assert venta["tipo"] == "venta" and venta["accion"] == "cambio de opinión"
    assert venta["que"].startswith("Vendió 10 acciones de AAPL")


def test_corto_stop_en_broker_y_bloqueada(tmp_path: Path) -> None:
    short = rec(MSFT, Direction.SHORT, price=420.0, qty=4, signals=(sig("trend_v2", Direction.SHORT, MSFT),))
    blocked = rec(
        AAPL,
        Direction.LONG,
        at_h=2,
        qty=0,
        decision=RiskDecision.BLOCK,
        reasons=("volatilidad de cartera 13,6 % > 10 %",),
    )
    stop_note = Note(T0 + timedelta(hours=5), "stop fixed ejecutado en el broker: +4 a 431.29", MSFT)
    path = write(tmp_path, [short, blocked], [Fill(MSFT, T0 + timedelta(minutes=5), -4, 420.0, 1.0)], [stop_note])
    out = jus.justifications(path, tmp_path / "no.json")

    stop, no, corto = out["eventos"]
    assert corto["tipo"] == "venta" and corto["accion"] == "abrir corto"
    assert "Gana si el precio baja" in corto["puntos"][0]
    assert no["tipo"] == "no_entra" and "volatilidad de cartera" in no["puntos"][1]
    assert stop["tipo"] == "compra" and stop["accion"] == "stop"
    assert stop["que"] == "Recompró 4 acciones de MSFT a 431,29 $."
    assert jus.justifications(path, tmp_path / "no.json", "no_entra")["total"] == 1
    with pytest.raises(ValueError):
        jus.justifications(path, tmp_path / "no.json", "otro")


def test_salida_parcial_y_stop_del_motor(tmp_path: Path) -> None:
    entry = rec(AAPL, Direction.LONG)
    partial = rec(AAPL, Direction.FLAT, at_h=5, qty=5, reason="salida parcial 1/2: cierre 104 cruza 104; se cierran 5")
    stop = rec(AAPL, Direction.FLAT, at_h=9, qty=5, reason="stop: cierre 99 cruza 100 (fixed, precio medio 100)")
    out = jus.justifications(write(tmp_path, [entry, partial, stop], []), tmp_path / "no.json")
    acciones = [e["accion"] for e in out["eventos"]]
    assert acciones == ["stop", "salida parcial", "abrir largo"]
    assert all(e["tipo"] == "venta" for e in out["eventos"][:2])


def test_una_orden_rechazada_no_sale_como_compra(tmp_path: Path) -> None:
    """16-12: IBKR rechazó los ETF (Error 201) y la pantalla decía «Vendió en corto … de SPY»."""
    spy = Instrument("SPY", AssetClass.ETF)
    short = rec(spy, Direction.SHORT, signals=(sig("trend_v2", Direction.SHORT, spy),))
    entry = rec(AAPL, Direction.LONG, at_h=1)
    exit_ = rec(AAPL, Direction.FLAT, at_h=2, reason="cerrar posición larga: la votación se vuelve en contra (x)")
    again = rec(AAPL, Direction.FLAT, at_h=3, reason="cerrar posición larga: la votación se vuelve en contra (x)")

    def note(at_h: float, message: str, inst: Instrument) -> Note:
        return Note(T0 + timedelta(hours=at_h), message, inst)

    notes = [
        note(0.1, "entrada short cancelada o rechazada por el broker sin ejecutarse; se devuelve su hueco", spy),
        note(2, "orden no enviada, el broker no la acepta: sin precio", AAPL),
        note(2.1, "cierre (FLAT) cancelado o rechazado por el broker: la posición sigue abierta", AAPL),
    ]
    out = jus.justifications(write(tmp_path, [short, entry, exit_, again], [], notes), tmp_path / "no.json")
    assert out["conteo"] == {"compra": 1, "venta": 1, "no_entra": 2, "mantener": 0}
    venta, no_cerro, compra, rechazada = out["eventos"]
    assert rechazada["que"].startswith("No vendió en corto SPY") and rechazada["a_favor"]
    assert "cancelada o rechazada" in rechazada["puntos"][0]
    assert no_cerro["que"].startswith("No cerró AAPL") and "sin precio" in no_cerro["puntos"][0]
    assert compra["que"].startswith("Compró 10") and venta["que"].startswith("Vendió 10")


def test_textos_en_singular_y_stop_que_acompana(tmp_path: Path) -> None:
    entry = rec(AAPL, Direction.LONG, signals=(sig("trend_v2", Direction.LONG),))
    stop = rec(AAPL, Direction.FLAT, at_h=9, reason="stop: cierre 109 cruza 110 (trailing, precio medio 100, x)")
    out = jus.justifications(write(tmp_path, [entry, stop], []), tmp_path / "no.json")
    salida, compra = out["eventos"]
    assert "1 estrategia votó a que sube y ninguna en contra." in compra["puntos"]
    assert "acompaña al precio" in salida["titular"] and "en contra hasta" not in salida["titular"]


def test_mantener_no_mezcla_con_la_operacion_anterior(tmp_path: Path) -> None:
    """Los «cambios recientes» de una posición nueva enseñaban las parciales de la anterior en el mismo valor."""
    old, new = rec(AAPL, Direction.LONG), rec(AAPL, Direction.LONG, at_h=48)
    notes = [
        Note(T0 + timedelta(hours=5), "salida parcial 1/2 ejecutada", AAPL),
        Note(T0 + timedelta(hours=50), "stop subido a la entrada", AAPL),
    ]
    path = write(tmp_path, [old, new], [], notes)
    st = status(tmp_path, [{"symbol": "AAPL", "quantity": 10, "avg_price": 100.0, "last_price": 103.0, "stop": 96.3}])
    (h,) = jus.justifications(path, st)["mantener"]
    assert h["cambios_recientes"] == ["stop subido a la entrada"]
    assert "apostando a que sube" in h["puntos"][0]


def test_mantener_explica_por_que_sigue_abierta(tmp_path: Path) -> None:
    entry = rec(AAPL, Direction.LONG, signals=(sig("tsmom_v1", Direction.LONG),))
    path = write(tmp_path, [entry], [Fill(AAPL, T0 + timedelta(hours=1), 10, 100.0, 1.0)])
    st = status(tmp_path, [{"symbol": "AAPL", "quantity": 10, "avg_price": 100.0, "last_price": 103.0, "stop": 96.3}])
    out = jus.justifications(path, st)

    (h,) = out["mantener"]
    assert h["lado"] == "largo" and h["cambio"] == pytest.approx(0.03)
    assert "va +3,00 %" in h["que"] and "+30,00 $" in h["que"]
    assert "Tsmom v1" in h["puntos"][0] and "58 %" in h["puntos"][0]
    porque = " ".join(h["por_que_sigue"])
    assert "no ha tocado el stop (96,30 $)" in porque and "6,5 %" in porque
    assert "Abierta hace 3 días" in porque and "medio (días o semanas)" in porque
    assert len(h["cuando_sale"]) == 4
    assert out["conteo"]["mantener"] == 1


def test_mantener_sin_decision_ni_stop(tmp_path: Path) -> None:
    st = status(tmp_path, [{"symbol": "XOM", "quantity": -13, "avg_price": 145.8, "last_price": 140.0, "stop": None}])
    (h,) = jus.justifications(tmp_path / "vacio.jsonl", st)["mantener"]
    assert h["lado"] == "corto" and h["cambio"] > 0  # un corto gana si baja
    assert "No hay decisión de entrada" in h["puntos"][0]
    assert "aún no tiene un stop" in h["por_que_sigue"][0]


def test_endpoint(tmp_path: Path) -> None:
    write(tmp_path, [rec(AAPL, Direction.LONG)], [])
    st = ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", runs_dir=tmp_path / "runs")
    c = TestClient(create_app(st))
    body = c.get("/justificaciones").json()
    assert body["total"] == 1 and body["eventos"][0]["simbolo"] == "AAPL" and body["mantener"] == []
    assert c.get("/justificaciones", params={"tipo": "venta"}).json()["total"] == 0
    assert c.get("/justificaciones", params={"tipo": "x"}).status_code == 422
