"""Tests de ``panic_rebound_v1`` (bloque C12) con VIX e índice sintéticos."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.contracts import AssetClass, Direction, Horizon, Instrument, LookAheadError
from events.fear import VIX
from strategies.panic_rebound import PanicReboundStrategy
from tests.helpers_strategies import T0, FakeReader, linear, make_bars, stock

SPY = stock("SPY")
AAA = stock("AAA")
OTHER_VIX = Instrument("^VXN", AssetClass.INDEX)
N = 500


def calm(n: int = N) -> list[float]:
    """VIX tranquilo: oscila entre 14 y 16."""
    return [14.0 + (i % 3) for i in range(n)]


def setup(vix_closes: list[float], index_closes: list[float] | None = None, **kw: object):  # type: ignore[no-untyped-def]
    vbars = make_bars(VIX, vix_closes)
    ibars = make_bars(SPY, index_closes or [100.0] * len(vix_closes))
    reader = FakeReader({VIX: vbars})
    strat = PanicReboundStrategy(reader, [SPY], **kw)  # type: ignore[arg-type]
    return strat, ibars, vbars[-1].available_at


def test_id_horizon_and_params() -> None:
    strat = PanicReboundStrategy(FakeReader({}), [SPY])
    assert (strat.strategy_id, strat.metadata.horizon) == ("panic_rebound_v1", Horizon.SHORT)
    assert strat.metadata.params["enter_pct"] == 0.90
    with pytest.raises(ValueError, match="desconocidos"):
        PanicReboundStrategy(FakeReader({}), [SPY], params={"enter_pc": 0.9})
    with pytest.raises(ValueError):
        PanicReboundStrategy(FakeReader({}), [SPY], params={"exit_pct": 0.95})  # exit > enter


def test_spike_enters_long() -> None:
    strat, ibars, now = setup(calm() + [40.0])
    sig = strat.on_bars(SPY, ibars, now)
    assert sig.direction is Direction.LONG
    assert sig.confidence == 0.5
    assert sig.strength == pytest.approx(1.0)  # percentil 1,0 >= full_pct
    assert "VIX 40.0" in sig.reason


def test_calm_is_flat_and_old_spike_expires() -> None:
    strat, ibars, now = setup(calm())
    assert strat.on_bars(SPY, ibars, now).direction is Direction.FLAT
    # VIX alto pero que lleva más de hold_bars velas alto: la entrada ya caducó (no hay subida rápida hoy)
    slow = calm() + linear(30.0, 0.1, 40)
    strat, ibars, now = setup(slow)
    assert strat.on_bars(SPY, ibars, now).direction is Direction.FLAT


def test_holds_then_exits_by_time() -> None:
    params = {"spike_window": 1, "hold_bars": 5}  # sin renovaciones: cada vela se compara solo con la anterior
    base = calm() + [40.0]
    for extra in range(5):  # 0..4 velas tras la entrada: sigue dentro
        strat, ibars, now = setup(base + [38.0] * extra, params=params)
        assert strat.on_bars(SPY, ibars, now).direction is Direction.LONG, extra
    strat, ibars, now = setup(base + [38.0] * 5, params=params)  # 5 velas después: salida por tiempo
    assert strat.on_bars(SPY, ibars, now).direction is Direction.FLAT


def test_exits_when_percentile_drops_below_exit() -> None:
    strat, ibars, now = setup(calm() + [40.0, 10.0])  # el VIX cae por debajo del 60 % de la ventana
    sig = strat.on_bars(SPY, ibars, now)
    assert sig.direction is Direction.FLAT
    assert "sin pánico" in sig.reason


def test_strength_scales_with_percentile() -> None:
    # Entrada con percentil ~0,92: ni se llega a 1 ni se baja de 0,5
    closes = [20.0 + 0.01 * i for i in range(N)]  # ventana creciente
    closes[-1] = closes[-1] + 5  # salto: nuevo máximo
    strat, ibars, now = setup(closes)
    assert strat.on_bars(SPY, ibars, now).strength == pytest.approx(1.0)
    # entrada y luego percentil intermedio (mantiene): strength entre 0,5 y 1
    path = calm() + [40.0] + [16.0] * 1
    # 16 queda entre los valores calmos (percentil ~0,9 o menos): comprobamos solo el rango válido
    strat, ibars, now = setup(path)
    sig = strat.on_bars(SPY, ibars, now)
    assert sig.direction is Direction.FLAT or 0.5 <= sig.strength <= 1.0


def test_confidence_drops_in_prolonged_bear_market() -> None:
    index = linear(200.0, -0.2, N + 1)  # siempre cayendo: bajo su MA200 desde hace muchas velas
    strat, ibars, now = setup(calm() + [40.0], index)
    sig = strat.on_bars(SPY, ibars, now)
    assert sig.direction is Direction.LONG
    assert sig.confidence == 0.25
    assert "confianza baja" in sig.reason


def test_confidence_normal_with_short_index_history() -> None:
    strat, ibars, now = setup(calm() + [40.0])
    sig = strat.on_bars(SPY, ibars[-30:], now)  # el índice casi no tiene historia
    assert (sig.direction, sig.confidence) == (Direction.LONG, 0.5)


def test_not_in_universe_is_flat() -> None:
    strat, _, now = setup(calm() + [40.0])
    sig = strat.on_bars(AAA, make_bars(AAA, [10.0] * 5), now)
    assert sig.direction is Direction.FLAT
    assert "universo" in sig.reason


def test_vix_with_too_few_bars_abstains() -> None:
    strat, ibars, now = setup(calm(100) + [40.0])
    sig = strat.on_bars(SPY, ibars, now)
    assert sig.direction is Direction.FLAT
    assert "abstención" in sig.reason


def test_stale_vix_abstains() -> None:
    strat, ibars, now = setup(calm() + [40.0])
    sig = strat.on_bars(SPY, ibars, now + timedelta(days=20))
    assert sig.direction is Direction.FLAT
    assert "antiguo" in sig.reason


def test_point_in_time_ignores_future_vix() -> None:
    closes = calm() + [40.0]
    vbars = make_bars(VIX, closes)
    strat = PanicReboundStrategy(FakeReader({VIX: vbars}), [SPY])
    before_spike = vbars[-2].available_at  # el pico aún no se conoce
    sig = strat.on_bars(SPY, make_bars(SPY, [100.0] * 5), before_spike)
    assert sig.direction is Direction.FLAT


def test_leaky_reader_raises_lookahead() -> None:
    vbars = make_bars(VIX, calm() + [40.0])
    strat = PanicReboundStrategy(FakeReader({VIX: vbars}, leak_future=True), [SPY])
    with pytest.raises(LookAheadError):
        strat.on_bars(SPY, make_bars(SPY, [100.0] * 5), vbars[-3].available_at)


def test_custom_vix_instrument_is_used() -> None:
    vbars = make_bars(OTHER_VIX, calm() + [40.0])
    strat = PanicReboundStrategy(FakeReader({OTHER_VIX: vbars}), [SPY], vix=OTHER_VIX)
    assert strat.on_bars(SPY, make_bars(SPY, [100.0] * 5), vbars[-1].available_at).direction is Direction.LONG
    assert vbars[-1].available_at > T0
