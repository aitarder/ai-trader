"""Métricas de rendimiento netas de costes, a partir de la curva de equity y de las ejecuciones (``Fill``).

Convenciones (fijas, las usan el informe, el walk-forward y C6):

- Curva de equity = ``Sequence[tuple[datetime, float]]`` con fechas UTC estrictamente crecientes. El primer punto
  es la equity inicial. Debe venir del broker/simulador, que ya descuenta los costes: así todo es NETO.
- Retornos simples entre puntos consecutivos: ``e[i] / e[i-1] - 1``. Si la equity llega a 0 o menos (cuenta
  arruinada), ese paso cuenta como -100 % y la serie se corta ahí: después no hay nada que medir.
- Anualizar = multiplicar por ``sqrt(periods_per_year)``. ``periods_per_year`` debe coincidir con la frecuencia
  de la curva (252 bolsa, 365 cripto: ver ``config/validation.example.yaml``). ``periods_per_year=1`` = sin
  anualizar (por periodo), que es lo que necesita el Sharpe deflactado.
- Sharpe = media / desviación típica MUESTRAL (ddof=1), sin tipo libre de riesgo (el efectivo del simulador
  no rinde, así que la comparación justa es contra 0).
- Sortino = media / desviación a la baja, con objetivo 0 y dividiendo entre TODAS las observaciones
  (Sortino y Price, 1994). Sin pérdidas y media positiva → ``inf``.
- Valor no definido (pocos datos, varianza 0, sin operaciones) → ``nan``. ``nan`` nunca supera un umbral, así
  que un informe con métricas no definidas suspende en vez de aprobar por accidente.
- Una operación (``Trade``) va de posición 0 a posición 0 en un activo. Si una ejecución da la vuelta a la
  posición (de +10 a -5), se parte en dos: cierra la operación y abre otra, repartiendo los costes en
  proporción a la cantidad. Las operaciones aún abiertas al final no cuentan como cerradas (se informa cuántas).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import datetime, timedelta

from core.contracts import Direction, Fill, Instrument

EquityCurve = Sequence[tuple[datetime, float]]

_DAYS_PER_YEAR = 365.25
_ZERO_STD = 1e-12  # por debajo, la varianza es ruido de coma flotante (p. ej. retornos todos iguales)
_QTY_EPS = 1e-9  # posición "cero" relativa al tamaño de la operación
_MAX_EXP = math.log(1.7e308)  # por encima de este exponente, exp() desborda


def _check_curve(curve: EquityCurve) -> None:
    previous: datetime | None = None
    for at, equity in curve:
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("las fechas de la curva de equity deben llevar zona horaria (UTC)")
        if previous is not None and at <= previous:
            raise ValueError(f"la curva de equity debe ir en orden estrictamente creciente ({at.isoformat()})")
        if not math.isfinite(equity):
            raise ValueError("la equity debe ser un número finito")
        previous = at


def simple_returns(equity_curve: EquityCurve) -> list[float]:
    """Retornos simples entre puntos consecutivos. Se corta en la ruina (equity <= 0) con un -100 %."""
    _check_curve(equity_curve)
    returns: list[float] = []
    for (_, prev), (_, cur) in zip(equity_curve, equity_curve[1:], strict=False):
        if prev <= 0:
            break
        if cur <= 0:
            returns.append(-1.0)
            break
        returns.append(cur / prev - 1.0)
    return returns


def _mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values)


def _sample_std(values: Sequence[float]) -> float:
    m = _mean(values)
    return math.sqrt(math.fsum((v - m) ** 2 for v in values) / (len(values) - 1))


def _check_ppy(periods_per_year: float) -> None:
    if not periods_per_year > 0 or not math.isfinite(periods_per_year):
        raise ValueError("periods_per_year debe ser positivo")


def sharpe_ratio(returns: Sequence[float], periods_per_year: float = 1.0) -> float:
    """Sharpe = media / std muestral × sqrt(periods_per_year). ``nan`` con < 2 retornos o varianza 0."""
    _check_ppy(periods_per_year)
    if len(returns) < 2:
        return math.nan
    mean = _mean(returns)
    std = _sample_std(returns)
    if std <= _ZERO_STD * max(1.0, abs(mean)):
        return math.nan
    return mean / std * math.sqrt(periods_per_year)


def sortino_ratio(returns: Sequence[float], periods_per_year: float = 1.0) -> float:
    """Sortino con objetivo 0: media / sqrt(Σ min(r, 0)² / N) × sqrt(periods_per_year).

    ``nan`` con < 2 retornos o si no hay pérdidas y la media no es positiva; ``inf`` si no hay pérdidas y la media
    es positiva.
    """
    _check_ppy(periods_per_year)
    if len(returns) < 2:
        return math.nan
    mean = _mean(returns)
    downside = math.sqrt(math.fsum(min(r, 0.0) ** 2 for r in returns) / len(returns))
    if downside <= _ZERO_STD:
        return math.inf if mean > _ZERO_STD else math.nan
    return mean / downside * math.sqrt(periods_per_year)


def max_drawdown(equity_curve: EquityCurve) -> float:
    """Mayor caída desde un pico, en [0, 1] (0,25 = 25 %). Equity <= 0 cuenta como caída total. Vacía → 0."""
    _check_curve(equity_curve)
    peak = -math.inf
    worst = 0.0
    for _, equity in equity_curve:
        peak = max(peak, equity)
        if peak <= 0:
            return 1.0
        worst = max(worst, 1.0 if equity <= 0 else 1.0 - equity / peak)
    return worst


def annualized_volatility(returns: Sequence[float], periods_per_year: float) -> float:
    """Desviación típica muestral anualizada. ``nan`` con < 2 retornos."""
    _check_ppy(periods_per_year)
    if len(returns) < 2:
        return math.nan
    return _sample_std(returns) * math.sqrt(periods_per_year)


def cagr(equity_curve: EquityCurve) -> float:
    """Crecimiento anual compuesto por tiempo de calendario (365,25 días). ``nan`` si no hay tiempo transcurrido."""
    _check_curve(equity_curve)
    if len(equity_curve) < 2:
        return math.nan
    (start, first), (end, last) = equity_curve[0], equity_curve[-1]
    years = (end - start) / timedelta(days=_DAYS_PER_YEAR)
    if first <= 0 or years <= 0:
        return math.nan
    if _ruined(equity_curve):
        return -1.0
    exponent = math.log(last / first) / years
    if exponent > _MAX_EXP:  # tramo muy corto con ganancia: el crecimiento anualizado no cabe en un float
        return math.inf
    return math.expm1(exponent)


def _ruined(equity_curve: EquityCurve) -> bool:
    """La cuenta llegó a 0 o menos en algún momento: después no hay nada que medir (igual que ``simple_returns``)."""
    return any(equity <= 0 for _, equity in equity_curve)


def observed_periods_per_year(equity_curve: EquityCurve) -> float:
    """Puntos por año que tiene de verdad la curva (para detectar una anualización equivocada)."""
    _check_curve(equity_curve)
    if len(equity_curve) < 2:
        return math.nan
    years = (equity_curve[-1][0] - equity_curve[0][0]) / timedelta(days=_DAYS_PER_YEAR)
    return (len(equity_curve) - 1) / years


# ---------------------------------------------------------------------------------------------- operaciones


@dataclass(frozen=True, slots=True)
class Trade:
    """Operación cerrada: de posición 0 a posición 0 en un activo. Importes en la moneda del activo."""

    instrument: Instrument
    direction: Direction  # LONG o SHORT
    opened_at: datetime
    closed_at: datetime
    gross_pnl: float  # resultado de precios, sin costes
    costs: float  # comisión + spread + slippage de las ejecuciones (prorrateados si una ejecución da la vuelta)
    entry_notional: float  # Σ |cantidad| × precio de las ejecuciones que abrieron o ampliaron la posición
    n_fills: int

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.costs

    @property
    def return_on_notional(self) -> float:
        """Resultado neto / nominal invertido (``nan`` si el nominal es 0)."""
        return self.net_pnl / self.entry_notional if self.entry_notional > 0 else math.nan


@dataclass(slots=True)
class _OpenTrade:
    direction: Direction
    opened_at: datetime
    position: float = 0.0
    cash_flow: float = 0.0
    costs: float = 0.0
    entry_notional: float = 0.0
    max_abs_position: float = 0.0
    n_fills: int = 0

    def add(self, quantity: float, price: float, costs: float) -> None:
        if self.position == 0 or (quantity > 0) == (self.position > 0):
            self.entry_notional += abs(quantity) * price
        self.position += quantity
        self.cash_flow -= quantity * price
        self.costs += costs
        self.max_abs_position = max(self.max_abs_position, abs(self.position))
        self.n_fills += 1

    def is_flat(self) -> bool:
        return abs(self.position) <= _QTY_EPS * max(1.0, self.max_abs_position)

    def close(self, instrument: Instrument, at: datetime) -> Trade:
        return Trade(
            instrument=instrument,
            direction=self.direction,
            opened_at=self.opened_at,
            closed_at=at,
            gross_pnl=self.cash_flow,
            costs=self.costs,
            entry_notional=self.entry_notional,
            n_fills=self.n_fills,
        )


@dataclass(frozen=True, slots=True)
class TradeBook:
    """Resultado de reconstruir operaciones: las cerradas (por fecha de cierre) y los activos con posición abierta."""

    closed: tuple[Trade, ...]
    open_instruments: tuple[Instrument, ...]


def _sorted_fills(fills: Sequence[Fill]) -> list[Fill]:
    for fill in fills:
        if fill.quantity == 0 or not math.isfinite(fill.quantity):
            raise ValueError(f"ejecución con cantidad no válida ({fill.quantity}) en {fill.instrument.symbol}")
        if not (math.isfinite(fill.price) and math.isfinite(fill.costs)):
            raise ValueError(
                f"ejecución con precio o costes no finitos ({fill.price}, {fill.costs}) en {fill.instrument.symbol}"
            )
    return sorted(fills, key=lambda f: f.filled_at)  # estable: con la misma fecha se respeta el orden de llegada


def build_trade_book(fills: Sequence[Fill]) -> TradeBook:
    """Reconstruye las operaciones a partir de las ejecuciones (ver reglas en el docstring del módulo)."""
    open_trades: dict[Instrument, _OpenTrade] = {}
    closed: list[Trade] = []
    for fill in _sorted_fills(fills):
        qty, price, costs = fill.quantity, fill.price, fill.costs
        current = open_trades.get(fill.instrument)
        if current is None:
            current = _OpenTrade(Direction.LONG if qty > 0 else Direction.SHORT, fill.filled_at)
            open_trades[fill.instrument] = current
        same_side = (qty > 0) == (current.position > 0) or current.position == 0
        if not same_side and abs(qty) > abs(current.position) * (1 + _QTY_EPS):
            # Da la vuelta: la parte que cierra termina esta operación y el resto abre otra.
            closing = -current.position
            share = abs(closing) / abs(qty)
            current.add(closing, price, costs * share)
            closed.append(current.close(fill.instrument, fill.filled_at))
            remainder = qty - closing
            current = _OpenTrade(Direction.LONG if remainder > 0 else Direction.SHORT, fill.filled_at)
            current.add(remainder, price, costs * (1 - share))
            open_trades[fill.instrument] = current
            continue
        current.add(qty, price, costs)
        if current.is_flat():
            closed.append(current.close(fill.instrument, fill.filled_at))
            del open_trades[fill.instrument]
    return TradeBook(closed=tuple(closed), open_instruments=tuple(open_trades))


def trades_from_fills(fills: Sequence[Fill]) -> list[Trade]:
    """Operaciones cerradas (de posición 0 a posición 0), en orden de cierre."""
    return list(build_trade_book(fills).closed)


def profit_factor(trades: Sequence[Trade]) -> float:
    """Σ ganancias netas / |Σ pérdidas netas|. Sin operaciones → ``nan``; ganancias sin pérdidas → ``inf``."""
    wins = math.fsum(t.net_pnl for t in trades if t.net_pnl > 0)
    losses = -math.fsum(t.net_pnl for t in trades if t.net_pnl < 0)
    if losses > 0:
        return wins / losses
    return math.inf if wins > 0 else math.nan


def expectancy(trades: Sequence[Trade]) -> float:
    """Resultado neto medio por operación (moneda del activo). Sin operaciones → ``nan``."""
    return math.fsum(t.net_pnl for t in trades) / len(trades) if trades else math.nan


def win_rate(trades: Sequence[Trade]) -> float:
    """Fracción de operaciones con resultado neto > 0. Sin operaciones → ``nan``."""
    return sum(1 for t in trades if t.net_pnl > 0) / len(trades) if trades else math.nan


def exposure(fills: Sequence[Fill], start: datetime, end: datetime) -> float:
    """Fracción del tiempo entre ``start`` y ``end`` con alguna posición abierta (en cualquier activo).

    Se mide por tiempo de calendario a partir de las fechas de las ejecuciones. ``nan`` si ``end <= start``.
    """
    if end <= start:
        return math.nan
    positions: dict[Instrument, _OpenTrade] = {}
    invested = timedelta(0)
    opened_since: datetime | None = None
    for fill in _sorted_fills(fills):
        was_invested = bool(positions)
        current = positions.setdefault(fill.instrument, _OpenTrade(Direction.LONG, fill.filled_at))
        current.add(fill.quantity, fill.price, 0.0)
        if current.is_flat():
            del positions[fill.instrument]
        if not was_invested and positions:
            opened_since = fill.filled_at
        elif was_invested and not positions and opened_since is not None:
            invested += _overlap(opened_since, fill.filled_at, start, end)
            opened_since = None
    if positions and opened_since is not None:
        invested += _overlap(opened_since, end, start, end)
    return invested / (end - start)


def _overlap(a: datetime, b: datetime, start: datetime, end: datetime) -> timedelta:
    return max(timedelta(0), min(b, end) - max(a, start))


# ---------------------------------------------------------------------------------------------- resumen


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    """Todas las métricas netas de costes de un tramo. ``nan`` = no definida (ver docstring del módulo)."""

    start: datetime
    end: datetime
    periods_per_year: float
    n_periods: int  # nº de retornos de la curva
    total_return: float
    cagr: float
    annual_volatility: float
    sharpe: float  # anualizado
    sortino: float  # anualizado
    max_drawdown: float
    n_trades: int  # operaciones cerradas
    open_trades: int  # activos con posición aún abierta al final
    win_rate: float
    profit_factor: float
    expectancy: float  # por operación, en moneda
    total_costs: float  # Σ costes de TODAS las ejecuciones del tramo
    exposure: float  # fracción del tiempo con posición

    def as_dict(self) -> dict[str, float]:
        """Métricas numéricas (sin las fechas) como diccionario ``nombre -> valor``."""
        return {f.name: float(getattr(self, f.name)) for f in fields(self) if f.name not in ("start", "end")}


def metrics_from_parts(
    equity_curve: EquityCurve,
    returns: Sequence[float],
    trades: Sequence[Trade],
    *,
    open_trades: int,
    total_costs: float,
    exposure_fraction: float,
    periods_per_year: float,
) -> PerformanceMetrics:
    """Monta ``PerformanceMetrics`` con piezas ya calculadas (lo usa el walk-forward al unir ventanas)."""
    _check_ppy(periods_per_year)
    if len(equity_curve) < 2:
        raise ValueError("la curva de equity necesita al menos 2 puntos")
    first, last = equity_curve[0][1], equity_curve[-1][1]
    return PerformanceMetrics(
        start=equity_curve[0][0],
        end=equity_curve[-1][0],
        periods_per_year=periods_per_year,
        n_periods=len(returns),
        total_return=(-1.0 if _ruined(equity_curve) else last / first - 1.0) if first > 0 else math.nan,
        cagr=cagr(equity_curve),
        annual_volatility=annualized_volatility(returns, periods_per_year),
        sharpe=sharpe_ratio(returns, periods_per_year),
        sortino=sortino_ratio(returns, periods_per_year),
        max_drawdown=max_drawdown(equity_curve),
        n_trades=len(trades),
        open_trades=open_trades,
        win_rate=win_rate(trades),
        profit_factor=profit_factor(trades),
        expectancy=expectancy(trades),
        total_costs=total_costs,
        exposure=exposure_fraction,
    )


def compute_metrics(equity_curve: EquityCurve, fills: Sequence[Fill], periods_per_year: float) -> PerformanceMetrics:
    """Métricas de un backtest: curva de equity (ya neta de costes) + sus ejecuciones."""
    book = build_trade_book(fills)
    _check_curve(equity_curve)
    if len(equity_curve) < 2:
        raise ValueError("la curva de equity necesita al menos 2 puntos")
    return metrics_from_parts(
        equity_curve,
        simple_returns(equity_curve),
        book.closed,
        open_trades=len(book.open_instruments),
        total_costs=math.fsum(f.costs for f in fills),
        exposure_fraction=exposure(fills, equity_curve[0][0], equity_curve[-1][0]),
        periods_per_year=periods_per_year,
    )
