"""Decisión #50: pausa por sentido tras 2 stops, stop que sigue al precio tras el parcial y días de resultados."""

from __future__ import annotations

import sys
import types
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import Direction, StopKind, TradeProposal
from engine.earnings_dates import BACK, DOWN, CachedEarningsDates, business_days_between, near_release, yahoo_fetch
from engine.journal import MemoryJournal
from engine.partial_exits import PartialState
from engine.runner import EngineConfig
from portfolio.trade_plan import PartialExit, PartialExitConfig, TradePlan, build_plan
from product_api.notificaciones import messages_from_entries
from tests.helpers_engine import T0, make_bars, stock
from tests.test_engine_live_analysis import make_session
from tests.test_engine_review import avail, sim_world

AAA, BBB, CCC = stock("AAA"), stock("BBB"), stock("CCC")


def _proposal(instrument: Any, direction: Direction, now: datetime) -> TradeProposal:
    return TradeProposal(
        instrument=instrument,
        created_at=now,
        direction=direction,
        probability=0.6,
        proposed_fraction=0.005,
        stop_distance=0.05,
        contributing_signals=(),
        reason="prueba",
    )


# ------------------------------------------------------------------ 1. pausa por sentido


def _engine(**config: Any) -> Any:
    bars = make_bars(AAA, [100.0] * 30)
    engine, _, journal = sim_world(bars, {}, [AAA])
    engine.config = replace(engine.config, **config)
    return engine, journal


def test_two_losing_stops_same_side_same_day_pause_that_side() -> None:
    engine, journal = _engine(direction_pause_stops=2)
    now = datetime(2026, 12, 17, 18, 0, tzinfo=UTC)  # 13:00 en Nueva York
    engine._state.stopped_out[BBB] = (now - timedelta(hours=3), Direction.SHORT)
    assert not engine._cooling_down(AAA, _proposal(AAA, Direction.SHORT, now), None, now)  # con 1 aún no
    engine._state.stopped_out[CCC] = (now - timedelta(hours=1), Direction.SHORT)
    assert engine._cooling_down(AAA, _proposal(AAA, Direction.SHORT, now), None, now)
    assert any("pausa por sentido" in n.message and "BBB, CCC" in n.message for n in journal.notes)
    assert not engine._cooling_down(AAA, _proposal(AAA, Direction.LONG, now), None, now)  # el otro sentido sí
    tomorrow = now + timedelta(days=1)
    assert not engine._cooling_down(AAA, _proposal(AAA, Direction.SHORT, tomorrow), None, tomorrow)


def test_direction_pause_off_and_validation() -> None:
    engine, _ = _engine(direction_pause_stops=0)
    now = datetime(2026, 12, 17, 18, 0, tzinfo=UTC)
    engine._state.stopped_out[BBB] = (now, Direction.SHORT)
    engine._state.stopped_out[CCC] = (now, Direction.SHORT)
    assert not engine._cooling_down(AAA, _proposal(AAA, Direction.SHORT, now), None, now)
    with pytest.raises(ValueError):
        EngineConfig(direction_pause_stops=-1)
    with pytest.raises(ValueError):
        EngineConfig.from_dict({"earnings_blackout_days": 1.5})
    cfg = EngineConfig.from_dict({"direction_pause_stops": 2, "earnings_blackout_days": 1})
    assert (cfg.direction_pause_stops, cfg.earnings_blackout_days) == (2, 1)


# ------------------------------------------------------------------ 2. stop que sigue al precio tras el parcial


def _plan(trail: bool) -> TradePlan:
    return TradePlan(
        instrument=AAA,
        created_at=T0,
        direction=Direction.LONG,
        entry=100.0,
        stop=95.0,
        target=130.0,
        stop_distance=0.05,
        target_distance=0.30,
        cost_fraction=0.001,
        reward_risk=5.0,
        partials=(PartialExit(at_price=105.0, at_r=1.0, close_fraction=0.5),),
        move_stop_to_breakeven=True,
        trail_after_partial=trail,
    )


def _run(trail: bool, steps: int | None = None) -> Any:
    # Entra a 100, +1R a 106 (vende la mitad), sube a 114 y cae a 107: con trailing sale cerca de 108,3.
    closes = [100.0] * 5 + [106.0, 110.0, 114.0, 114.0, 107.0, 107.0]
    engine, broker, journal = sim_world(
        make_bars(AAA, closes), {T0 + timedelta(days=3): Direction.LONG}, [AAA], broker_stops=True
    )
    engine.director.plans = {AAA: _plan(trail)}  # type: ignore[attr-defined]
    for i in range(len(closes) if steps is None else steps):
        engine.step(avail(i))
    return engine, broker, journal


