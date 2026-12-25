"""E2E: el paso a velas de 1 día (decisión #56) en la Navidad de 2026, con el motor de verdad.

Lo vive ``tests/helpers_dia_completo.py`` (escenario ``1d``) en un proceso aparte: el jueves 24 opera con velas de 15,
30 y 60 minutos y la bolsa cierra a las 13:00 de Nueva York; el viernes, festivo, se cambian los ajustes; el sábado se
reinicia con las órdenes en cola, y el lunes 28 abre la bolsa y vuelve a decidir por la noche.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.helpers_dia_completo import DAILY_EARNINGS, FOREIGN, MONDAY_OPEN, SWITCH, Day, live_through

FIRST_STEP = SWITCH + timedelta(minutes=7)  # con los ajustes nuevos, nada más volver a abrir el motor
MONDAY_NIGHT = datetime.fromisoformat("2026-12-28T22:00:00+00:00")  # las 17:00 de Nueva York


@pytest.fixture(scope="module")
def days(tmp_path_factory: pytest.TempPathFactory) -> Day:
    return live_through(tmp_path_factory.mktemp("surface"), "1d")


def _placed(days: Day, since: datetime, until: datetime, *kinds: str) -> list[dict[str, Any]]:
    """Órdenes de esos tipos enviadas a IBKR entre los dos momentos."""
    return [
        o for o in days.ibkr["orders"] if o["type"] in kinds and since <= datetime.fromisoformat(o["placed"]) < until
    ]


def test_ni_un_error_en_toda_la_navidad(days: Day) -> None:
    days.check_clean()
    status = json.loads((days.home / "engine_state" / "status.json").read_text(encoding="utf-8"))
    held = {symbol: quantity for symbol, quantity in days.ibkr["positions"].items() if symbol != FOREIGN}
    assert {p["symbol"]: p["quantity"] for p in status["positions"]} == held


def test_decide_una_vez_por_cierre_aunque_la_bolsa_este_cerrada(days: Day) -> None:
    """El viernes festivo decide con la vela del jueves; no repite tras el reinicio ni en la sesión del lunes."""
    at = [(datetime.fromisoformat(r["at"]), r["type"]) for r in days.journal if r["at"] >= SWITCH.isoformat()]
    assert [when for when, kind in at if kind == "equity" and when < MONDAY_OPEN] == [FIRST_STEP]
    evenings = {when for when, kind in at if kind == "decision"}
    assert len(evenings) == 2 and min(evenings) == FIRST_STEP
    assert MONDAY_NIGHT <= max(evenings) < MONDAY_NIGHT + timedelta(minutes=5)
    assert days.notes("análisis en directo: apagado")


def test_las_ordenes_esperan_a_la_apertura_y_su_stop_sale_al_momento(days: Day) -> None:
    queued = _placed(days, SWITCH, MONDAY_OPEN, "MKT")
    assert len(queued) >= 3 and {o["side"] for o in queued} == {"BUY", "SELL"}
    for order in queued:
        (fill,) = [f for f in days.ibkr["fills"] if f["symbol"] == order["symbol"] and f["type"] == "MKT"]
        assert datetime.fromisoformat(fill["at"]) == MONDAY_OPEN
    stops = _placed(days, MONDAY_OPEN, MONDAY_OPEN + timedelta(seconds=30), "STP", "TRAIL")
    opposite = {"BUY": "SELL", "SELL": "BUY"}
    assert sorted((o["symbol"], o["side"], o["quantity"]) for o in stops) == sorted(
        (o["symbol"], opposite[o["side"]], o["quantity"]) for o in queued
    )


def test_las_posiciones_de_antes_conservan_su_stop(days: Day) -> None:
    before = {o["symbol"] for o in _placed(days, datetime.min.replace(tzinfo=SWITCH.tzinfo), SWITCH, "STP", "TRAIL")}
    assert before
    changed = _placed(days, SWITCH, MONDAY_NIGHT, "STP", "TRAIL")
    assert not before & {o["symbol"] for o in changed}, "cambiar de velas no toca los stops de lo que ya estaba abierto"


def test_los_resultados_se_miran_para_el_dia_en_que_entra_la_orden(days: Day) -> None:
    """GOOGL da resultados el martes: el viernes aún faltan dos días de bolsa, pero la orden entraría el lunes."""
    symbol, _ = DAILY_EARNINGS
    notes = days.notes("no se abre nada nuevo en días de resultados")
    assert {who for _, who, _ in notes} == {symbol} and FIRST_STEP in {at for at, _, _ in notes}
    assert symbol not in {o["symbol"] for o in days.ibkr["orders"]}


def test_el_resumen_del_dia_sale_despues_de_decidir(days: Day) -> None:
    ((at, _, text),) = [n for n in days.notes("informe diario: 28-12")]
    assert at >= MONDAY_NIGHT + timedelta(minutes=20)
    opened, following = text.split("Para la próxima apertura")
    assert all(o["symbol"] in opened for o in _placed(days, SWITCH, MONDAY_OPEN, "MKT"))
    entries = {
        o["symbol"]
        for o in _placed(days, MONDAY_NIGHT, MONDAY_NIGHT + timedelta(hours=1), "MKT")
        if o["symbol"] not in days.ibkr["positions"]
    }
    assert entries and all(symbol in following for symbol in entries)
