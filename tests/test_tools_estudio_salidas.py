"""Estudio de salidas: misma prueba con distintas salidas parciales, todo lo demás igual."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from portfolio.params import load_params
from portfolio.trade_plan import PlanConfig
from tests.helpers_engine import T0, make_bars, memory_reader, random_walk, stock
from tools.estudio_salidas import Variant, run_study, table, variants, with_variant

UNIVERSE = [stock(s) for s in ("AAA", "BBB", "CCC")]


def test_variantes_por_defecto() -> None:
    names = [v.name for v in variants([0.5, 1.0, 0.3, 0.5], 0.5)]
    assert names == ["sin parcial", "50% a +1R", "50% a +0.5R", "50% a +0.3R"]


def test_la_variante_solo_cambia_las_salidas_parciales() -> None:
    base = load_params()
    off = with_variant(base, Variant("sin", None))
    half = with_variant(base, Variant("x", 0.5, 0.4))
    assert not off.partial_exits.enabled
    assert half.partial_exits.enabled and half.partial_exits.levels[0].at_r == 0.5
    assert half.partial_exits.levels[0].close_fraction == 0.4 and half.partial_exits.trail_after_first
    assert replace(half, partial_exits=base.partial_exits) == base


def test_estudio_de_punta_a_punta() -> None:
    bars = [
        b
        for i, inst in enumerate(UNIVERSE)
        for b in make_bars(inst, random_walk(360, seed=21 + i, drift=(0.002, -0.0015, 0.001)[i], vol=0.02))
    ]
    # trade_plan apagado, como en la Surface: los parciales deben actuar igual
    params = replace(load_params(), trade_plan=PlanConfig(enabled=False))
    results = run_study(
        memory_reader(bars),
        UNIVERSE,
        T0 + timedelta(days=170),
        T0 + timedelta(days=365),
        100_000.0,
        variants([1.0, 0.3], 0.5),
        base_params=params,
    )
    assert [r.variant.name for r in results] == ["sin parcial", "50% a +1R", "50% a +0.3R"]
    assert results[0].trades > 0
    assert len({round(r.net_pnl, 6) for r in results}) > 1, "las salidas parciales deben cambiar algo"
    assert "← mejor" in table(results, 100_000.0)