def test_after_first_partial_the_stop_trails_the_price() -> None:
    engine, broker, journal = _run(True)
    entry, partial, stop = journal.fills
    assert stop.quantity == -(entry.quantity + partial.quantity)
    assert stop.price > 105.0  # asegura ganancia: sin trailing seguiría en la entrada
    assert any("sigue al precio" in n.message for n in journal.notes)


def test_without_trail_the_rest_keeps_the_breakeven_stop() -> None:
    engine, broker, journal = _run(False)
    assert len(journal.fills) == 2  # 107 no toca el stop en la entrada
    assert not any("sigue al precio" in n.message for n in journal.notes)


def test_plan_and_state_carry_the_trail_flag() -> None:
    cfg = PartialExitConfig.from_dict({"enabled": True, "trail_after_first": True})
    plan = build_plan(AAA, T0, Direction.LONG, 100.0, 0.05, 0.3, 0.001, cfg)
    assert plan.trail_after_partial and "sigue al precio" in plan.summary()
    state = PartialState.from_plan(plan, 10.0)
    assert state is not None and state.trail
    assert PartialState.from_dict(state.to_dict()) == state
    assert not PartialState.from_dict({**state.to_dict(), "trail": False}).trail
    old = state.to_dict()
    del old["trail"]
    assert not PartialState.from_dict(old).trail  # estado guardado por una versión anterior


def test_engine_backup_stop_becomes_trailing() -> None:
    engine, _, _ = _run(True, steps=8)
    stop = engine.stops[AAA]
    assert stop.kind is StopKind.TRAILING and stop.level(100.0) > 100.0  # el respaldo del motor también sube


# ------------------------------------------------------------------ 3. días de resultados


class _FakeEarnings:
    def __init__(self, dates: list[date]) -> None:
        self.dates = dates
        self.calls = 0

    def release_dates(self, symbol: str, now: datetime) -> list[date]:
        self.calls += 1
        return self.dates if symbol == "AAA" else []


def test_no_entry_near_earnings() -> None:
    closes = [100.0] * 10
    engine, _, journal = sim_world(make_bars(AAA, closes), {T0 + timedelta(days=3): Direction.LONG}, [AAA])
    engine.config = replace(engine.config, earnings_blackout_days=1)
    release = (avail(3)).astimezone(UTC).date()  # 2024-01-04 (jueves): las velas salen a las 22:00 UTC
    engine.earnings = _FakeEarnings([release])
    for i in range(len(closes)):
        engine.step(avail(i))
    assert journal.fills == []
    notes = [n.message for n in journal.notes if "resultados" in n.message]
    assert len(notes) == 1 and "2024-01-04" in notes[0]  # una nota por presentación, no una por vela


def test_earnings_far_away_does_not_block() -> None:
    closes = [100.0] * 10
    engine, _, journal = sim_world(make_bars(AAA, closes), {T0 + timedelta(days=3): Direction.LONG}, [AAA])
    engine.config = replace(engine.config, earnings_blackout_days=1)
    engine.earnings = _FakeEarnings([date(2024, 2, 15)])
    for i in range(len(closes)):
        engine.step(avail(i))
    assert len(journal.fills) == 1


def test_business_days_and_near_release() -> None:
    assert business_days_between(date(2026, 12, 18), date(2026, 12, 21)) == 1  # viernes → lunes
    assert business_days_between(date(2026, 12, 21), date(2026, 12, 18)) == -1
    now = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)  # lunes
    assert near_release([date(2026, 12, 18)], now, 1) == date(2026, 12, 18)
    assert near_release([date(2026, 12, 23)], now, 1) is None
    assert near_release([date(2026, 12, 22)], now, 1) == date(2026, 12, 22)


def test_the_session_after_the_release_skips_the_holidays() -> None:
    """Resultados el 24 tras el cierre: el 25 no hay bolsa, así que el primer día que los recoge es el lunes 28."""
    assert business_days_between(date(2026, 12, 24), date(2026, 12, 28)) == 1
    assert business_days_between(date(2027, 1, 19), date(2027, 1, 15)) == -1  # los bancos, y el lunes es Luther King
    monday = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)
    assert near_release([date(2026, 12, 24)], monday, 1) == date(2026, 12, 24)
    assert near_release([date(2026, 12, 24)], monday + timedelta(days=1), 1) is None


def test_cached_dates_once_per_day_and_failures_are_neutral() -> None:
    calls: list[str] = []

    def fetch(symbol: str) -> list[date]:
        calls.append(symbol)
        if symbol == "BAD":
            raise OSError("sin red")
        return [date(2026, 12, 22)] if len(calls) == 1 else [date(2027, 3, 1)]

    cache = CachedEarningsDates(fetch)
    now = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
    assert cache.release_dates("AAA", now) == [date(2026, 12, 22)]
    assert cache.release_dates("AAA", now + timedelta(hours=2)) == [date(2026, 12, 22)]
    assert calls == ["AAA"]
    # Al día siguiente Yahoo ya da la próxima: la vista se recuerda (día después de resultados).
    assert cache.release_dates("AAA", now + timedelta(days=1)) == [date(2026, 12, 22), date(2027, 3, 1)]
    assert cache.release_dates("BAD", now) == []
    assert cache.release_dates("BAD", now) == [] and calls.count("BAD") == 1


