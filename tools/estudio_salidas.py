"""Estudio de salidas: ¿conviene asegurar antes las operaciones que van ganando?

Lanza el MISMO backtest (mismas velas, estrategias, director, ``risk/`` y costes de ``config/``) varias veces
cambiando solo las salidas parciales (``partial_exits``): sin ellas, y cerrando la mitad a +1R, +0,75R, +0,5R o
+0,3R con el stop del resto a la entrada y siguiendo al precio (decisión #50). Así se ve si sacar antes parte de la
ganancia mejora el resultado NETO (comisiones, spread y slippage incluidos) o solo lo parece.

Con ``--estudio stops`` compara en cambio un stop más holgado (4 y 5 × ATR, suelo del 4 %) y con ``--estudio tiempo``
la salida por tiempo (apagada, 1×, 2× y 3× el horizonte), con las salidas parciales de la config.

Uso: ``python -m tools.estudio_salidas --store <almacén> --desde AAAA-MM-DD [--hasta ...] [--simbolos ...]
[--estudio parciales|stops|tiempo] [--niveles 1 0.75 0.5 0.3] [--fraccion 0.5]``

Imprime una tabla por variante: resultado neto, operaciones, % ganadoras, factor de beneficio, peor caída y cuántas
operaciones que llegaron a ir ganando acabaron en pérdida. Es una prueba en muestra: sirve para comparar variantes
entre sí con todo lo demás igual, no para prometer rentabilidad.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.contracts import Instrument
from core.files import utf8_output
from core.interfaces import BarReader
from data.config import load_data_config
from data.corporate_actions import MemoryCorporateActions, load_actions_csv
from data.store import BarStore, ParquetBackend, PointInTimeReader
from engine.backtest import BacktestResult, _parse_day, run_backtest
from portfolio.params import PortfolioParams, load_params
from portfolio.trade_plan import PartialExitConfig, PartialLevel
from risk.limits import load_risk_limits
from validation.metrics import max_drawdown, profit_factor, trades_from_fills


@dataclass(frozen=True, slots=True)
class Variant:
    """Una forma de gestionar las salidas. ``at_r`` ``None`` = sin salidas parciales; ``keep_partials`` = las de la
    config tal cual. ``changes``: otros campos de ``PortfolioParams`` a cambiar (stop, salida por tiempo...)."""

    name: str
    at_r: float | None
    fraction: float = 0.5
    keep_partials: bool = False
    changes: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class VariantResult:
    variant: Variant
    net_pnl: float
    trades: int
    win_rate: float
    profit_factor: float
    max_drawdown: float
    costs: float


def variants(levels: Sequence[float], fraction: float) -> list[Variant]:
    """Sin parciales y un parcial por cada nivel pedido."""
    return [Variant("sin parcial", None)] + [
        Variant(f"{fraction:.0%} a +{lv:g}R", lv, fraction) for lv in sorted(set(levels), reverse=True)
    ]


def stop_variants(params: PortfolioParams) -> list[Variant]:
    """Stop más holgado: el actual, 4 y 5 × ATR, y el suelo del 2,5 % al 4 %. El riesgo en dinero por operación no
    cambia (el tamaño se calcula con la distancia al stop): solo cambia cuánto ruido aguanta la operación."""
    now = f"{params.atr_multiple:g}×ATR, suelo {params.stop_min:.1%} (actual)"
    return [
        Variant(now, None, keep_partials=True),
        Variant(f"4×ATR, suelo {params.stop_min:.1%}", None, keep_partials=True, changes=(("atr_multiple", 4.0),)),
        Variant(f"5×ATR, suelo {params.stop_min:.1%}", None, keep_partials=True, changes=(("atr_multiple", 5.0),)),
        Variant(f"{params.atr_multiple:g}×ATR, suelo 4%", None, keep_partials=True, changes=(("stop_min", 0.04),)),
    ]


def time_variants(params: PortfolioParams) -> list[Variant]:
    """Salida por tiempo si las estrategias que abrieron ya no votan a favor: apagada, 1×, 2× y 3× el horizonte."""
    out = [Variant("sin salida por tiempo", None, keep_partials=True, changes=(("time_exit_enabled", False),))]
    for k in (1.0, 2.0, 3.0):
        name = f"tiempo {k:g}× horizonte" + (
            " (actual)" if params.time_exit_enabled and k == params.time_exit_multiple else ""
        )
        out.append(
            Variant(name, None, keep_partials=True, changes=(("time_exit_enabled", True), ("time_exit_multiple", k)))
        )
    return out


def with_variant(params: PortfolioParams, variant: Variant) -> PortfolioParams:
    """Los mismos parámetros del director con las salidas de ``variant`` (lo demás, igual)."""
    if variant.changes:
        params = replace(params, **dict(variant.changes))
    if variant.keep_partials:
        return params
    if variant.at_r is None:
        return replace(params, partial_exits=replace(params.partial_exits, enabled=False))
    cfg = PartialExitConfig(
        enabled=True,
        levels=(PartialLevel(variant.at_r, variant.fraction),),
        move_stop_to_breakeven=True,
        trail_after_first=True,
    )
    return replace(params, partial_exits=cfg)


def measure(variant: Variant, result: BacktestResult) -> VariantResult:
    """Resultado neto y operaciones cerradas de un backtest."""
    trades = trades_from_fills(result.fills)
    final = result.daily_equity[-1][1] if result.daily_equity else result.initial_equity
    curve = result.daily_equity or [(result.start, result.initial_equity)]
    wins = sum(1 for t in trades if t.net_pnl > 0)
    return VariantResult(
        variant=variant,
        net_pnl=final - result.initial_equity,
        trades=len(trades),
        win_rate=wins / len(trades) if trades else math.nan,
        profit_factor=profit_factor(trades),
        max_drawdown=max_drawdown(curve),
        costs=math.fsum(f.costs for f in result.fills),
    )


def table(results: Sequence[VariantResult], capital: float) -> str:
    """Tabla legible, la mejor variante marcada."""
    best = max(results, key=lambda r: r.net_pnl)
    lines = [
        f"{'variante':<34} {'neto $':>10} {'neto %':>8} {'ops':>5} {'ganadoras':>9} {'f.benef.':>8} "
        f"{'caída máx':>9} {'costes $':>9}"
    ]
    for r in results:
        mark = "  ← mejor" if r is best else ""
        lines.append(
            f"{r.variant.name:<34} {r.net_pnl:>10,.2f} {r.net_pnl / capital:>8.2%} {r.trades:>5} "
            f"{r.win_rate:>9.0%} {r.profit_factor:>8.2f} {r.max_drawdown:>9.2%} {r.costs:>9,.2f}{mark}"
        )
    return "\n".join(lines)


def run_study(
    reader: BarReader,
    universe: Sequence[Instrument],
    start: datetime,
    end: datetime,
    capital: float,
    chosen: Sequence[Variant],
    *,
    actions: MemoryCorporateActions | None = None,
    base_params: PortfolioParams | None = None,
) -> list[VariantResult]:
    """Un backtest por variante, todo lo demás idéntico."""
    params = base_params or load_params()
    limits = load_risk_limits()
    data_config = load_data_config()
    out: list[VariantResult] = []
    for variant in chosen:
        print(f"… {variant.name}", file=sys.stderr, flush=True)
        result = run_backtest(
            base_reader=reader,
            universe=universe,
            start=start,
            end=end,
            capital=capital,
            limits=limits,
            actions=actions,
            director_params=with_variant(params, variant),
            sessions=data_config.sessions,
        )
        out.append(measure(variant, result))
    return out


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m tools.estudio_salidas", description=__doc__.splitlines()[0])
    parser.add_argument("--store", type=Path, default=None, help="almacén Parquet (por defecto, config/data)")
    parser.add_argument("--desde", required=True, type=_parse_day)
    parser.add_argument("--hasta", type=_parse_day, default=None)
    parser.add_argument("--simbolos", nargs="*", default=None)
    parser.add_argument("--capital", type=float, default=None)
    parser.add_argument("--niveles", nargs="*", type=float, default=[1.0, 0.75, 0.5, 0.3])
    parser.add_argument("--fraccion", type=float, default=0.5, help="parte de la posición que se cierra")
    parser.add_argument(
        "--estudio",
        choices=["parciales", "stops", "tiempo"],
        default="parciales",
        help="qué comparar: niveles de salida parcial, stop más holgado o salida por tiempo",
    )
    args = parser.parse_args(argv)
    data_config = load_data_config()
    store = BarStore(ParquetBackend(args.store or data_config.store_path))
    universe = store.instruments()
    if args.simbolos:
        universe = [i for i in universe if i.symbol in set(args.simbolos)]
    if not universe:
        print("No hay activos en el almacén.", file=sys.stderr)
        return 2
    actions_path = data_config.corporate_actions_path
    actions = (
        load_actions_csv(actions_path, store.instruments(), sessions=data_config.sessions)
        if actions_path is not None and actions_path.exists()
        else None
    )
    end = args.hasta.replace(hour=23, minute=59, second=59) if args.hasta else datetime.now(UTC)
    capital = args.capital or load_risk_limits().allocated_capital
    base = load_params()
    chosen = {
        "parciales": lambda: variants(args.niveles, args.fraccion),
        "stops": lambda: stop_variants(base),
        "tiempo": lambda: time_variants(base),
    }[args.estudio]()
    results = run_study(
        PointInTimeReader(store),
        universe,
        args.desde,
        end,
        capital,
        chosen,
        actions=actions,
        base_params=base,
    )
    print(f"Estudio de salidas {args.desde.date()} → {end.date()}, {len(universe)} activos, capital {capital:,.0f}")
    print(table(results, capital))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
