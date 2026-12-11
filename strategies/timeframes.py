"""Confirmación de varios plazos — semana, día y hora (``multi_timeframe_v1``, horizonte MEDIUM). Bloque C30.

Idea del trader profesional: una señal a favor de la tendencia de VARIOS plazos a la vez es más fiable que la de uno
solo. Esta estrategia no mira más que las velas que recibe: a partir de ellas fabrica los demás plazos agrupando velas
(point-in-time: solo usa velas ya cerradas hasta ``now``).

- **Plazo base.** Se deduce de la mediana del tiempo entre velas: menos de 20 h = velas intradía (la base hace de
  "hora";
  día y semana se agrupan a partir de ella); de 20 h a 4 días = velas diarias (día = la base; semana = agrupada por
  semana ISO); más de 4 días = solo "semana".
- **Semana en curso.** La última vela semanal (o diaria) puede estar a medias: es lo que se sabe hoy, no se espera al
  cierre.
- **Tendencia de cada plazo:** signo de (media rápida − media lenta) / media lenta con ``fast_ma`` y ``slow_ma`` velas
  DE
  ESE PLAZO. Si |separación| < ``min_gap`` el plazo es lateral (FLAT).
- **Voto:** solo si hay al menos ``min_frames`` plazos con historia suficiente y TODOS (los que haya) apuntan al mismo
  lado; si no, FLAT con el motivo. ``strength`` = media de |separación| / ``full_gap`` (recortada a 0..1);
  ``confidence`` = 0,5 con dos plazos y 0,75 con tres.

Se puede usar también como filtro de otras estrategias con ``timeframe_view`` (``consensus``: lado común o ``None``).
Si los plazos quedan sin historia (p. ej. la semana con pocas velas diarias) no cuentan: el motivo lo dice.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import fmean, median

from core.contracts import Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01, sma
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "multi_timeframe_v1"
HOUR, DAY, WEEK = "hora", "día", "semana"
_FRAME_ORDER = (WEEK, DAY, HOUR)
INTRADAY_LIMIT = timedelta(hours=20)
DAILY_LIMIT = timedelta(days=4)


def week_key(bar: Bar) -> Hashable:
    iso = bar.timestamp.astimezone(UTC).isocalendar()
    return (iso.year, iso.week)


def day_key(bar: Bar) -> Hashable:
    return bar.timestamp.astimezone(UTC).date()


def resample(bars: Sequence[Bar], key: Callable[[Bar], Hashable]) -> list[Bar]:
    """Agrupa velas consecutivas con la misma ``key`` en una vela: apertura de la primera, máximo, mínimo, cierre de la
    última y volumen total. ``timestamp`` y ``available_at`` son los de la última vela del grupo (nunca anteriores a lo
    que se sabía de verdad)."""
    groups: list[list[Bar]] = []
    last: Hashable | None = None
    for bar in bars:
        k = key(bar)
        if groups and k == last:
            groups[-1].append(bar)
        else:
            groups.append([bar])
            last = k
    return [
        Bar(
            instrument=g[0].instrument,
            timestamp=g[-1].timestamp,
            available_at=max(b.available_at for b in g),
            open=g[0].open,
            high=max(b.high for b in g),
            low=min(b.low for b in g),
            close=g[-1].close,
            volume=sum(b.volume for b in g),
        )
        for g in groups
    ]


def base_step(bars: Sequence[Bar]) -> timedelta | None:
    """Mediana del tiempo entre velas consecutivas (``None`` con menos de 2 velas)."""
    if len(bars) < 2:
        return None
    return timedelta(
        seconds=median((b.timestamp - a.timestamp).total_seconds() for a, b in zip(bars, bars[1:], strict=False))
    )


def build_frames(bars: Sequence[Bar]) -> dict[str, list[Bar]]:
    """Los plazos que se pueden formar con ``bars`` (semana, día y/o hora), cada uno como lista de velas."""
    step = base_step(bars)
    if step is None:
        return {}
    if step < INTRADAY_LIMIT:
        return {HOUR: list(bars), DAY: resample(bars, day_key), WEEK: resample(bars, week_key)}
    if step < DAILY_LIMIT:
        return {DAY: list(bars), WEEK: resample(bars, week_key)}
    return {WEEK: list(bars)}


@dataclass(frozen=True, slots=True)
class FrameTrend:
    """Tendencia de un plazo."""

    name: str
    direction: Direction  # LONG, SHORT o FLAT (lateral)
    gap: float  # (rápida − lenta) / lenta, con signo


@dataclass(frozen=True, slots=True)
class TimeframeView:
    """Plazos con historia (``frames``), sin ella (``missing``) y ``consensus`` (lado común o ``None``)."""

    frames: tuple[FrameTrend, ...]
    missing: tuple[str, ...]
    consensus: Direction | None

    def describe(self) -> str:
        sym = {Direction.LONG: "alcista", Direction.SHORT: "bajista", Direction.FLAT: "lateral"}
        text = ", ".join(f"{f.name} {sym[f.direction]} ({f.gap:+.2%})" for f in self.frames)
        if self.missing:
            text += f"; sin historia: {', '.join(self.missing)}"
        return text


def frame_trend(name: str, bars: Sequence[Bar], fast: int, slow: int, min_gap: float) -> FrameTrend | None:
    """Tendencia de un plazo, o ``None`` si no hay ``slow`` velas."""
    if len(bars) < slow:
        return None
    closes = [b.close for b in bars]
    slow_ma = sma(closes, slow)
    gap = (sma(closes, fast) - slow_ma) / slow_ma
    if abs(gap) < min_gap:
        return FrameTrend(name, Direction.FLAT, gap)
    return FrameTrend(name, Direction.LONG if gap > 0 else Direction.SHORT, gap)


def timeframe_view(
    bars: Sequence[Bar], *, fast: int = 5, slow: int = 20, min_gap: float = 0.002, min_frames: int = 2
) -> TimeframeView:
    """Lee la tendencia de cada plazo y busca el consenso (todos los plazos con historia, mismo lado y no laterales)."""
    frames = build_frames(bars)
    trends: list[FrameTrend] = []
    missing: list[str] = []
    for name in _FRAME_ORDER:
        if name not in frames:
            continue
        trend = frame_trend(name, frames[name], fast, slow, min_gap)
        if trend is None:
            missing.append(name)
        else:
            trends.append(trend)
    consensus: Direction | None = None
    if len(trends) >= min_frames:
        sides = {t.direction for t in trends}
        if len(sides) == 1 and Direction.FLAT not in sides:
            consensus = trends[0].direction
    return TimeframeView(tuple(trends), tuple(missing), consensus)


class MultiTimeframeStrategy(BaseStrategy):
    """Solo vota cuando la tendencia de semana, día y hora (los plazos disponibles) coincide."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "fast_ma", "slow_ma", "min_frames")
        require_positive(p, "full_gap")
        if p["fast_ma"] >= p["slow_ma"]:
            raise ValueError("fast_ma debe ser menor que slow_ma")
        if not 0 <= p["min_gap"] < p["full_gap"]:
            raise ValueError("min_gap debe estar entre 0 y full_gap")
        if not 2 <= p["min_frames"] <= 3:
            raise ValueError("min_frames debe ser 2 o 3 (con 1 plazo no hay nada que confirmar)")
        self.fast = int(p["fast_ma"])
        self.slow = int(p["slow_ma"])
        self.min_gap = p["min_gap"]
        self.full_gap = p["full_gap"]
        self.min_frames = int(p["min_frames"])
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="tendencia",
                horizon=Horizon.MEDIUM,
                description="Confirmación de varios plazos: solo vota si semana, día y hora coinciden",
                params=p,
                min_history=self.slow,
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        view = timeframe_view(bars, fast=self.fast, slow=self.slow, min_gap=self.min_gap, min_frames=self.min_frames)
        if len(view.frames) < self.min_frames:
            return self._flat(
                instrument, now, f"pocos plazos con historia ({len(view.frames)}/{self.min_frames}): {view.describe()}"
            )
        if view.consensus is None:
            return self._flat(instrument, now, f"plazos que no coinciden: {view.describe()}")
        strength = clip01(fmean(abs(f.gap) for f in view.frames) / self.full_gap)
        confidence = 0.75 if len(view.frames) >= 3 else 0.5
        word = "alcista" if view.consensus is Direction.LONG else "bajista"
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=view.consensus,
            strength=strength,
            confidence=confidence,
            horizon=self.metadata.horizon,
            reason=f"{len(view.frames)} plazos {word}s a la vez: {view.describe()}",
        )
