"""Estudio de costes: mismas reglas de entrada, solo cambia lo que cuesta operar."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from core.contracts import Fill
from portfolio.params import load_params
from portfolio.trade_plan import PlanConfig
from tests.helpers_engine import T0, make_bars, memory_reader, random_walk, stock
from tools.estudio_costes import cost_model, cost_variants, friction_of, run_frame, size_table, summarize, table
from validation.metrics import trades_from_fills

UNIVERSE = [stock(s) for s in ("AAA", "BBB", "CCC")]


def test_tiered_abarata_una_orden_pequena_y_no_toca_la_friccion() -> None:
    variants = {v.name: v for v in cost_variants(4.0)}
    now, tiered = cost_model(None), cost_model(variants["Tiered"].stock_costs)
    a, b = now.params_for(UNIVERSE[0]), tiered.params_for(UNIVERSE[0])
    assert (a.half_spread, a.slippage) == (b.half_spread, b.slippage)
    assert now.estimate(UNIVERSE[0], 10, 150.0) - tiered.estimate(UNIVERSE[0], 10, 150.0) == pytest.approx(0.65)
    measured = cost_model(variants["fricción medida"].stock_costs)
    assert measured.estimate(UNIVERSE[0], 10, 150.0) == pytest.approx(1.0 + 1500 * 4e-4)


def test_el_reparto_de_costes_suma_el_total() -> None:
    model = cost_model(None)
    legs = [(10.0, 100.0), (-5.0, 104.0), (-5.0, 106.0)]
    fills = [
        Fill(UNIVERSE[0], T0 + timedelta(hours=i), q, p, model.estimate(UNIVERSE[0], q, p))
        for i, (q, p) in enumerate(legs)
    ]
    trades = trades_from_fills(fills)
    row = summarize("actual", "todo", trades, fills, model)
    assert row.trades == 1 and row.gross == pytest.approx(50.0)
    assert row.commission == pytest.approx(3.0)
    assert row.friction == pytest.approx(sum(friction_of(model, f) for f in fills))
    assert row.net == pytest.approx(trades[0].net_pnl)
    assert ">= 1,500" not in size_table(trades) and "1,000-1,500" in size_table(trades)


def test_estudio_de_punta_a_punta() -> None:
    bars = [
        b
        for i, inst in enumerate(UNIVERSE)
        for b in make_bars(inst, random_walk(360, seed=21 + i, drift=(0.002, -0.0015, 0.001)[i], vol=0.02))
    ]
    params = replace(load_params(), trade_plan=PlanConfig(enabled=False))
    end = T0 + timedelta(days=365)
    rows, sizes = run_frame(
        memory_reader(bars), UNIVERSE, T0 + timedelta(days=170), end, T0 + timedelta(days=270), cost_variants(4.0),
        capital=10_000.0, base_params=params,
    )  # fmt: skip
    assert len(rows) == 2 * len(cost_variants(4.0)) and any(r.trades for r in rows)
    assert all(r.commission >= 0 and r.friction >= 0 for r in rows)
    text = table(rows)
    assert "Tiered" in text and "límite→mercado" in text and sizes.startswith("| importe")
