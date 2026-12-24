"""Estudio de costes: cuánto se comen las comisiones y el deslizamiento en cada marco, y qué los baja sin perder.

Lanza el MISMO backtest del motor completo (estrategias, director, ``risk/``, stops) en cada carpeta de velas pedida
(1 h en la raíz del almacén, ``marco_30m`` y ``marco_15m``) cambiando solo una cosa por variante:

- ``actual``: la config de hoy.
- ``sin parcial``: no cierra la mitad a +1R (una orden y una comisión mínima menos).
- ``Tiered``: el plan de comisiones por tramos de IBKR (0,0035 $/acción, mínimo 0,35 $) más ``TIERED_FEES`` por
  acción de tasas de bolsa y compensación que ese plan cobra aparte. No cambia ninguna regla de entrada.
- ``límite`` / ``límite→mercado``: las entradas piden 5 pb mejor que el último precio; si no se llenan en una vela, se
  cancelan o pasan a mercado. El simulador les cobra spread y slippage igualmente (lado prudente).
- ``prob 0,58``: solo entradas con más probabilidad (menos operaciones).
- ``fricción medida``: spread + slippage de ``--friccion`` pb por orden en vez de los de config. No es una mejora: es
  para ver si el resultado depende de que el modelo sea pesimista.

De cada variante enseña el resultado ANTES de costes, la comisión, el spread + slippage y el neto, en dólares y en
puntos básicos del dinero invertido, partido en dos periodos (antes y después de ``--corte``): una variante solo vale
si mejora en los dos. El tamaño y el riesgo por operación no se tocan en ninguna.

Uso: ``python -m tools.estudio_costes --store <almacén> --desde AAAA-MM-DD [--hasta ...] [--corte ...]
[--marcos 1h 30m 15m] [--simbolos ...] [--variantes ...] [--salida informe.md]``
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Fill, Instrument
from core.files import utf8_output
from core.interfaces import BarReader
from data.config import load_data_config
from data.sessions import SessionCalendar
from data.store import BarStore, ParquetBackend, PointInTimeReader
from engine.backtest import _parse_day, run_backtest
from engine.timeframes import SUBFOLDER_TIMEFRAMES, subfolder
from execution.order_style import LimitConfig, OrderStyle
from portfolio.params import PortfolioParams, load_params
from risk.costs import CostModel
from risk.limits import CONFIG_NAME, load_risk_limits
from validation.metrics import Trade, trades_from_fills

TIERED_FEES = 0.0035  # $/acción: tasas de bolsa (quitar liquidez ~0,003) + compensación y regulador, redondeado al alza
SIZE_BUCKETS = (500.0, 1000.0, 1500.0, math.inf)  # importe de la operación en dólares


@dataclass(frozen=True, slots=True)
class CostVariant:
    """Una variante: solo cambia lo que no es ``None``."""

    name: str
    params: Mapping[str, Any] | None = None  # campos de PortfolioParams
    no_partial: bool = False
    stock_costs: Mapping[str, float] | None = None  # claves de costs.stock que sustituyen a las de config
    style: OrderStyle | None = None


@dataclass(frozen=True, slots=True)
class CostRow:
    """Resultado de una variante en un periodo."""

    variant: str
    period: str
    trades: int
    wins: int
    gross: float
    commission: float
    friction: float  # spread + slippage del modelo
    notional: float  # dinero invertido al abrir

    @property
    def net(self) -> float:
        return self.gross - self.commission - self.friction

    def bp(self, amount: float) -> float:
        return amount / self.notional * 1e4 if self.notional > 0 else math.nan


def cost_variants(measured_bp: float) -> list[CostVariant]:
    limit = LimitConfig(enabled=True, margin=0.0005, timeout_minutes=1.0)  # en el simulador: una vela
    return [
        CostVariant("actual"),
        CostVariant("sin parcial", no_partial=True),
        CostVariant("Tiered", stock_costs={"commission_per_unit": 0.0035 + TIERED_FEES, "commission_min": 0.35}),
        CostVariant("límite", style=OrderStyle(limit=limit)),
        CostVariant("límite→mercado", style=OrderStyle(limit=replace(limit, on_timeout="market"))),
        CostVariant("prob 0,58", params={"min_probability": 0.58}),
        CostVariant("fricción medida", stock_costs={"half_spread": measured_bp / 1e4, "slippage": 0.0}),
    ]


def cost_model(changes: Mapping[str, float] | None, raw: Mapping[str, Any] | None = None) -> CostModel:
    """Costes de ``config/risk_limits`` con las claves de ``changes`` sustituidas en las acciones."""
    costs = dict(raw if raw is not None else load_config(CONFIG_NAME)["costs"])
    if changes:
        costs["stock"] = {**costs["stock"], **changes}
    return CostModel.from_dict(costs)


def friction_of(model: CostModel, fill: Fill) -> float:
    """Parte de spread + slippage del coste de una ejecución (lo demás es comisión)."""
    p = model.params_for(fill.instrument)
    return min(fill.costs, abs(fill.quantity) * fill.price * (p.half_spread + p.slippage))


def summarize(name: str, period: str, trades: Sequence[Trade], fills: Sequence[Fill], model: CostModel) -> CostRow:
    """Suma de ``trades``; la fricción se saca de los ``fills`` que cayeron dentro de cada operación."""
    by_asset: dict[Instrument, list[Fill]] = {}
    for f in fills:
        by_asset.setdefault(f.instrument, []).append(f)
    costs = math.fsum(t.costs for t in trades)
    raw_costs = friction = 0.0
    for t in trades:
        for f in by_asset.get(t.instrument, []):
            if t.opened_at <= f.filled_at <= t.closed_at:
                raw_costs += f.costs
                friction += friction_of(model, f)
    # En una vela que cierra y reabre, un fill cae en dos operaciones: se reparte en proporción para no contar doble.
    friction = friction * costs / raw_costs if raw_costs > 0 else 0.0
    return CostRow(
        name,
        period,
        len(trades),
        sum(1 for t in trades if t.net_pnl > 0),
        math.fsum(t.gross_pnl for t in trades),
        costs - friction,
        friction,
        math.fsum(t.entry_notional for t in trades),
    )


def table(rows: Sequence[CostRow]) -> str:
    """Tabla Markdown; pb = puntos básicos del dinero invertido (ida y vuelta)."""
    lines = [
        "| variante | periodo | ops | ganadoras | antes de costes | comisión | spread+desl. | neto | neto pb | "
        "costes pb |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        win = f"{r.wins / r.trades:.0%}" if r.trades else "-"
        lines.append(
            f"| {r.variant} | {r.period} | {r.trades} | {win} | {r.gross:+,.0f} $ | {r.commission:,.0f} $ | "
            f"{r.friction:,.0f} $ | {r.net:+,.0f} $ | {r.bp(r.net):+.1f} | {r.bp(r.commission + r.friction):.1f} |"
        )
    return "\n".join(lines)


def size_table(trades: Sequence[Trade]) -> str:
    """Costes y resultado según el importe de la operación (las pequeñas pagan más por el mínimo de comisión)."""
    lines = ["| importe | ops | costes pb | antes de costes pb | neto |", "|---|---:|---:|---:|---:|"]
    low = 0.0
    for high in SIZE_BUCKETS:
        group = [t for t in trades if low <= t.entry_notional < high]
        notional = math.fsum(t.entry_notional for t in group)
        if notional > 0:
            costs = math.fsum(t.costs for t in group) / notional * 1e4
            gross = math.fsum(t.gross_pnl for t in group) / notional * 1e4
            label = f"{low:,.0f}-{high:,.0f} $" if math.isfinite(high) else f">= {low:,.0f} $"
            net = math.fsum(t.net_pnl for t in group)
            lines.append(f"| {label} | {len(group)} | {costs:.1f} | {gross:+.1f} | {net:+,.0f} $ |")
        low = high
    return "\n".join(lines)


def run_frame(
    reader: BarReader,
    universe: Sequence[Instrument],
    start: datetime,
    end: datetime,
    split: datetime | None,
    chosen: Sequence[CostVariant],
    *,
    capital: float,
    base_params: PortfolioParams | None = None,
    sessions: SessionCalendar | None = None,
) -> tuple[list[CostRow], str]:
    """Todas las variantes en un marco. Devuelve las filas y la tabla por importe de la primera variante."""
    params = base_params or load_params()
    limits = load_risk_limits()
    rows: list[CostRow] = []
    sizes = ""
    for variant in chosen:
        print(f"… {variant.name}", file=sys.stderr, flush=True)
        model = cost_model(variant.stock_costs)
        director = replace(params, **dict(variant.params or {}))
        if variant.no_partial:
            director = replace(director, partial_exits=replace(director.partial_exits, enabled=False))
        result = run_backtest(
            base_reader=reader,
            universe=universe,
            start=start,
            end=end,
            capital=capital,
            limits=limits,
            costs=model,
            director_params=director,
            sessions=sessions,
            order_style=variant.style,
        )
        trades = trades_from_fills(result.fills)
        if split is None:
            rows.append(summarize(variant.name, "todo", trades, result.fills, model))
        else:
            before = [t for t in trades if t.closed_at < split]
            after = [t for t in trades if t.closed_at >= split]
            rows.append(summarize(variant.name, f"hasta {split.date()}", before, result.fills, model))
            rows.append(summarize(variant.name, f"desde {split.date()}", after, result.fills, model))
        sizes = sizes or size_table(trades)
        print(table(rows[-1 if split is None else -2 :]), file=sys.stderr, flush=True)
    return rows, sizes


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m tools.estudio_costes", description=__doc__.splitlines()[0])
    parser.add_argument("--store", type=Path, default=None, help="almacén de 1 h (con marco_30m y marco_15m dentro)")
    parser.add_argument("--desde", required=True, type=_parse_day)
    parser.add_argument("--hasta", type=_parse_day, default=None)
    parser.add_argument("--corte", type=_parse_day, default=None, help="parte el resultado en dos periodos")
    parser.add_argument("--marcos", nargs="+", choices=("1h", *SUBFOLDER_TIMEFRAMES), default=["1h"])
    parser.add_argument("--simbolos", nargs="*", default=None)
    parser.add_argument("--max-simbolos", type=int, default=None, help="los N primeros por orden alfabético")
    parser.add_argument("--variantes", nargs="*", default=None, help="nombres; por defecto, todas")
    parser.add_argument("--friccion", type=float, default=4.0, help="spread + slippage medidos, en pb por orden")
    parser.add_argument("--capital", type=float, default=None)
    parser.add_argument("--salida", type=Path, default=None, help="guarda el informe en Markdown")
    args = parser.parse_args(argv)
    data_config = load_data_config()
    root = args.store or data_config.store_path
    end = args.hasta.replace(hour=23, minute=59, second=59) if args.hasta else datetime.now(UTC)
    capital = args.capital or load_risk_limits().allocated_capital
    chosen = [v for v in cost_variants(args.friccion) if args.variantes is None or v.name in args.variantes]
    if not chosen:
        print("Ninguna variante con ese nombre.", file=sys.stderr)
        return 2
    parts = [f"# Estudio de costes {args.desde.date()} → {end.date()} · capital {capital:,.0f} $"]
    for frame in args.marcos:
        store = BarStore(ParquetBackend(root if frame == "1h" else subfolder(root, frame)))
        universe = sorted(
            (i for i in store.instruments() if i.asset_class is AssetClass.STOCK and i.currency == "USD"),
            key=lambda i: i.symbol,
        )
        if args.simbolos:
            universe = [i for i in universe if i.symbol in set(args.simbolos)]
        universe = universe[: args.max_simbolos]
        if not universe:
            print(f"{frame}: no hay acciones en el almacén.", file=sys.stderr)
            continue
        print(f"== {frame}: {len(universe)} acciones", file=sys.stderr, flush=True)
        rows, sizes = run_frame(
            PointInTimeReader(store), universe, args.desde, end, args.corte, chosen,
            capital=capital, sessions=data_config.sessions,
        )  # fmt: skip
        parts += [f"## {frame} · {len(universe)} acciones", table(rows), "Por importe (primera variante):", sizes]
        if args.salida:  # tras cada marco: si se corta, lo hecho no se pierde
            args.salida.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    print("\n\n".join(parts))
    return 0 if len(parts) > 1 else 2


if __name__ == "__main__":
    raise SystemExit(main())
