"""Distancia al stop (paso 7 de S2): ``atr_multiple × ATR(n) / precio``, recortada a [mínimo, máximo]."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from core.contracts import Bar, Direction, Horizon, Signal, StopKind

_VERSION = re.compile(r"_v\d+$")


def family(strategy_id: str) -> str:
    """La estrategia sin su versión: ``trend_v1`` y ``trend_v2`` son ``trend`` (miran lo mismo)."""
    return _VERSION.sub("", strategy_id)


def true_range(bar: Bar, prev_close: float) -> float:
    """Rango verdadero: max(high − low, |high − cierre anterior|, |low − cierre anterior|)."""
    return max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close))


def atr(bars: Sequence[Bar], period: int) -> float:
    """ATR simple: media de los ``period`` últimos rangos verdaderos. Necesita ``period + 1`` velas."""
    if period < 1 or len(bars) < period + 1:
        raise ValueError(f"ATR({period}) necesita {period + 1} velas y hay {len(bars)}")
    tail = bars[-(period + 1) :]
    ranges = [true_range(cur, prev.close) for prev, cur in zip(tail[:-1], tail[1:], strict=True)]
    return sum(ranges) / period


def stop_distance(bars: Sequence[Bar], *, period: int, multiple: float, minimum: float, maximum: float) -> float:
    """Distancia al stop como fracción del último cierre, entre ``minimum`` y ``maximum``."""
    raw = multiple * atr(bars, period) / bars[-1].close
    return min(maximum, max(minimum, raw))


@dataclass(frozen=True, slots=True)
class StopPolicy:
    """Regla (decisión #29) con la que el director elige el tipo de stop de cada operación nueva.

    ``mode``: ``"auto"`` (la regla de abajo), ``"fixed"`` (todo fijo) o ``"trailing"`` (todo trailing); los dos
    últimos existen para que la validación compare ambos tipos con todo lo demás igual.

    Regla ``auto``: trailing si el horizonte de la entrada está en ``trailing_horizons`` Y las estrategias de
    ``trend_strategies`` aportan más de la mitad del peso (strength × confidence) de las señales a favor; fijo en
    el resto (reversión a la media, estacionalidad, resultados...: ahí dejar correr no tiene sentido).
    """

    mode: str = "auto"
    trailing_horizons: frozenset[Horizon] = frozenset({Horizon.MEDIUM, Horizon.LONG})
    trend_strategies: frozenset[str] = field(
        default_factory=lambda: frozenset({"trend_v1", "momentum_v1", "tsmom_v1", "breakout_v1", "squeeze_v1"})
    )

    def __post_init__(self) -> None:
        if self.mode not in ("auto", "fixed", "trailing"):
            raise ValueError(f"stop_policy.mode debe ser auto, fixed o trailing, recibido {self.mode!r}")


def choose_stop_kind(
    policy: StopPolicy, signals: Sequence[Signal], direction: Direction, horizon: Horizon
) -> tuple[StopKind, str]:
    """Tipo de stop de una entrada y el motivo (para el diario). Determinista: mismas señales, mismo resultado."""
    if policy.mode == "fixed":
        return StopKind.FIXED, "stop fijo (forzado por config)"
    if policy.mode == "trailing":
        return StopKind.TRAILING, "stop trailing (forzado por config)"
    in_favor = [s for s in signals if s.direction is direction]
    total = sum(s.strength * s.confidence for s in in_favor)
    trending_families = {family(sid) for sid in policy.trend_strategies}  # trend_v2 sigue tendencias igual que trend_v1
    trend = sum(s.strength * s.confidence for s in in_favor if family(s.strategy_id) in trending_families)
    trending = total > 0 and trend > total / 2
    if horizon in policy.trailing_horizons and trending:
        return StopKind.TRAILING, f"stop trailing (tendencia {trend / total:.0%} del voto, horizonte {horizon.value})"
    why = "poca tendencia en el voto" if horizon in policy.trailing_horizons else f"horizonte {horizon.value}"
    return StopKind.FIXED, f"stop fijo ({why})"
