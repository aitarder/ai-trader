"""Lectura y validación de ``config/portfolio.example.yaml`` (o ``config/portfolio.yaml`` si existe)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from core.config import load_config
from core.contracts import Direction, Horizon
from portfolio.market_context import MarketTypeConfig, SuggestedStopConfig
from portfolio.stops import StopPolicy
from portfolio.trade_budget import BudgetConfig
from portfolio.trade_plan import AvoidOpenConfig, PartialExitConfig, PlanConfig, VolSizingConfig


@dataclass(frozen=True, slots=True)
class CorrelationGroup:
    """Estrategias que votan casi lo mismo: cuentan como ``n / (1 + (n − 1)·rho)`` votos."""

    strategies: frozenset[str]
    rho: float


@dataclass(frozen=True, slots=True)
class PortfolioParams:
    """Parámetros del director. Ver comentarios del YAML para el significado de cada uno."""

    min_probability: float
    full_probability: float
    base_risk: float
    exit_threshold: float
    max_bar_age_days: float
    correlation_groups: tuple[CorrelationGroup, ...]
    mc_seed: int
    mc_paths: int
    mc_lookback: int
    mc_min_returns: int
    mc_horizons: Mapping[Horizon, int] = field(default_factory=dict)
    atr_period: int = 14
    atr_multiple: float = 2.0
    stop_min: float = 0.005
    stop_max: float = 0.30
    stop_policy: StopPolicy = field(default_factory=StopPolicy)  # decisión #29: fijo o trailing por operación
    max_exposure: float = (
        1.0  # tope del nominal por activo (fracción del capital): el de risk/ (max_exposure_per_asset)
    )
    max_risk_per_trade: float = 1.0  # tope del riesgo por operación de risk/ (risk_per_trade), para estimar costes
    # --- director v2 (S9) ---
    abstain_zero_confidence: bool = False  # DECISIÓN pendiente: FLAT con confidence 0 = abstención
    time_exit_enabled: bool = False
    time_exit_multiple: float = 2.0  # salida por tiempo = multiple × velas del horizonte de la entrada
    max_holding_bars: Mapping[str, int] = field(default_factory=dict)  # por estrategia, manda sobre lo anterior
    regime_category: str = "regimen"
    regime_max_age_days: float = 10.0  # un evento de régimen más viejo se ignora (régimen neutral)
    # LONG = risk-on, SHORT = risk-off, FLAT = neutral → multiplicadores de peso por estrategia y de base_risk
    regime_multipliers: Mapping[Direction, Mapping[str, float]] = field(default_factory=dict)
    regime_base_risk: Mapping[Direction, float] = field(default_factory=dict)
    # decisión #43: riesgo mínimo al pasar min_probability (el director reparte entre min_risk y base_risk según la
    # probabilidad). 0 = comportamiento anterior (de 0 a base_risk)
    min_risk: float = 0.0
    # --- gestión profesional (S35); todo desactivado por defecto, así que nada cambia si la config no lo trae ---
    daily_budget: BudgetConfig = field(default_factory=BudgetConfig)
    trade_plan: PlanConfig = field(default_factory=PlanConfig)
    vol_sizing: VolSizingConfig = field(default_factory=VolSizingConfig)
    partial_exits: PartialExitConfig = field(default_factory=PartialExitConfig)
    avoid_open: AvoidOpenConfig = field(default_factory=AvoidOpenConfig)
    # --- contexto de mercado (S36); apagado por defecto ---
    market_type: MarketTypeConfig = field(default_factory=MarketTypeConfig)
    suggested_stop: SuggestedStopConfig = field(default_factory=SuggestedStopConfig)
    hard_max_trades: int | None = None  # techo fijo de risk/ (max_trades_per_day): el presupuesto nunca lo pasa

    def __post_init__(self) -> None:
        if not 0.5 <= self.min_probability < self.full_probability <= 1:
            raise ValueError("hace falta 0,5 <= min_probability < full_probability <= 1")
        if not 0 < self.base_risk <= 1:
            raise ValueError("base_risk debe estar en (0, 1]")
        if not 0 <= self.min_risk <= self.base_risk:
            raise ValueError("min_risk debe estar entre 0 y base_risk")
        if not 0 <= self.exit_threshold <= 1:
            raise ValueError("exit_threshold debe estar entre 0 y 1")
        if self.max_bar_age_days <= 0:
            raise ValueError("max_bar_age_days debe ser positivo")
        seen: set[str] = set()
        for group in self.correlation_groups:
            if not 0 <= group.rho <= 1:
                raise ValueError(f"rho debe estar entre 0 y 1, recibido {group.rho}")
            if not group.strategies:
                raise ValueError("un grupo de correlación no puede estar vacío")
            repeated = seen & group.strategies
            if repeated:
                raise ValueError(f"estrategias en más de un grupo: {sorted(repeated)}")
            seen |= group.strategies
        if self.mc_paths < 1 or self.mc_lookback < 2 or not 2 <= self.mc_min_returns <= self.mc_lookback:
            raise ValueError("monte_carlo: n_paths >= 1 y 2 <= min_returns <= lookback")
        if set(self.mc_horizons) != set(Horizon) or any(v < 1 for v in self.mc_horizons.values()):
            raise ValueError("monte_carlo.horizons necesita short, medium y long como enteros >= 1")
        if self.atr_period < 1 or self.atr_multiple <= 0:
            raise ValueError("stop: atr_period >= 1 y atr_multiple > 0")
        if not 0 < self.stop_min <= self.stop_max < 1:
            raise ValueError("stop: hace falta 0 < min_distance <= max_distance < 1")
        if not 0 < self.max_exposure <= 1:
            raise ValueError("max_exposure debe estar en (0, 1]")
        if not 0 < self.max_risk_per_trade <= 1:
            raise ValueError("max_risk_per_trade debe estar en (0, 1]")
        if self.time_exit_multiple <= 0 or any(v < 1 for v in self.max_holding_bars.values()):
            raise ValueError("time_exit: horizon_multiple > 0 y max_holding_bars enteros >= 1")
        if self.regime_max_age_days <= 0:
            raise ValueError("regime.max_age_days debe ser positivo")
        for mults in self.regime_multipliers.values():
            if any(not 0 <= m <= 10 for m in mults.values()):
                raise ValueError("regime: los multiplicadores de estrategia deben estar entre 0 y 10")
        if any(not 0 <= m <= 1 for m in self.regime_base_risk.values()):
            raise ValueError("regime: base_risk_multiplier debe estar entre 0 y 1 (nunca aumenta el riesgo)")


def _number(section: Mapping[str, Any], key: str, where: str) -> float:
    value = section.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"config/portfolio.{where}{key} debe ser un número")
    return float(value)


def _integer(section: Mapping[str, Any], key: str, where: str) -> int:
    value = _number(section, key, where)
    if value != int(value):
        raise ValueError(f"config/portfolio.{where}{key} debe ser un entero")
    return int(value)


def _section(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"config/portfolio: falta la sección {key}")
    return value


def _stop_policy(stop: Mapping[str, Any]) -> StopPolicy:
    """Sección ``stop.kind`` (opcional): sin ella, valores por defecto de ``StopPolicy``."""
    raw = stop.get("kind")
    if raw is None:
        return StopPolicy()
    if not isinstance(raw, dict):
        raise ValueError("config/portfolio.stop.kind debe ser una sección")
    default = StopPolicy()
    horizons = raw.get("trailing_horizons")
    strategies = raw.get("trend_strategies")
    if (
        horizons is not None
        and not isinstance(horizons, list)
        or strategies is not None
        and not isinstance(strategies, list)
    ):
        raise ValueError("config/portfolio.stop.kind: trailing_horizons y trend_strategies deben ser listas")
    return StopPolicy(
        mode=str(raw.get("mode", default.mode)),
        trailing_horizons=default.trailing_horizons
        if horizons is None
        else frozenset(Horizon(str(h)) for h in horizons),
        trend_strategies=default.trend_strategies if strategies is None else frozenset(str(x) for x in strategies),
    )


def params_from_dict(
    data: Mapping[str, Any],
    *,
    max_exposure: float = 1.0,
    max_risk_per_trade: float = 1.0,
    hard_max_trades: int | None = None,
    session_close: Mapping[str, Any] | None = None,
) -> PortfolioParams:
    """Convierte el diccionario del YAML en ``PortfolioParams`` validados.

    ``max_exposure`` = ``max_exposure_per_asset`` y ``max_risk_per_trade`` = ``risk_per_trade`` de
    ``config/risk_limits``: con ellos se estima el coste sobre el nominal que ``risk/`` aprobaría de verdad (si no,
    con comisión mínima, el coste porcentual sale demasiado bajo). ``hard_max_trades`` = ``max_trades_per_day`` de
    ``config/risk_limits`` (techo del presupuesto diario) y ``session_close`` = sección homónima de ``config/data``
    (horarios para evitar la apertura).
    """
    groups: list[CorrelationGroup] = []
    for raw in data.get("correlation_groups") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("strategies"), list):
            raise ValueError("config/portfolio.correlation_groups: cada grupo necesita strategies (lista) y rho")
        groups.append(CorrelationGroup(frozenset(str(s) for s in raw["strategies"]), _number(raw, "rho", "grupo.")))
    time_exit = data.get("time_exit") or {}
    regime = data.get("regime") or {}
    if not isinstance(time_exit, dict) or not isinstance(regime, dict):
        raise ValueError("config/portfolio: time_exit y regime deben ser secciones")
    abstain = data.get("abstain_zero_confidence", False)
    enabled = time_exit.get("enabled", False)
    if not isinstance(abstain, bool) or not isinstance(enabled, bool):
        raise ValueError("config/portfolio: abstain_zero_confidence y time_exit.enabled deben ser true/false")
    holding = time_exit.get("max_holding_bars") or {}
    regime_mults: dict[Direction, dict[str, float]] = {}
    regime_risk: dict[Direction, float] = {}
    for key, direction in (("risk_on", Direction.LONG), ("risk_off", Direction.SHORT), ("neutral", Direction.FLAT)):
        sub = regime.get(key)
        if sub is None:
            continue
        if not isinstance(sub, dict):
            raise ValueError(f"config/portfolio.regime.{key} debe ser una sección")
        regime_risk[direction] = (
            _number(sub, "base_risk_multiplier", f"regime.{key}.") if ("base_risk_multiplier" in sub) else 1.0
        )
        mults = sub.get("strategy_multipliers") or {}
        regime_mults[direction] = {str(k): _number(mults, k, f"regime.{key}.strategy_multipliers.") for k in mults}
    mc = _section(data, "monte_carlo")
    policy = _stop_policy(_section(data, "stop"))
    horizons = _section(mc, "horizons")
    stop = _section(data, "stop")
    return PortfolioParams(
        min_probability=_number(data, "min_probability", ""),
        full_probability=_number(data, "full_probability", ""),
        base_risk=_number(data, "base_risk", ""),
        exit_threshold=_number(data, "exit_threshold", ""),
        max_bar_age_days=_number(data, "max_bar_age_days", ""),
        correlation_groups=tuple(groups),
        mc_seed=_integer(mc, "seed", "monte_carlo."),
        mc_paths=_integer(mc, "n_paths", "monte_carlo."),
        mc_lookback=_integer(mc, "lookback", "monte_carlo."),
        mc_min_returns=_integer(mc, "min_returns", "monte_carlo."),
        mc_horizons={h: _integer(horizons, h.value, "monte_carlo.horizons.") for h in Horizon},
        atr_period=_integer(stop, "atr_period", "stop."),
        atr_multiple=_number(stop, "atr_multiple", "stop."),
        stop_min=_number(stop, "min_distance", "stop."),
        stop_max=_number(stop, "max_distance", "stop."),
        stop_policy=policy,
        max_exposure=max_exposure,
        max_risk_per_trade=max_risk_per_trade,
        abstain_zero_confidence=abstain,
        time_exit_enabled=enabled,
        time_exit_multiple=(
            _number(time_exit, "horizon_multiple", "time_exit.") if "horizon_multiple" in time_exit else 2.0
        ),
        max_holding_bars={str(k): _integer(holding, k, "time_exit.max_holding_bars.") for k in holding},
        regime_category=str(regime.get("category", "regimen")),
        regime_max_age_days=_number(regime, "max_age_days", "regime.") if "max_age_days" in regime else 10.0,
        regime_multipliers=regime_mults,
        regime_base_risk=regime_risk,
        min_risk=float(data.get("min_risk", 0.0)),
        daily_budget=BudgetConfig.from_dict(data.get("daily_budget")),
        trade_plan=PlanConfig.from_dict(data.get("trade_plan")),
        vol_sizing=VolSizingConfig.from_dict(data.get("vol_sizing")),
        partial_exits=PartialExitConfig.from_dict(data.get("partial_exits")),
        avoid_open=AvoidOpenConfig.from_dict(data.get("avoid_open"), session_close),
        market_type=MarketTypeConfig.from_dict(data.get("market_type")),
        suggested_stop=SuggestedStopConfig.from_dict(data.get("suggested_stop")),
        hard_max_trades=hard_max_trades,
    )


def _risk_number(risk: Mapping[str, Any], key: str) -> float:
    value = risk.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"config/risk_limits.{key} debe ser un número")
    return float(value)


def load_params() -> PortfolioParams:
    """Parámetros de ``config/portfolio(.example).yaml`` + los topes de exposición y de riesgo por operación de
    ``config/risk_limits``."""
    risk = load_config("risk_limits")
    max_trades = risk.get("max_trades_per_day")
    session_close = load_config("data").get("session_close")
    return params_from_dict(
        load_config("portfolio"),
        max_exposure=_risk_number(risk, "max_exposure_per_asset"),
        max_risk_per_trade=_risk_number(risk, "risk_per_trade"),
        hard_max_trades=None if max_trades is None else int(max_trades),
        session_close=session_close if isinstance(session_close, dict) else None,
    )