def test_adelantar_fechas_de_resultados_no_repite_y_reintenta_los_fallos() -> None:
    calls: list[str] = []
    down = {"BAD"}

    def fetch(symbol: str) -> list[date]:
        calls.append(symbol)
        if symbol in down:
            raise OSError("sin red")
        return [date(2026, 12, 23)]

    cache = CachedEarningsDates(fetch)
    now = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    assert cache.warm(["AAA", "BAD"], now) == 1
    assert cache.release_dates("AAA", now) == [date(2026, 12, 23)] and calls.count("AAA") == 1  # ya estaba pedida
    assert cache.warm(["AAA", "BAD"], now + timedelta(minutes=5)) == 0 and calls.count("BAD") == 1  # aún no toca
    down.clear()
    assert cache.warm(["AAA", "BAD"], now + timedelta(minutes=31)) == 1  # solo lo que faltaba
    assert calls.count("AAA") == 1 and cache.release_dates("BAD", now) == [date(2026, 12, 23)]


def test_adelanto_fallido_no_gasta_la_consulta_del_dia() -> None:
    down = [True]

    def fetch(symbol: str) -> list[date]:
        if down[0]:
            raise OSError("sin red")
        return [date(2026, 12, 23)]

    cache = CachedEarningsDates(fetch)
    now = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    assert cache.warm(["AAA"], now) == 0
    down[0] = False
    assert cache.release_dates("AAA", now + timedelta(hours=5)) == [date(2026, 12, 23)]


def test_un_fallo_al_decidir_se_reintenta_el_mismo_dia() -> None:
    down = [True]

    def fetch(symbol: str) -> list[date]:
        if down[0]:
            raise OSError("sin red")
        return [date(2026, 12, 23)]

    cache = CachedEarningsDates(fetch)
    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    assert cache.release_dates("AAA", now) == []
    down[0] = False
    assert cache.release_dates("AAA", now + timedelta(minutes=5)) == []  # aún no toca
    assert cache.release_dates("AAA", now + timedelta(minutes=30)) == [date(2026, 12, 23)]


def test_con_yahoo_colgado_el_paso_no_se_eterniza() -> None:
    """Cada consulta espera 30 s: con 90 valores, 45 minutos con el motor parado y el vigilante lo cerraba."""
    clock, hanging = [0.0], [True]
    calls: list[str] = []

    def fetch(symbol: str) -> list[date]:
        calls.append(symbol)
        clock[0] += 30.0 if hanging[0] else 0.2
        if hanging[0] or symbol == "V0":
            raise OSError("no contesta")
        return [date(2026, 12, 23)]

    cache = CachedEarningsDates(fetch, monotonic=lambda: clock[0])
    symbols = [f"V{k}" for k in range(90)]
    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    assert cache.warm(symbols, now - timedelta(hours=1)) == 0 and len(calls) == 8  # una tanda, y no sigue
    calls.clear()
    clock[0] = 0.0
    for symbol in symbols:
        assert cache.release_dates(symbol, now) == []
    assert clock[0] == 60.0 and calls == ["V0", "V1"]
    hanging[0] = False
    later = now + timedelta(minutes=30)
    found = [cache.release_dates(symbol, later) for symbol in symbols]
    assert found == [[]] + [[date(2026, 12, 23)]] * 89  # uno sin fecha no deja sin preguntar a los demás


def test_con_yahoo_colgado_a_ratos_el_paso_tampoco_se_eterniza() -> None:
    clock = [0.0]

    def fetch(symbol: str) -> list[date]:
        hangs = int(symbol[1:]) % 2 == 0
        clock[0] += 30.0 if hangs else 5.0
        if hangs:
            raise OSError("no contesta")
        return [date(2026, 12, 23)]

    cache = CachedEarningsDates(fetch, monotonic=lambda: clock[0])
    symbols = [f"V{k}" for k in range(90)]
    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    known = [bool(cache.release_dates(symbol, now)) for symbol in symbols]
    assert clock[0] == 65.0 and sum(known) == 1  # colgada, buena y colgada: ahí se para (45 colgadas serían 22 min)
    clock[0] = 0.0
    cache.warm([f"V{k}" for k in range(200, 400)], now)
    assert 300.0 <= clock[0] <= 450.0  # antes de abrir, varias a la vez y con más margen


