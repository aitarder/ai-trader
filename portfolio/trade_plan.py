"""Plan por operación y gestión «de profesional» (bloque S35): entrada, stop y objetivo, tamaño según volatilidad,
salidas parciales y evitar los primeros minutos tras la apertura.

Todo son funciones puras y deterministas; el director (``portfolio.director``) las llama al proponer una entrada.
Nada de aquí cambia ``core/``: el plan se guarda en el director (``plans``) y se resume en ``TradeProposal.reason``.

Plan:
- entrada = último cierre conocido (la orden se ejecuta en la vela siguiente, así que es una referencia);
- stop = ``stop_distance`` (ATR, decisión de S2);
- objetivo = ``target_sigma_multiple`` × σ de los retornos por vela × √(velas del horizonte): el movimiento
  «normal» que cabe esperar a favor en el horizonte de la operación;
- beneficio esperado / riesgo = (objetivo − costes) / (stop + costes), con los costes de ida y vuelta como fracción
  del nominal. Si es menor que ``min_reward_risk`` (por defecto 2) la entrada se rechaza.

Tamaño según volatilidad: además de que el stop va en ATR (más volatilidad → menos unidades), el riesgo propuesto se
reduce cuando la volatilidad reciente supera a la habitual del activo (nunca se amplía).

Salidas parciales (opcional): niveles en múltiplos de R (p. ej. cerrar la mitad al llegar a +1 R) y, si se pide,
mover el stop a la entrada. El plan las describe; ejecutarlas es cosa del motor.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from core.contracts import AssetClass, Direction, Instrument
from core.market_calendar import EARLY_CLOSE, NEW_YORK, UsMarketCalendar
from core.stops import TrailTighten

_SESSION_CLASSES = frozenset({AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX})  # lo demás no tiene apertura diaria
_US_CALENDAR = UsMarketCalendar()


def _as_number(data: Mapping[str, Any], key: str, where: str, default: float) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{where}.{key} debe ser un número")
    return float(value)


def _as_bool(data: Mapping[str, Any], key: str, where: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{where}.{key} debe ser true o false")
    return value


def _hhmm(value: Any) -> time:
    hour, minute = str(value).split(":")
    return time(int(hour), int(minute))


@dataclass(frozen=True, slots=True)
class PlanConfig:
    """``trade_plan`` de la config del director."""

    enabled: bool = False
    min_reward_risk: float = 2.0
    target_sigma_multiple: float = 1.0
    max_target_distance: float = 0.9

    def __post_init__(self) -> None:
        if self.min_reward_risk <= 0 or self.target_sigma_multiple <= 0 or not 0 < self.max_target_distance < 1:
            raise ValueError(
                "trade_plan: min_reward_risk > 0, target_sigma_multiple > 0 y max_target_distance en (0, 1)"
            )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> PlanConfig:
        if not data:
            return cls()
        d, w = cls(), "trade_plan"
        return cls(
            _as_bool(data, "enabled", w, d.enabled),
            _as_number(data, "min_reward_risk", w, d.min_reward_risk),
            _as_number(data, "target_sigma_multiple", w, d.target_sigma_multiple),
            _as_number(data, "max_target_distance", w, d.max_target_distance),
        )


@dataclass(frozen=True, slots=True)
class VolSizingConfig:
    """``vol_sizing``: reduce el riesgo si la volatilidad reciente supera a la habitual del activo."""

    enabled: bool = False
    short_window: int = 20
    min_scale: float = 0.5

    def __post_init__(self) -> None:
        if self.short_window < 2 or not 0 < self.min_scale <= 1:
            raise ValueError("vol_sizing: short_window >= 2 y min_scale en (0, 1]")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> VolSizingConfig:
        if not data:
            return cls()
        d, w = cls(), "vol_sizing"
        window = _as_number(data, "short_window", w, d.short_window)
        if window != int(window):
            raise ValueError("vol_sizing.short_window debe ser un entero")
        return cls(_as_bool(data, "enabled", w, d.enabled), int(window), _as_number(data, "min_scale", w, d.min_scale))


@dataclass(frozen=True, slots=True)
class PartialLevel:
    at_r: float  # nivel de beneficio en múltiplos de R (distancia al stop)
    close_fraction: float  # fracción de la posición que se cierra en ese nivel


def _tighten(raw: Any) -> TrailTighten | None:
    """Sección ``partial_exits.tighten`` (opcional; ``enabled: false`` la apaga)."""
    w, d = "partial_exits.tighten", TrailTighten()
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError(f"{w} debe ser una sección")
    if not _as_bool(raw, "enabled", w, False):
        return None
    return TrailTighten(
        _as_number(raw, "start_r", w, d.start_r),
        _as_number(raw, "end_r", w, d.end_r),
        _as_number(raw, "end_fraction", w, d.end_fraction),
        _as_number(raw, "min_distance", w, d.min_distance),
    )


@dataclass(frozen=True, slots=True)
class PartialExitConfig:
    """``partial_exits`` (opcional, desactivado por defecto)."""

    enabled: bool = False
    levels: tuple[PartialLevel, ...] = (PartialLevel(1.0, 0.5),)
    move_stop_to_breakeven: bool = True
    # Decisión #50: tras la primera salida parcial, el stop del resto pasa a seguir al precio (trailing, misma
    # distancia) sin bajar nunca de la entrada. Así lo ganado no se devuelve entero.
    trail_after_first: bool = False
    # Decisión #60: además, ese trailing se acerca al precio según crece la ganancia (``None`` = distancia fija).
    tighten: TrailTighten | None = None

    def __post_init__(self) -> None:
        if any(lv.at_r <= 0 or not 0 < lv.close_fraction < 1 for lv in self.levels):
            raise ValueError("partial_exits: at_r > 0 y close_fraction en (0, 1)")
        if sum(lv.close_fraction for lv in self.levels) >= 1:
            raise ValueError("partial_exits: la suma de close_fraction debe ser < 1 (queda un resto hasta el objetivo)")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> PartialExitConfig:
        if not data:
            return cls()
        d, w = cls(), "partial_exits"
        raw = data.get("levels")
        levels = d.levels
        if raw is not None:
            if not isinstance(raw, list):
                raise ValueError("partial_exits.levels debe ser una lista")
            levels = tuple(
                PartialLevel(_as_number(x, "at_r", w, 1.0), _as_number(x, "close_fraction", w, 0.5))
                for x in raw
                if isinstance(x, dict)
            )
        return cls(
            _as_bool(data, "enabled", w, d.enabled),
            levels,
            _as_bool(data, "move_stop_to_breakeven", w, d.move_stop_to_breakeven),
            _as_bool(data, "trail_after_first", w, d.trail_after_first),
            _tighten(data.get("tighten")),
        )


@dataclass(frozen=True, slots=True)
class AvoidOpenConfig:
    """``avoid_open``: no entrar en los primeros ``minutes`` tras la apertura (solo con velas intradía)."""

    enabled: bool = False
    minutes: int = 30
    sessions: Mapping[str, tuple[str, time, time]] = field(
        default_factory=dict
    )  # bolsa → (zona horaria, apertura, cierre)

    def __post_init__(self) -> None:
        if self.minutes < 0:
            raise ValueError("avoid_open.minutes no puede ser negativo")

    @classmethod
    def from_dict(
        cls, data: Mapping[str, Any] | None, session_close: Mapping[str, Any] | None = None
    ) -> AvoidOpenConfig:
        """``session_close``: sección homónima de ``config/data`` (zona horaria y ``open`` de cada bolsa)."""
        if not data:
            return cls()
        d, w = cls(), "avoid_open"
        minutes = _as_number(data, "minutes", w, d.minutes)
        if minutes != int(minutes):
            raise ValueError("avoid_open.minutes debe ser un entero")
        sessions: dict[str, tuple[str, time, time]] = {}
        for exchange, spec in (session_close or {}).items():
            if isinstance(spec, dict) and {"open", "time", "timezone"} <= spec.keys():
                sessions[str(exchange).upper()] = (
                    str(spec["timezone"]),
                    _hhmm(spec["open"]),
                    _hhmm(spec["time"]),
                )
        return cls(_as_bool(data, "enabled", w, d.enabled), int(minutes), sessions)

    def fills_in_open_window(self, instrument: Instrument, sent_at: datetime) -> bool:
        """¿Una orden enviada en ``sent_at`` se ejecutaría en la subasta o en los primeros ``minutes`` de la sesión?

        El director lo pregunta para el cierre de la vela (``Bar.timestamp``: cuando sale la orden en el backtest) y
        para la hora a la que decide (cuando sale en vivo). Fuera de la sesión (tras el cierre, antes de abrir o en fin
        de semana) la orden espera a la siguiente apertura → ``True``. En Nueva York manda el calendario real: el 24 de
        diciembre cierra a las 13:00 y una entrada de las 13:05 se quedaba en cola hasta el lunes. Una bolsa sin
        horario propio usa el de ``default``, como en ``data/``. Cripto, forex y futuros → ``False``."""
        if self.minutes == 0 or instrument.asset_class not in _SESSION_CLASSES:
            return False
        key = "DEFAULT" if instrument.exchange is None else instrument.exchange.upper()
        spec = self.sessions.get(key, self.sessions.get("DEFAULT"))
        if spec is None:
            return False
        zone, opens, closes = spec
        sent = sent_at.astimezone(ZoneInfo(zone))
        if zone == NEW_YORK:
            if not _US_CALENDAR.is_trading_day(sent.date()):
                return True
            if _US_CALENDAR.is_early_close(sent.date()):
                closes = min(closes, EARLY_CLOSE)
        elif sent.weekday() >= 5:
            return True
        if not opens <= sent.time() < closes:
            return True
        opened = sent.replace(hour=opens.hour, minute=opens.minute, second=0, microsecond=0)
        return (sent - opened).total_seconds() < self.minutes * 60


@dataclass(frozen=True, slots=True)
class PartialExit:
    at_price: float
    at_r: float
    close_fraction: float


@dataclass(frozen=True, slots=True)
class TradePlan:
    """Entrada, stop y objetivo de una operación, con su razonamiento."""

    instrument: Instrument
    created_at: datetime
    direction: Direction
    entry: float
    stop: float
    target: float
    stop_distance: float
    target_distance: float
    cost_fraction: float
    reward_risk: float  # (objetivo − costes) / (stop + costes)
    partials: tuple[PartialExit, ...] = ()
    move_stop_to_breakeven: bool = False
    trail_after_partial: bool = False  # decisión #50: tras el primer parcial, stop trailing con suelo en la entrada

    def summary(self) -> str:
        text = (
            f"plan: entrada {self.entry:.4g}, stop {self.stop:.4g} (−{self.stop_distance:.2%}), "
            f"objetivo {self.target:.4g} (+{self.target_distance:.2%}), beneficio/riesgo {self.reward_risk:.2f} "
            f"neto de costes {self.cost_fraction:.2%}"
        )
        if self.partials:
            text += f"; {self.partials_summary()}"
        return text

    def partials_summary(self) -> str:
        """Solo las salidas parciales (cuando el plan no tiene objetivo: ``trade_plan`` apagado)."""
        parts = ", ".join(f"{p.close_fraction:.0%} a +{p.at_r:g}R ({p.at_price:.4g})" for p in self.partials)
        return (
            f"parciales: {parts}"
            + ("; stop a entrada tras el primero" if self.move_stop_to_breakeven else "")
            + ("; luego el stop sigue al precio" if self.trail_after_partial else "")
        )


def target_distance(returns: Sequence[float], horizon_bars: int, cfg: PlanConfig) -> float:
    """Distancia al objetivo (fracción del precio): ``k × σ × √horizonte``, con tope."""
    sigma = statistics.pstdev(returns) if len(returns) > 1 else 0.0
    return min(cfg.max_target_distance, cfg.target_sigma_multiple * sigma * math.sqrt(horizon_bars))


def build_plan(
    instrument: Instrument,
    now: datetime,
    direction: Direction,
    entry: float,
    stop_distance: float,
    target_dist: float,
    cost_fraction: float,
    partial_cfg: PartialExitConfig,
) -> TradePlan:
    """Plan de la operación. ``reward_risk`` descuenta los costes de ida y vuelta de ambos lados."""
    sign = 1.0 if direction is Direction.LONG else -1.0
    reward_risk = (target_dist - cost_fraction) / (stop_distance + cost_fraction)
    partials: tuple[PartialExit, ...] = ()
    if partial_cfg.enabled:
        partials = tuple(
            PartialExit(entry * (1 + sign * lv.at_r * stop_distance), lv.at_r, lv.close_fraction)
            for lv in partial_cfg.levels
            if lv.at_r * stop_distance < target_dist  # un parcial más allá del objetivo no tiene sentido
        )
    return TradePlan(
        instrument=instrument,
        created_at=now,
        direction=direction,
        entry=entry,
        stop=entry * (1 - sign * stop_distance),
        target=entry * (1 + sign * target_dist),
        stop_distance=stop_distance,
        target_distance=target_dist,
        cost_fraction=cost_fraction,
        reward_risk=reward_risk,
        partials=partials,
        move_stop_to_breakeven=bool(partials) and partial_cfg.move_stop_to_breakeven,
        trail_after_partial=bool(partials) and partial_cfg.trail_after_first,
    )


def volatility_scale(returns: Sequence[float], cfg: VolSizingConfig) -> tuple[float, str]:
    """Factor (``min_scale``..1) del riesgo: σ habitual / σ reciente si la reciente es mayor; nunca amplía."""
    if not cfg.enabled:
        return 1.0, ""
    if len(returns) < 2 * cfg.short_window:
        return 1.0, "volatilidad: historia corta, sin ajuste"
    recent = statistics.pstdev(returns[-cfg.short_window :])
    usual = statistics.pstdev(returns)
    if recent <= 0 or recent <= usual:
        return 1.0, f"volatilidad reciente {recent:.2%} ≤ habitual {usual:.2%}: riesgo completo"
    scale = max(cfg.min_scale, usual / recent)
    return scale, f"volatilidad reciente {recent:.2%} > habitual {usual:.2%}: riesgo × {scale:.2f}"
