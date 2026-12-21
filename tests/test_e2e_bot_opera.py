"""E2E: una instalación NUEVA (``config/*.example.yaml`` tal cual, sin archivo de aprobaciones) opera sola y abre
operaciones, pasando por el mismo camino que el motor en vivo (``LiveSession`` → ``Engine.step`` → ``risk/`` →
``IbkrBroker`` contra un IBKR falso con mercado). Las velas son sintéticas y de semilla fija (``tools.simulacro``).
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from core.contracts import Direction, RiskDecision
from risk.trade_limit import DailyEntryLimit
from tools.simulacro import Simulacro, generate_market

CAPITAL = 10_000.0


@pytest.fixture(autouse=True)
def _quiet() -> Any:
    logging.disable(logging.WARNING)
    yield
    logging.disable(logging.NOTSET)


@pytest.fixture(scope="module")
def alcista() -> Simulacro:
    return Simulacro(days=10, scenario="alcista", seed=7).run()


@pytest.fixture(scope="module")
def bajista() -> Simulacro:
    return Simulacro(days=14, scenario="bajista", seed=7).run()


def _signature(sim: Simulacro, until: datetime | None = None) -> list[tuple[str, str, str, float]]:
    return [
        (
            r.decided_at.isoformat(),
            r.verdict.proposal.instrument.symbol,
            r.verdict.proposal.direction.value,
            r.verdict.approved_quantity,
        )
        for r in sim.journal.decisions
        if until is None or r.decided_at < until
    ]


def test_abre_varias_entradas_en_un_mercado_con_tendencias(alcista: Simulacro) -> None:
    assert not alcista.step_errors
    longs = [r for r in alcista.entries() if r.verdict.proposal.direction is Direction.LONG]
    # #49: como mucho 2 posiciones abiertas en el mismo sentido, así que en un mercado alcista entran menos a la vez
    assert len(alcista.entries()) >= 3
    assert len(longs) >= 3
    # y las abre de verdad en el broker: cada entrada aprobada tiene su orden de mercado y su ejecución
    opened = [e for e in alcista.client.log if e.order_type == "MKT"]
    assert len(opened) >= len(alcista.entries())


def test_abre_algun_corto_en_un_mercado_bajista(bajista: Simulacro) -> None:
    assert not bajista.step_errors
    shorts = [r for r in bajista.entries() if r.verdict.proposal.direction is Direction.SHORT]
    assert shorts, "con allow_short: true y un mercado bajista tiene que abrir algún corto"
    assert any(r.side == "corto" for r in bajista.rounds())


def test_cada_entrada_paso_por_risk_y_lleva_su_stop_en_el_broker(alcista: Simulacro) -> None:
    approved = {(r.verdict.proposal.instrument.symbol, r.decided_at) for r in alcista.entries()}
    # toda orden que abre posición sale de una decisión que risk/ aprobó (nada llega al broker sin pasar por él)
    opening = [o for o in alcista.client.placed if o.order_type == "MKT" and o.order_ref]
    entries_by_symbol: dict[str, int] = {}
    for sym, _ in approved:
        entries_by_symbol[sym] = entries_by_symbol.get(sym, 0) + 1
    placed_by_symbol: dict[str, int] = {}
    for o in opening:
        placed_by_symbol[o.contract.symbol] = placed_by_symbol.get(o.contract.symbol, 0) + 1
    for sym, n in placed_by_symbol.items():
        exits = sum(
            1
            for r in alcista.journal.decisions
            if r.verdict.proposal.instrument.symbol == sym
            and r.verdict.proposal.direction is Direction.FLAT
            and r.verdict.decision is not RiskDecision.BLOCK
        )
        assert n <= entries_by_symbol.get(sym, 0) + exits, f"{sym}: órdenes sin decisión aprobada de risk/"
    # cada entrada ejecutada dejó un stop vivo (STP o TRAIL) en el broker, de la cantidad entrada
    stops = [o for o in alcista.client.placed if o.order_type in ("STP", "TRAIL")]
    entries_filled = [e for e in alcista.client.log if e.order_type == "MKT"]
    assert stops and len(stops) >= len(entries_filled) - len(alcista.open_positions())
    for held_symbol in alcista.open_positions():
        live = [
            o
            for o in alcista.client.orders.values()
            if o.request.contract.symbol == held_symbol
            and o.request.order_type in ("STP", "TRAIL")
            and not o.status.is_terminal
        ]
        assert live, f"{held_symbol}: posición abierta sin stop vivo en el broker"


def test_riesgo_por_operacion_entre_1_y_2_por_ciento_salvo_recortes(alcista: Simulacro, bajista: Simulacro) -> None:
    for sim in (alcista, bajista):
        for r in sim.entries():
            p, v = r.verdict.proposal, r.verdict
            # lo que pide el director, antes de recortes de risk/: entre 1 % y 2 % (decisiones #35, #43)
            if "calendario" not in p.reason:  # el día de un evento macro el riesgo baja a la mitad (S36)
                assert 0.0099 <= p.proposed_fraction <= 0.0201, p.reason
            # lo que acaba arriesgando: nunca más del 2 % del capital más los costes estimados
            price = float(r.notes.split("@ ~")[1].split()[0])
            risked = v.approved_quantity * price * p.stop_distance / CAPITAL
            assert risked <= 0.02 + v.estimated_costs / CAPITAL + 1e-6
            if v.decision is RiskDecision.APPROVE:  # nada lo recortó: arriesga ≈ lo pedido (≥ ~1 %)
                assert risked >= 0.0095 - v.estimated_costs / CAPITAL


def test_nunca_mas_de_20_entradas_al_dia_y_el_techo_de_risk_manda() -> None:
    def greedy(session: Any) -> None:  # sin presupuesto del director ni pausa: que quiera entrar todo lo posible
        d = session.engine.director
        d.params = replace(
            d.params,
            min_probability=0.5,
            full_probability=0.51,
            daily_budget=replace(d.params.daily_budget, enabled=False),
        )
        session.engine.config = replace(session.engine.config, reentry_cooldown_hours=0)

    sim = Simulacro(days=6, scenario="alcista", seed=7, config_hook=greedy).run()
    risk: Any = sim.session.engine.risk
    assert risk.entry_limit.max_entries == 20  # #49
    per_day: dict[Any, int] = {}
    for r in sim.entries():
        per_day[r.decided_at.date()] = per_day.get(r.decided_at.date(), 0) + 1
    assert per_day and max(per_day.values()) <= 20

    def tight(session: Any) -> None:
        greedy(session)
        session.engine.risk.entry_limit = DailyEntryLimit(2)

    cut = Simulacro(days=6, scenario="alcista", seed=7, config_hook=tight).run()
    per_day = {}
    for r in cut.entries():
        per_day[r.decided_at.date()] = per_day.get(r.decided_at.date(), 0) + 1
    assert max(per_day.values()) == 2
    assert any("tope diario" in reason for r in cut.blocked() for reason in r.verdict.reasons)


def test_para_de_abrir_tras_perder_el_3_por_ciento_en_el_dia(alcista: Simulacro) -> None:
    base = alcista.entries()
    days = sorted({r.decided_at.astimezone(UTC).date() for r in base})
    day = days[len(days) // 2]  # un día en el que el bot sí entra
    assert any(r.decided_at.astimezone(UTC).date() == day for r in base)
    sim = Simulacro(days=10, scenario="alcista", seed=7)
    while not sim.done and sim.now_bar.astimezone(UTC).date() < day:
        sim.step_bar()
    before = len(sim.entries())
    ledger = sim.session.broker._ledger  # una pérdida del 3,5 % (p. ej. un hueco de apertura contra las posiciones)
    assert ledger.cash is not None
    ledger.cash -= 0.035 * CAPITAL
    while not sim.done and sim.now_bar.astimezone(UTC).date() == day:
        sim.step_bar()
    assert len(sim.entries()) == before, "no debe abrir nada nuevo el día que ya perdió el 3 %"
    assert any("pérdida diaria" in reason for r in sim.blocked() for reason in r.verdict.reasons)
    sim.run_days(2)  # al día siguiente vuelve a poder abrir
    assert len(sim.entries()) >= before


def test_parar_todo_cierra_todo_y_no_abre_nada(alcista: Simulacro) -> None:
    sim = Simulacro(days=10, scenario="alcista", seed=7)
    while not sim.done and not sim.open_positions():
        sim.step_bar()
    assert sim.open_positions(), "el simulacro tenía que haber abierto alguna posición"
    sim.send_command("kill_switch_on", {"reason": "Parar todo (prueba E2E)"})
    for _ in range(4):
        sim.step_bar()
    assert sim.open_positions() == {}, "Parar todo cierra todas las posiciones"
    assert not [
        o for o in sim.client.orders.values() if o.request.order_type in ("STP", "TRAIL") and not o.status.is_terminal
    ]
    n = len(sim.entries())
    sim.run_days(3)
    assert len(sim.entries()) == n and sim.open_positions() == {}
    assert sim.session.engine.kill_switch.active


def test_el_estado_sobrevive_a_un_reinicio_a_mitad_de_dia() -> None:
    reference = Simulacro(days=6, scenario="alcista", seed=7).run()
    sim = Simulacro(days=6, scenario="alcista", seed=7)
    while not sim.done and not sim.open_positions():
        sim.step_bar()
    sim.step_bar()
    held = sim.open_positions()
    sim.restart()  # como cerrar y abrir el motor a mitad de día
    sim.step_bar()
    assert held.items() <= {**held, **sim.open_positions()}.items()
    sim.run()
    assert not sim.step_errors
    assert _signature(sim) == _signature(reference), "tras reiniciar tiene que decidir exactamente lo mismo"
    assert sim.open_positions() == reference.open_positions()


def test_sin_fugas_de_futuro() -> None:
    quiet = Simulacro(days=8, scenario="mixto", seed=7)
    cut_day = 4
    alt_market = generate_market(
        quiet.universe,
        days=8,
        warmup_days=quiet.warmup_days,
        scenario="mixto",
        seed=7,
        change_after_day=cut_day,
        alt_seed=99,
    )
    a = quiet.run()
    b = Simulacro(days=8, scenario="mixto", seed=7, market=alt_market).run()
    cut = a._times[
        a._warm
        + sum(1 for t in a._times[a._warm :] if t.astimezone(UTC).date() < a.market.days[a.warmup_days + cut_day])
    ]
    # el futuro es distinto en las dos velas guardadas, pero hasta ese momento el bot decide lo mismo
    assert a.market.bars["SPY"][-1] != b.market.bars["SPY"][-1]
    assert _signature(a, cut) == _signature(b, cut)
    assert _signature(a) != _signature(b)
    assert not a.step_errors and not b.step_errors


def test_el_presupuesto_diario_no_se_gasta_con_propuestas_descartadas(alcista: Simulacro, bajista: Simulacro) -> None:
    """Regresión: la pausa tras un stop, el calendario o un BLOCK de risk/ descartaban la entrada DESPUÉS de que el
    director la contara, y tres propuestas descartadas agotaban el presupuesto del día (el resto de activos ya no
    podía entrar). Ahora el contador del director es el de entradas que de verdad salieron."""
    for sim in (alcista, bajista):
        director: Any = sim.session.engine.director
        # el día del contador del director (puede ser posterior a la última entrada si ese día se descartó alguna)
        last_day = director._entries_day or sim.entries()[-1].decided_at.astimezone(UTC).date()
        real = sum(1 for r in sim.entries() if r.decided_at.astimezone(UTC).date() == last_day)
        counted = director._entries_today if director._entries_day == last_day else 0
        assert counted == real


def test_release_entry_devuelve_el_hueco_del_presupuesto() -> None:
    sim = Simulacro(days=1, scenario="alcista", seed=7)
    director: Any = sim.session.engine.director
    now = sim.now_bar
    instrument = sim.universe[0]
    director._count_entry(now)
    director._count_entry(now)
    director.release_entry(instrument, now)
    assert director._entries_today == 1
    director.release_entry(instrument, now)
    director.release_entry(instrument, now)  # nunca baja de 0
    assert director._entries_today == 0


def test_el_riesgo_medio_por_operacion_se_acerca_al_1_2_por_ciento(alcista: Simulacro, bajista: Simulacro) -> None:
    """S43 (decisión #45): con stops anchos (3×ATR, mínimo 2,5 %) y tope de ETF del 60 %, el riesgo real por operación
    ya no lo recorta el tope de exposición (antes 0,2-0,5 % de media). El límite que queda es el riesgo que propone el
    director (1-2 % según la confianza, a la mitad los días de datos macro) menos los costes: media ~0,7-0,9 %."""
    risks = [r.risk_pct for sim in (alcista, bajista) for r in sim.rounds() if r.risk_pct is not None]
    assert (
        len(risks) >= 8
    )  # con margen 1,5 (21 dic) salen 9: las entradas ya no las recorta el efectivo y son algo mayores
    assert 0.006 <= sum(risks) / len(risks) <= 0.02
    assert max(risks) <= 0.02 + 1e-9  # nunca más del 2 % (decisión #35)


def test_el_peor_gap_de_un_etf_no_pasa_del_3_por_ciento_del_capital(alcista: Simulacro, bajista: Simulacro) -> None:
    """S43: un -5 % de golpe (sin dar tiempo al stop) en una posición cuesta como mucho ~3 % del capital."""
    from core.config import load_config
    from risk.limits import RiskLimits

    limits = RiskLimits.from_dict(load_config("risk_limits"))
    assert limits.max_gross_exposure <= 2.0  # margen como mucho Reg T (2 × equity)
    assert limits.exposure_cap("etf") * 0.05 <= 0.03 + 1e-9
    assert limits.exposure_cap("stock") <= 0.25
    for sim in (alcista, bajista):
        for fill in sim.journal.fills:
            # El tope se mide al precio de la decisión y la orden se llena en la vela siguiente: hasta ~3 % de deriva.
            # Antes el efectivo recortaba estas entradas; con margen (21 dic) se ve, p. ej. GLD 28 × 218 = 61 %.
            assert abs(fill.quantity) * fill.price / sim.capital * 0.05 <= 0.031