def test_avisa_si_yahoo_deja_de_dar_las_fechas_y_cuando_vuelve() -> None:
    """Sin fechas la regla no frena nada: el bot podía pasar semanas entrando en días de resultados sin decirlo."""
    without = {"NUEVA"}

    def fetch(symbol: str) -> list[date]:
        if symbol in without:
            raise LookupError("Yahoo no da ninguna fecha")
        return [date(2027, 2, 4)]

    cache = CachedEarningsDates(fetch)
    symbols = ["NUEVA", *(f"V{k}" for k in range(12))]

    def step(now: datetime) -> str | None:
        for symbol in symbols:
            cache.release_dates(symbol, now)
        return cache.outage(now)

    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    assert cache.outage(now) is None and step(now) is None  # una suelta sin fecha no es un fallo de Yahoo
    without.update(symbols)
    now += timedelta(days=1)
    assert cache.outage(now) is None  # un día nuevo y aún sin preguntar: no se sabe nada
    assert [step(now + timedelta(minutes=5 * k)) for k in range(10)] == [DOWN] + [None] * 9
    without.intersection_update({"NUEVA"})
    assert [step(now + timedelta(minutes=60 + 5 * k)) for k in range(3)] == [BACK, None, None]
    assert messages_from_entries([{"tipo": "note", "at": now.isoformat(), "mensaje": DOWN}])  # llega al móvil

    clock = [0.0]

    def hang(symbol: str) -> list[date]:
        clock[0] += 30.0
        raise OSError("no contesta")

    cache = CachedEarningsDates(hang, monotonic=lambda: clock[0])
    assert step(now) == DOWN and clock[0] == 60.0  # con dos esperas de 30 s ya no se pregunta por más


def test_el_aviso_sale_en_el_diario_y_las_fechas_siguen_al_cambiar_la_lista(tmp_path: Path) -> None:
    """Al rotar la lista del día se monta otra sesión: volvía a pedir las 90 fechas de una en una a media sesión."""
    journal = MemoryJournal()
    before, _, bars = make_session(tmp_path, None, journal)

    def fetch(symbol: str) -> list[date]:
        raise OSError("sin red")

    cache = CachedEarningsDates(fetch)
    now = bars[-1].available_at + timedelta(minutes=1)
    for symbol in ("AAA", "BBB", "CCC"):
        cache.release_dates(symbol, now)
    before.engine.earnings = cache
    before.run_once(now)
    after, _, _ = make_session(tmp_path, None, journal)
    after.engine.earnings = CachedEarningsDates()
    after.continue_from(before)
    after.run_once(now + timedelta(minutes=5))
    assert after.engine.earnings is cache
    assert [n.message for n in journal.notes].count(DOWN) == 1


def test_si_la_empresa_cambia_la_fecha_vale_la_nueva() -> None:
    answers = [[date(2027, 1, 28), date(2027, 2, 1)], [date(2027, 2, 4)], [date(2027, 5, 6)]]
    cache = CachedEarningsDates(lambda symbol: answers.pop(0))
    assert len(cache.release_dates("AAA", datetime(2027, 1, 20, 15, 0, tzinfo=UTC))) == 2  # un rango: aún no es firme
    assert cache.release_dates("AAA", datetime(2027, 1, 25, 15, 0, tzinfo=UTC)) == [date(2027, 2, 4)]
    # Ya presentada: se recuerda aunque Yahoo dé la siguiente (el día después tampoco se entra).
    assert cache.release_dates("AAA", datetime(2027, 2, 5, 15, 0, tzinfo=UTC)) == [date(2027, 2, 4), date(2027, 5, 6)]


@pytest.mark.parametrize(
    ("calendar", "table", "expected"),
    [
        ({"Earnings Date": [date(2027, 1, 28)]}, OSError("sin tabla"), [date(2027, 1, 28)]),
        ({}, [datetime(2027, 1, 28, 21, 0, tzinfo=UTC)], [date(2027, 1, 28)]),
        ({"Earnings Date": []}, None, None),
        ({}, None, None),  # lo que devuelve yfinance si Yahoo contesta con un error
        ({}, OSError("sin tabla"), None),
    ],
)
def test_yahoo_sin_ninguna_fecha_es_un_fallo(
    monkeypatch: pytest.MonkeyPatch, calendar: dict[str, object], table: object, expected: list[date] | None
) -> None:
    class Ticker:
        def __init__(self, symbol: str) -> None:
            self.calendar = calendar

        def get_earnings_dates(self, limit: int) -> object:
            if isinstance(table, Exception):
                raise table
            return None if table is None else types.SimpleNamespace(index=table)

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=Ticker))
    if expected is None:
        with pytest.raises(LookupError):
            yahoo_fetch("AAA")
    else:
        assert yahoo_fetch("AAA") == expected
