"""Estudio por tipo de mercado: ¿qué estrategias funcionan en tendencia, en lateral y en pánico?

1. Etiqueta cada sesión con el tipo de mercado de C30 (``events.regime.classify_market_type``: SPY y VIX, solo con
   datos hasta ese cierre).
2. Recorre la historia y pide su voto a cada estrategia (point-in-time: solo velas con ``available_at <= ahora``).
   Cada voto LONG/SHORT se mide como una operación: entra en la APERTURA de la vela siguiente y sale al cierre
   ``--horizonte`` velas después, con los costes de ida y vuelta de ``config/costs`` (comisión, spread, slippage).
   Un voto cada ``--horizonte`` velas por activo, para no contar varias veces el mismo movimiento.
3. ENTRENA con las sesiones hasta ``--entreno-hasta``: tabla de multiplicadores por tipo y estrategia
   (``portfolio/regime_weights.py``).
4. VALIDA fuera de muestra (después de ``--entreno-hasta`` + un embargo de ``--horizonte`` velas): junta los votos como
   el director (``portfolio.voting.tally`` con sus grupos correlacionados; entra si la probabilidad de votación llega
   a ``min_probability`` de ``config/portfolio``) con tres pesos:
   todos iguales (como ahora), el reparto fijo de S36 (1,5 / 0,5) y la tabla aprendida. Compara el resultado neto.

Uso: ``python -m tools.estudio_regimen --store <almacén> --entreno-hasta 2020-12-31 [--horizonte 5] [--absoluto]
[--mercado SPY] [--salida informe.md]``

Imprime (y guarda con ``--salida``) el informe y el bloque YAML para ``market_type.weights`` de ``config/portfolio``.
Es una prueba de votos, no de cartera: no hay stops ni tamaños. Sirve para decidir si ponderar por tipo de mercado
mejora las entradas; no promete rentabilidad.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from statistics import fmean

from core.contracts import AssetClass, Bar, Direction, Instrument, Signal
from core.files import utf8_output
from core.interfaces import BarReader, CostEstimator
from data.store import BarStore, ParquetBackend, PointInTimeReader
from engine.backtest import PreloadedReader
from engine.strategy_roster import BUILDERS, core_strategies
from events.regime import STRATEGIES_BY_MARKET_TYPE, MarketTypeParams, classify_market_type, load_market_type_params
from portfolio.params import PortfolioParams, load_params
from portfolio.regime_weights import (
    LearnSettings,
    RegimeOutcome,
    learn_weights,
    regime_stats,
    t_statistic,
    weights_yaml,
)
from portfolio.voting import tally
from risk.costs import CostModel
from risk.limits import load_risk_limits
from strategies.base_strategy import BaseStrategy

WINDOW = 400  # velas que ve cada estrategia (de sobra para la que más pide)
_SIGN = {Direction.LONG: 1.0, Direction.SHORT: -1.0}


@dataclass(frozen=True, slots=True)
class Moment:
    """Una sesión de un activo con los votos de todas las estrategias y lo que pasó después."""

    instrument: str
    day: date
    label: str
    forward: float  # rentabilidad de entrar largo en la apertura siguiente y salir al cierre del horizonte
    cost: float  # costes de ida y vuelta (fracción del nominal)
    signals: tuple[Signal, ...]

    def outcomes(self) -> list[RegimeOutcome]:
        at = datetime.combine(self.day, time(0), tzinfo=UTC)
        return [
            RegimeOutcome(self.label, s.strategy_id, _SIGN[s.direction] * self.forward - self.cost, at)
            for s in self.signals
            if s.direction in _SIGN
        ]


def _day(bar: Bar) -> date:
    return bar.timestamp.astimezone(UTC).date()


def market_labels(spy: Sequence[Bar], vix: Sequence[Bar], params: MarketTypeParams) -> dict[date, str]:
    """Tipo de mercado de cada sesión de SPY, con los cierres de SPY y VIX hasta esa sesión (incluida)."""
    vix_days = [_day(b) for b in vix]
    vix_closes = [b.close for b in vix]
    closes = [b.close for b in spy]
    out: dict[date, str] = {}
    n_vix = 0
    for i, bar in enumerate(spy):
        day = _day(bar)
        while n_vix < len(vix_days) and vix_days[n_vix] <= day:
            n_vix += 1
        reading = classify_market_type(closes[: i + 1], vix_closes[:n_vix], params)
        if reading is not None:
            out[day] = reading.label
    return out


def round_trip_cost(costs: CostEstimator, instrument: Instrument, price: float, notional: float = 10_000.0) -> float:
    """Costes de comprar y vender ``notional`` a ``price``, como fracción del nominal."""
    qty = notional / price
    return (abs(costs.estimate(instrument, qty, price)) + abs(costs.estimate(instrument, -qty, price))) / notional


def collect_moments(
    reader: BarReader,
    universe: Sequence[Instrument],
    strategies: Sequence[BaseStrategy],
    labels: Mapping[date, str],
    costs: CostEstimator,
    *,
    end: datetime,
    horizon: int,
    progress: Callable[[str], None] = lambda _m: None,
) -> list[Moment]:
    """Votos de cada estrategia cada ``horizon`` sesiones por activo, con su resultado posterior."""
    moments: list[Moment] = []
    for instrument in universe:
        bars = sorted(reader.latest(instrument, as_of=end, count=1_000_000), key=lambda b: b.timestamp)
        progress(f"{instrument.symbol}: {len(bars)} velas")
        for t in range(WINDOW // 2, len(bars) - horizon, horizon):
            label = labels.get(_day(bars[t]))
            if label is None:
                continue
            now = bars[t].available_at
            window = bars[max(0, t - WINDOW + 1) : t + 1]
            signals = tuple(strategy.on_bars(instrument, window, now) for strategy in strategies)
            entry = bars[t + 1].open
            exit_ = bars[t + horizon].close
            if not (entry > 0 and exit_ > 0):
                continue
            moments.append(
                Moment(
                    instrument.symbol,
                    _day(bars[t]),
                    label,
                    exit_ / entry - 1.0,
                    round_trip_cost(costs, instrument, entry),
                    signals,
                )
            )
    return moments


def fixed_table(match: float = 1.5, mismatch: float = 0.5) -> dict[str, dict[str, float]]:
    """El reparto fijo de S36 escrito como tabla (las que encajan pesan ``match``; las de otro tipo, ``mismatch``)."""
    everyone = {s for group in STRATEGIES_BY_MARKET_TYPE.values() for s in group}
    return {
        label: {s: (match if s in fits else mismatch) for s in everyone}
        for label, fits in STRATEGIES_BY_MARKET_TYPE.items()
    }


@dataclass(frozen=True, slots=True)
class VariantResult:
    name: str
    trades: int
    mean_bps: float
    hit_rate: float
    total: float
    t_stat: float
    by_label: Mapping[str, tuple[int, float]]  # tipo → (operaciones, media en pb)


def evaluate(
    moments: Sequence[Moment],
    table: Mapping[str, Mapping[str, float]],
    params: PortfolioParams,
    name: str,
    *,
    allow_short: bool = True,
) -> VariantResult:
    """Junta los votos como el director (``portfolio.voting.tally``: grupos correlacionados, abstenciones y pesos de
    ``table``) y mide las entradas con probabilidad de votación >= ``min_probability`` (netas de costes)."""
    results: list[float] = []
    per_label: dict[str, list[float]] = defaultdict(list)
    for m in moments:
        votes = tally(
            m.signals,
            params.correlation_groups,
            abstain_zero_confidence=params.abstain_zero_confidence,
            multipliers=table.get(m.label, {}),
        )
        if votes.direction is Direction.FLAT or votes.probability < params.min_probability:
            continue
        if votes.direction is Direction.SHORT and not allow_short:
            continue
        net = math.copysign(1.0, votes.score) * m.forward - m.cost
        results.append(net)
        per_label[m.label].append(net)
    if not results:
        return VariantResult(name, 0, 0.0, 0.0, 0.0, 0.0, {})
    return VariantResult(
        name,
        len(results),
        fmean(results) * 1e4,
        sum(1 for r in results if r > 0) / len(results),
        sum(results),
        t_statistic(results),
        {k: (len(v), fmean(v) * 1e4) for k, v in sorted(per_label.items())},
    )


def report(
    train: Sequence[Moment],
    test: Sequence[Moment],
    table: Mapping[str, Mapping[str, float]],
    variants: Sequence[VariantResult],
    settings: LearnSettings,
    header: str,
) -> str:
    lines = [header, ""]
    count: dict[str, int] = defaultdict(int)
    for m in train:
        count[m.label] += 1
    lines.append(
        "Sesiones x activo en entrenamiento por tipo: " + ", ".join(f"{k} {v}" for k, v in sorted(count.items()))
    )
    lines += ["", "## Entrenamiento: cada estrategia en cada tipo de mercado (neto de costes)", ""]
    lines.append("| tipo | estrategia | votos | media (pb) | aciertos | t | multiplicador |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    for s in regime_stats((o for m in train for o in m.outcomes()), settings):
        lines.append(
            f"| {s.label} | {s.strategy_id} | {s.n} | {s.mean * 1e4:+.1f} | {s.hit_rate:.0%} | {s.t_stat:+.2f} "
            f"| {s.multiplier:g} |"
        )
    lines += ["", "## Fuera de muestra: votación con cada juego de pesos", ""]
    lines.append("| pesos | entradas | media neta (pb) | aciertos | suma | t | por tipo (entradas, pb) |")
    lines.append("|---|---:|---:|---:|---:|---:|---|")
    for v in variants:
        per = "; ".join(f"{k} {n}, {b:+.1f}" for k, (n, b) in v.by_label.items())
        lines.append(
            f"| {v.name} | {v.trades} | {v.mean_bps:+.1f} | {v.hit_rate:.0%} | {v.total:+.2f} "
            f"| {v.t_stat:+.2f} | {per} |"
        )
    lines += ["", "## Tabla para config/portfolio (market_type.weights)", "", "```yaml", "  weights:"]
    lines.append(weights_yaml(table))
    lines += ["```", ""]
    _ = test
    return "\n".join(lines)


def _find(instruments: Sequence[Instrument], symbol: str) -> Instrument:
    for inst in instruments:
        if inst.symbol == symbol:
            return inst
    raise SystemExit(f"no está {symbol} en el almacén")


def build_strategies(reader: BarReader, universe: Sequence[Instrument], wanted: set[str] | None) -> list[BaseStrategy]:
    out = list(core_strategies(reader, universe)) + [b(reader, universe, None) for b in BUILDERS.values()]
    seen: set[str] = set()
    unique = []
    for s in out:
        if s.strategy_id not in seen and (wanted is None or s.strategy_id in wanted):
            seen.add(s.strategy_id)
            unique.append(s)
    return unique


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(description="Qué estrategias funcionan en cada tipo de mercado (C30 + S36).")
    parser.add_argument("--store", type=Path, required=True, help="almacén Parquet con velas DIARIAS, SPY y ^VIX")
    parser.add_argument("--entreno-hasta", required=True, help="AAAA-MM-DD: fin del periodo de entrenamiento")
    parser.add_argument("--horizonte", type=int, default=5, help="velas que dura cada operación medida")
    parser.add_argument("--absoluto", action="store_true", help="multiplicadores por resultado absoluto (no relativo)")
    parser.add_argument("--mercado", default="SPY")
    parser.add_argument("--vix", default="^VIX")
    parser.add_argument("--estrategias", nargs="*", default=None)
    parser.add_argument("--min-votos", type=int, default=30)
    parser.add_argument("--salida", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.horizonte < 1:
        parser.error("--horizonte debe ser al menos 1")

    store = BarStore(ParquetBackend(args.store))
    instruments = store.instruments()
    end = datetime.now(UTC)
    reader = PreloadedReader(PointInTimeReader(store), instruments, end)  # el Parquet se lee una vez
    market, vix = _find(instruments, args.mercado), _find(instruments, args.vix)
    universe = [i for i in instruments if i.asset_class is AssetClass.STOCK and i.symbol != market.symbol]
    spy = sorted(reader.latest(market, as_of=end, count=1_000_000), key=lambda b: b.timestamp)
    vix_bars = sorted(reader.latest(vix, as_of=end, count=1_000_000), key=lambda b: b.timestamp)
    labels = market_labels(spy, vix_bars, load_market_type_params())
    wanted = set(args.estrategias) if args.estrategias else None
    strategies = build_strategies(reader, universe, wanted)

    def say(msg: str) -> None:
        print(msg, file=sys.stderr, flush=True)

    say(f"{len(universe)} activos, {len(strategies)} estrategias, {len(labels)} sesiones etiquetadas")
    moments = collect_moments(
        reader, universe, strategies, labels, CostModel.from_config(), end=end, horizon=args.horizonte, progress=say
    )
    split = date.fromisoformat(args.entreno_hasta)
    train = [m for m in moments if m.day <= split]
    test_days = sorted({m.day for m in moments if m.day > split})
    embargo_end = test_days[args.horizonte] if len(test_days) > args.horizonte else split
    test = [m for m in moments if m.day > embargo_end]
    settings = LearnSettings(min_samples=args.min_votos, relative=not args.absoluto)
    table = learn_weights((o for m in train for o in m.outcomes()), settings)
    params = load_params()
    short = load_risk_limits().allow_short
    variants = [
        evaluate(test, {}, params, "iguales (ahora)", allow_short=short),
        evaluate(test, fixed_table(), params, "reparto fijo S36", allow_short=short),
        evaluate(test, table, params, "aprendidos", allow_short=short),
    ]
    first = min(m.day for m in moments) if moments else split
    last = max(m.day for m in moments) if moments else split
    header = (
        f"# Estudio por tipo de mercado\n\nDatos {first} → {last}; entrenamiento hasta {split}, prueba desde "
        f"{embargo_end} (embargo {args.horizonte} sesiones). Horizonte {args.horizonte} velas, entrada con "
        f"probabilidad de votación >= {params.min_probability}, cortos {'sí' if short else 'no'}, "
        f"{'multiplicadores absolutos' if args.absoluto else 'multiplicadores relativos'}, "
        f"{len(universe)} activos: {', '.join(i.symbol for i in universe)}."
    )
    text = report(train, test, table, variants, settings, header)
    print(text)
    if args.salida is not None:
        args.salida.parent.mkdir(parents=True, exist_ok=True)
        args.salida.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
