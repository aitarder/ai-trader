"""Validación con datos reales de TODAS las estrategias (bloque V1): un solo comando.

Uso (PowerShell, en la carpeta del repo, con ``pip install -e ".[dev,data,sources]"``; ver ``validation/README.md``):

    python -m tools.validar_todo --descargar                      # descarga el universo y valida todo
    python -m tools.validar_todo --solo-descargar                 # solo descarga
    python -m tools.validar_todo --estrategias trend_v1 --rapido  # prueba corta
    python -m tools.validar_todo --stops fijo trailing            # compara tipos de stop (si el motor lo admite)
    python -m tools.validar_todo --marco 1h --descargar           # velas de 1 h (S24), con IB Gateway abierto

Marco de 1 h (``--marco 1h``, bloque S24): las mismas estrategias, el mismo motor y los mismos umbrales, pero con velas
de 1 h de la sesión (C23) en un almacén propio (``data_store/bars_1h``: nunca se mezclan con las diarias). Bolsa con
``ibkr:1h`` (por defecto; historia de años, necesita TWS/IB Gateway) o ``yahoo:1h`` (solo ~730 días: no llega al
tramo de desarrollo de ``config/data``, así que sirve para descargar pero no para validar); cripto con
``ccxt:<exchange>:1h``. Los índices (``^GSPC``) no tienen velas de 1 h gratis y se quitan de lo operado; el VIX se
sigue leyendo en diario (solo es referencia). Sharpe y drawdown se miden igual que en diario: sobre la equity de
cierre de cada día (``daily_equity``), así que ``periods_per_year`` no cambia.

Qué hace, sin duplicar lógica (todo lo importante vive en ``data/``, ``engine/``, ``risk/`` y ``validation/``):

1. **Datos** (``--descargar``): descarga con ``data.ingest`` (Yahoo, CCXT) el universo de
   ``config/validation_universe.example.yaml`` (ETF grandes, índice, cripto y VIX; solo fuentes gratis).
2. **Validación de cada estrategia** del catálogo (``strategies/``): backtest con el motor real y los costes reales
   de ``risk/costs.py``, UNA estrategia cada vez, y el pipeline de ``validation/``: walk-forward con purga y embargo
   dentro del tramo de desarrollo (el tramo OOS de ``config/data`` NO se lee), CPCV, Sharpe deflactado con el registro
   de pruebas (cada variante cuenta), PBO y robustez con la rejilla de I3 (pasos relativos, absolutos y en espejo).
3. **Stop fijo frente a trailing**: solo si ``EngineConfig`` lo admite (hoy no; ver ``trailing_stop_field``).
4. **Informe** ``reports/validacion_<fecha>.md`` (con la hora si ya hay otro de ese día): una línea por estrategia
   (pasa / no pasa y por qué).

Las estrategias no tienen nada que entrenar (reglas con parámetros fijos), así que cada ventana de prueba del
walk-forward es un backtest nuevo que empieza en ``test_start`` (con las velas anteriores solo como calentamiento).
Todos los filtros (CPCV, PBO, meseta) usan los retornos de la unión fuera de muestra de esas ventanas, igual que el
Sharpe y el drawdown que juzga el informe.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import math
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Instrument
from core.files import utf8_output
from core.interfaces import BarReader, CostEstimator
from core.paths import project_root
from data.config import DataConfig, load_data_config
from data.corporate_actions import AdjustedReader, MemoryCorporateActions, load_actions_csv
from data.exchanges import canonical_exchange
from data.ingest import build_source, ingest
from data.models import DataSourceUnavailableError
from data.store import BarStore, ParquetBackend, PointInTimeReader, StorageBackend
from engine.backtest import PreloadedReader, run_backtest, suspicious_jumps
from engine.runner import EngineConfig
from risk.costs import CostModel
from risk.limits import RiskLimits, load_risk_limits
from strategies.base_strategy import BaseStrategy
from strategies.breakout import BreakoutStrategy
from strategies.context import SectorStrengthStrategy
from strategies.gap_drift import GapDriftStrategy
from strategies.key_levels import KeyLevelsStrategy
from strategies.low_volatility import LowVolatilityStrategy
from strategies.mean_reversion import MeanReversionStrategy
from strategies.mean_reversion_v2 import MeanReversionV2Strategy
from strategies.momentum import MomentumStrategy
from strategies.momentum_v2 import MomentumV2Strategy
from strategies.opening_range import OpeningRangeStrategy
from strategies.pairs import PairsStrategy
from strategies.panic_rebound import PanicReboundStrategy
from strategies.params import resolve_params_by_class
from strategies.pullback_trend import PullbackTrendStrategy
from strategies.seasonality import SeasonalityStrategy
from strategies.timeframes import MultiTimeframeStrategy
from strategies.trend import TrendStrategy
from strategies.trend_v2 import TrendV2Strategy
from strategies.tsmom import TimeSeriesMomentumStrategy
from validation.advanced import (
    AdvancedSettings,
    build_advanced_report,
    equity_return_spans,
    load_advanced_settings,
    plateau_with_settings,
    run_cpcv_with_settings,
)
from validation.config import ValidationSettings, load_validation_settings
from validation.cpcv import CpcvResult, PboResult, probability_of_backtest_overfitting
from validation.metrics import sharpe_ratio
from validation.report import ValidationReport
from validation.robustness import MirrorGrid, PlateauResult
from validation.trial_registry import TrialRegistry
from validation.walk_forward import (
    FoldResult,
    WalkForwardConfig,
    WalkForwardResult,
    WalkForwardWindow,
    run_walk_forward,
    walk_forward_windows,
)

REPO_ROOT = project_root()  # S22: la carpeta del repo, o AI_TRADER_HOME si está definida
ENGINE_LOOKBACK_BARS = 400  # velas que ve cada estrategia (cubre momentum con lookback 252 + 20 % + skip)
STOP_FIXED = "fijo"
STOP_TRAILING = "trailing"
_UNIVERSE_KEYS = {"symbol", "asset", "exchange", "currency", "source", "start"}
HOURLY = "1h"
HOURLY_DOWNLOAD_START = date(2016, 1, 1)  # 1 h desde aquí: ~7 años de desarrollo y pocas horas de descarga en IBKR
HOURLY_STORE_NAME = "bars_1h"  # junto al almacén diario de config/data


# ------------------------------------------------------------------------------------------------ universo


@dataclass(frozen=True, slots=True)
class UniverseItem:
    """Un activo del universo: qué es, de dónde se descarga y desde cuándo."""

    instrument: Instrument
    source: str
    start: date | None = None


@dataclass(frozen=True, slots=True)
class UniverseSpec:
    """``tradable`` se descarga y se opera; ``reference`` (p. ej. el VIX) solo se descarga y se lee."""

    download_start: date
    tradable: tuple[UniverseItem, ...]
    reference: tuple[UniverseItem, ...]

    @property
    def all_items(self) -> tuple[UniverseItem, ...]:
        return self.tradable + self.reference


def _as_date(value: object, where: str) -> date:
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{where}: usa una fecha AAAA-MM-DD")
    return value


def _parse_items(raw: object, where: str) -> tuple[UniverseItem, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"universo: '{where}' debe ser una lista")
    items: list[UniverseItem] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            raise ValueError(f"universo.{where}: cada activo es un diccionario (symbol, asset, source...)")
        unknown = set(entry) - _UNIVERSE_KEYS
        missing = {"symbol", "asset", "source"} - set(entry)
        if unknown or missing:
            raise ValueError(f"universo.{where}: faltan {sorted(missing)} / sobran {sorted(map(str, unknown))}")
        start = entry.get("start")
        instrument = Instrument(
            str(entry["symbol"]),
            AssetClass(str(entry["asset"])),
            str(entry.get("currency", "USD")),
            canonical_exchange(None if entry.get("exchange") is None else str(entry["exchange"])),
        )
        items.append(UniverseItem(instrument, str(entry["source"]), None if start is None else _as_date(start, where)))
    return tuple(items)


def parse_universe(raw: Mapping[str, Any]) -> UniverseSpec:
    """Convierte el YAML del universo. Exige ``download_start`` e ``instruments``; ``reference`` es opcional."""
    unknown = set(raw) - {"download_start", "instruments", "reference"}
    if unknown:
        raise ValueError(f"universo: claves desconocidas {sorted(map(str, unknown))}")
    if "download_start" not in raw or "instruments" not in raw:
        raise ValueError("universo: faltan 'download_start' e 'instruments'")
    tradable = _parse_items(raw["instruments"], "instruments")
    reference = _parse_items(raw.get("reference", []), "reference")
    if not tradable:
        raise ValueError("universo: 'instruments' no puede estar vacío")
    symbols = [i.instrument for i in tradable + reference]
    if len(set(symbols)) != len(symbols):
        raise ValueError("universo: hay activos repetidos")
    return UniverseSpec(_as_date(raw["download_start"], "download_start"), tradable, reference)


def load_universe(path: Path | None = None) -> UniverseSpec:
    """Lee ``config/validation_universe.yaml`` (o el ejemplo), o el archivo ``path``."""
    if path is None:
        return parse_universe(load_config("validation_universe"))
    import yaml

    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path}: debe ser un diccionario YAML")
    return parse_universe(raw)


def download_universe(
    spec: UniverseSpec,
    store: BarStore,
    config: DataConfig,
    *,
    end: datetime,
    log: Callable[[str], None] = print,
) -> list[str]:
    """Descarga y guarda cada activo con ``data.ingest``. Devuelve los que fallaron (con el motivo); nunca para."""
    failures: list[str] = []
    for item in spec.all_items:
        first = item.start or spec.download_start
        start = datetime.combine(max(first, spec.download_start), dt_time(0), tzinfo=UTC)
        label = item.instrument.symbol
        try:
            report = ingest(build_source(item.source, config), item.instrument, start, end, store, config)
        except (DataSourceUnavailableError, ValueError, OSError) as exc:
            failures.append(f"{label}: {exc}")
            log(f"  {label}: FALLÓ ({exc})")
            continue
        except Exception as exc:  # fallos de red o del proveedor (yfinance/ccxt): seguimos con el resto
            failures.append(f"{label}: {type(exc).__name__}: {exc}")
            log(f"  {label}: FALLÓ ({type(exc).__name__}: {exc})")
            continue
        log(report.summary())
    return failures


def hourly_source(source: str, stock_source: str) -> str | None:
    """Fuente de 1 h equivalente a una diaria del universo, o ``None`` si no la hay.

    ``yahoo`` → ``<stock_source>:1h`` (``ibkr`` o ``yahoo``); ``ccxt:<exchange>[:<tf>]`` → ``ccxt:<exchange>:1h``;
    una fuente que ya es de 1 h se deja igual. CSV y demás: ``None`` (no se sabe qué marco traen).
    """
    kind, _, rest = source.partition(":")
    if kind in {"yahoo", "ibkr"}:
        return f"{stock_source}:{HOURLY}"
    if kind == "ccxt" and rest:
        return f"ccxt:{rest.partition(':')[0]}:{HOURLY}"
    return None


def hourly_universe(spec: UniverseSpec, stock_source: str = "ibkr") -> tuple[UniverseSpec, list[str]]:
    """El universo pasado a velas de 1 h (S24). Devuelve ``(universo, avisos)``.

    Se opera en 1 h solo lo que tiene fuente de 1 h: los índices (``^GSPC``...) y las fuentes CSV se quitan de lo
    operado y se avisa. La referencia (VIX) se queda en diario: solo se lee. La descarga empieza como pronto en
    ``HOURLY_DOWNLOAD_START``.
    """
    if stock_source not in {"ibkr", "yahoo"}:
        raise ValueError(f"fuente de 1 h de bolsa no válida: {stock_source!r} (ibkr o yahoo)")
    tradable: list[UniverseItem] = []
    dropped: list[str] = []
    for item in spec.tradable:
        source = hourly_source(item.source, stock_source)
        if source is None or item.instrument.asset_class is AssetClass.INDEX:
            dropped.append(item.instrument.symbol)
            continue
        tradable.append(dataclasses.replace(item, source=source))
    if not tradable:
        raise ValueError("ningún activo del universo tiene fuente de 1 h")
    notes = [f"marco 1 h: sin velas de 1 h, no se operan: {', '.join(dropped)}"] if dropped else []
    start = max(spec.download_start, HOURLY_DOWNLOAD_START)
    return UniverseSpec(start, tuple(tradable), spec.reference), notes


# ------------------------------------------------------------------------------------- catálogo de estrategias


@dataclass(frozen=True, slots=True)
class Context:
    """Lo que algunas estrategias necesitan para construirse (lector point-in-time, universo operado y VIX)."""

    reader: BarReader
    universe: tuple[Instrument, ...]
    vix: Instrument


Factory = Callable[[Context, Mapping[str, float]], BaseStrategy]


@dataclass(frozen=True, slots=True)
class GridSpec:
    """Rejilla de robustez de una estrategia (``docs/investigacion/I3_parametros_estrategias.md``).

    ``i3_base`` = valores "por defecto a validar" de I3 (sustituyen a los de la config solo con ``--parametros i3``);
    ``vary`` = parámetros con pasos relativos (``None`` = todos menos ``exclude``); ``absolute`` y ``mirror`` = rejilla
    de C7; ``wide`` = "meseta amplia" de I3 (solo con ``--meseta-amplia``: es información extra, no del filtro).
    """

    i3_base: Mapping[str, float] = field(default_factory=dict)
    vary: tuple[str, ...] | None = None
    absolute: Mapping[str, tuple[float, ...]] = field(default_factory=dict)
    wide: Mapping[str, tuple[float, ...]] = field(default_factory=dict)
    mirror: tuple[MirrorGrid, ...] = ()
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StrategySpec:
    """Una estrategia del catálogo. ``skip_reason`` no vacío = no se puede validar todavía (y por qué)."""

    strategy_id: str
    factory: Factory | None
    grid: GridSpec = field(default_factory=GridSpec)
    skip_reason: str = ""


# Parámetros que no son de ventaja (fiabilidad o interruptores): nunca se mueven en la rejilla (I3).
ALWAYS_EXCLUDED = ("min_universe", "full_universe", "squeeze_mode", "max_staleness_days")
_INT_SUFFIXES = {
    "window",
    "period",
    "ma",
    "bars",
    "lookback",
    "skip",
    "days",
    "memory",
    "short",
    "mid",
    "long",
    "width",
    "touches",
}
_RSI_MIRROR = MirrorGrid("rsi_oversold", "rsi_overbought", ((25.0, 75.0), (35.0, 65.0)))
_TREND_GRID = GridSpec(
    i3_base={"slow_ma": 100.0, "donchian_window": 50.0},
    vary=("fast_ma", "slow_ma", "donchian_window", "full_gap"),
    absolute={"min_gap": (0.0, 0.005, 0.01)},
    wide={"fast_ma": (10.0, 50.0), "slow_ma": (50.0, 150.0, 200.0), "donchian_window": (20.0, 100.0)},
)
_REVERSION_GRID = GridSpec(
    i3_base={"max_efficiency": 0.30},
    vary=("rsi_period", "bb_window", "bb_std", "trend_window", "max_efficiency"),
    mirror=(_RSI_MIRROR,),
    wide={"rsi_period": (10.0, 20.0), "max_efficiency": (0.5,)},
)
_MOMENTUM_GRID = GridSpec(
    i3_base={"lookback": 252.0},
    vary=("lookback", "skip", "top_fraction", "bottom_fraction"),
    exclude=("min_universe", "full_universe"),
    wide={"lookback": (63.0, 126.0), "skip": (5.0,)},
)


def is_integer_param(name: str) -> bool:
    """Ventanas, periodos y recuentos se redondean a enteros en la rejilla (``bb_std`` o ``spike_ratio``, no)."""
    tokens = name.split("_")
    return tokens[-1] in _INT_SUFFIXES or tokens[0] == "lookback"


def catalog() -> list[StrategySpec]:
    """Todas las estrategias de ``strategies/``. Un test comprueba que no falta ninguna."""
    return [
        StrategySpec("trend_v1", lambda c, p: TrendStrategy(p), _TREND_GRID),
        StrategySpec(
            "trend_v2",
            lambda c, p: TrendV2Strategy(p),
            GridSpec(
                i3_base={"slow_ma": 100.0, "donchian_window": 50.0},
                vary=("fast_ma", "slow_ma", "donchian_window", "vol_window", "min_z", "full_z"),
            ),
        ),
        StrategySpec("mean_reversion_v1", lambda c, p: MeanReversionStrategy(p), _REVERSION_GRID),
        StrategySpec("mean_reversion_v2", lambda c, p: MeanReversionV2Strategy(p), _REVERSION_GRID),
        StrategySpec("momentum_v1", lambda c, p: MomentumStrategy(c.reader, c.universe, p), _MOMENTUM_GRID),
        StrategySpec(
            "momentum_v2",
            lambda c, p: MomentumV2Strategy(c.reader, c.universe, p),
            dataclasses.replace(_MOMENTUM_GRID, vary=(*(_MOMENTUM_GRID.vary or ()), "hold_fraction")),
        ),
        StrategySpec("tsmom_v1", lambda c, p: TimeSeriesMomentumStrategy(p)),
        StrategySpec("seasonality_v1", lambda c, p: SeasonalityStrategy(p)),
        StrategySpec("pairs_v1", lambda c, p: PairsStrategy(c.reader, params=p)),  # apagada sin cortos
        StrategySpec("breakout_v1", lambda c, p: BreakoutStrategy(p)),
        StrategySpec(
            "panic_rebound_v1",
            lambda c, p: PanicReboundStrategy(c.reader, c.universe, c.vix, p),
            GridSpec(
                exclude=("enter_pct", "full_pct", "exit_pct")
            ),  # percentiles ligados entre sí (full > enter > exit)
        ),
        # C30 (análisis profesional): registradas para validar; APAGADAS (no están en default_strategies) hasta aprobar.
        StrategySpec(
            "multi_timeframe_v1",
            lambda c, p: MultiTimeframeStrategy(p),
            GridSpec(vary=("fast_ma", "slow_ma", "full_gap"), exclude=("min_frames",)),
        ),
        StrategySpec(
            "key_levels_v1",
            lambda c, p: KeyLevelsStrategy(p),
            GridSpec(
                vary=("lookback", "pivot_width", "cluster_atr", "min_touches", "entry_atr", "stop_atr"),
                exclude=("full_touches", "volume_bins", "hvn_mult", "confirm_bounce", "atr_period"),
            ),
        ),
        StrategySpec(
            "sector_strength_v1",
            lambda c, p: SectorStrengthStrategy(c.reader, c.universe, p, vix=c.vix),
            GridSpec(vary=("rs_window", "top_fraction", "bottom_fraction", "rs_span")),
        ),
        # 21-12: estrategias que diversifican la votación (reversión en tendencia, apertura y saltos).
        StrategySpec(
            "pullback_trend_v1",
            lambda c, p: PullbackTrendStrategy(p),
            GridSpec(vary=("trend_window", "entry_rsi", "exit_ma", "hold_bars"), exclude=("allow_short",)),
        ),
        StrategySpec(
            "opening_range_v1",
            lambda c, p: OpeningRangeStrategy(p),
            GridSpec(
                vary=("range_minutes", "min_rel_volume", "max_range_pct"),
                exclude=("flat_after_minutes", "min_range_pct", "volume_days"),
            ),
        ),
        StrategySpec(
            "gap_drift_v1",
            lambda c, p: GapDriftStrategy(p),
            GridSpec(vary=("min_gap", "min_rel_volume", "hold_days"), exclude=("allow_short", "gap_span")),
        ),
        StrategySpec(
            "low_volatility_v1",
            lambda c, p: LowVolatilityStrategy(c.reader, c.universe, p),
            GridSpec(vary=("vol_window", "top_fraction")),
        ),
        StrategySpec(
            "earnings_v1",
            None,
            skip_reason="necesita el calendario de resultados (Finnhub, FINNHUB_API_KEY) guardado; aún no hay "
            "histórico gratis y point-in-time de fechas de resultados en el universo (ETF/índices/cripto no tienen)",
        ),
    ]


def base_params(spec: StrategySpec, mode: str) -> dict[str, float]:
    """Parámetros base: los de la config (``actuales``) o, además, los de I3 "a validar" (``i3``)."""
    params, _ = resolve_params_by_class(spec.strategy_id)
    if mode == "i3":
        unknown = set(spec.grid.i3_base) - set(params)
        if unknown:
            raise ValueError(
                f"{spec.strategy_id}: la rejilla de I3 nombra parámetros que no existen: {sorted(unknown)}"
            )
        params.update(spec.grid.i3_base)
    return params


# ------------------------------------------------------------------------------------------- motor de pruebas


def trailing_stop_field() -> str | None:
    """Nombre del campo de ``EngineConfig`` que activaría el stop trailing, o ``None`` si el motor aún no lo tiene.

    Hoy ``EngineConfig`` solo tiene ``enforce_stops`` (stop fijo al cierre) y ``run_backtest`` reconstruye la
    configuración sin campos nuevos, así que devuelve ``None`` y la comparación queda como "no disponible".
    """
    names = {f.name for f in dataclasses.fields(EngineConfig)}
    for candidate in ("trailing_stop", "stop_type", "trailing"):
        if candidate in names:
            return candidate
    return None


@dataclass(slots=True)
class WalkForwardRunner:
    """Ejecuta el walk-forward de UNA estrategia con unos parámetros (con caché por parámetros y tipo de stop)."""

    reader: BarReader
    tradable: tuple[Instrument, ...]
    vix: Instrument
    windows: Sequence[WalkForwardWindow]
    periods_per_year: float
    costs: CostEstimator
    limits: RiskLimits
    capital: float
    actions: MemoryCorporateActions
    engine_config: EngineConfig
    dataset: str = ""  # qué activos y qué velas (``dataset_id``): dos universos distintos son dos pruebas distintas
    cache: dict[tuple[str, str, tuple[tuple[str, float], ...]], WalkForwardResult] = field(default_factory=dict)

    def run(self, spec: StrategySpec, params: Mapping[str, float], *, stop: str = STOP_FIXED) -> WalkForwardResult:
        if spec.factory is None:
            raise ValueError(f"{spec.strategy_id}: {spec.skip_reason}")
        key = (spec.strategy_id, stop, tuple(sorted(params.items())))
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        factory = spec.factory
        context_universe = self.tradable
        vix = self.vix
        config = self._config_for(stop)

        def build(reader: BarReader, universe: Sequence[Instrument]) -> BaseStrategy:
            strategy = factory(Context(reader, tuple(universe), vix), params)
            if strategy.metadata.min_history > config.lookback_bars:
                raise ValueError(
                    f"{spec.strategy_id}: necesita {strategy.metadata.min_history} velas y el motor da "
                    f"{config.lookback_bars}"
                )
            return strategy

        def evaluate(window: WalkForwardWindow) -> FoldResult:
            # Fin = un segundo antes de test_end: la ventana de prueba es [test_start, test_end) y la siguiente
            # empieza en test_end; así ningún punto de equity se repite.
            result = run_backtest(
                base_reader=self.reader,
                universe=context_universe,
                start=window.test_start,
                end=window.test_end - timedelta(seconds=1),
                capital=self.capital,
                limits=self.limits,
                costs=self.costs,
                config=config,
                actions=self.actions,
                strategies=lambda reader, universe: [build(reader, universe)],
            )
            curve = tuple((at, eq) for at, eq in result.daily_equity if window.test_start <= at <= window.test_end)
            return FoldResult(window, curve, tuple(result.fills))

        outcome = run_walk_forward(self.windows, evaluate, self.periods_per_year)
        self.cache[key] = outcome
        return outcome

    def _config_for(self, stop: str) -> EngineConfig:
        if stop == STOP_FIXED:
            return self.engine_config
        field_name = trailing_stop_field()
        if field_name is None:
            raise ValueError("el motor aún no admite stop trailing")
        value: Any = True if field_name == "trailing_stop" else STOP_TRAILING
        return dataclasses.replace(self.engine_config, **{field_name: value})


# ------------------------------------------------------------------------------------------ una estrategia


@dataclass(frozen=True, slots=True)
class Options:
    """Opciones de una ejecución (las de la línea de comandos que cambian el cálculo)."""

    params_mode: str = "i3"  # i3 | actuales
    wide: bool = False  # añadir la "meseta amplia" de I3 a la rejilla
    quick: bool = False  # menos variantes y simulaciones: NO es una validación oficial
    stops: tuple[str, ...] = (STOP_FIXED,)


@dataclass(frozen=True, slots=True)
class StrategyOutcome:
    """Resultado de una estrategia. ``status``: ``ok`` (hay informe), ``omitida`` o ``error``."""

    strategy_id: str
    status: str
    note: str = ""
    report: ValidationReport | None = None
    plateau: PlateauResult | None = None
    stop_sharpes: Mapping[str, float] = field(default_factory=dict)
    stop_notes: tuple[str, ...] = ()
    params_mode: str = ""
    seconds: float = 0.0


def plateau_settings(adv: AdvancedSettings, quick: bool) -> AdvancedSettings:
    """En modo rápido: menos combinaciones conjuntas y menos órdenes de Monte Carlo (el resto, igual)."""
    if not quick:
        return adv
    return dataclasses.replace(
        adv,
        robustness=dataclasses.replace(adv.robustness, n_joint=min(adv.robustness.n_joint, 4)),
        monte_carlo=dataclasses.replace(adv.monte_carlo, n_sims=min(adv.monte_carlo.n_sims, 300)),
    )


def validate_strategy(
    spec: StrategySpec,
    runner: WalkForwardRunner,
    vsettings: ValidationSettings,
    adv: AdvancedSettings,
    registry: TrialRegistry,
    options: Options,
    *,
    log: Callable[[str], None] = print,
) -> StrategyOutcome:
    """Pipeline completo de ``validation/`` para una estrategia. Cualquier fallo queda en el informe, no se pierde."""
    started = time.monotonic()
    if spec.factory is None:
        return StrategyOutcome(spec.strategy_id, "omitida", spec.skip_reason)
    try:
        return _validate(spec, runner, vsettings, plateau_settings(adv, options.quick), registry, options, log, started)
    except Exception as exc:  # una estrategia rota no debe tirar la ejecución de horas de las demás
        return StrategyOutcome(
            spec.strategy_id, "error", f"{type(exc).__name__}: {exc}", seconds=time.monotonic() - started
        )


def _validate(
    spec: StrategySpec,
    runner: WalkForwardRunner,
    vsettings: ValidationSettings,
    adv: AdvancedSettings,
    registry: TrialRegistry,
    options: Options,
    log: Callable[[str], None],
    started: float,
) -> StrategyOutcome:
    ppy = runner.periods_per_year
    base = base_params(spec, options.params_mode)
    log(f"  [{spec.strategy_id}] walk-forward con {len(runner.windows)} ventanas...")
    walk = runner.run(spec, base)
    if walk.n_folds == 0 or len(walk.stitched_curve) < 3:
        raise ValueError("el walk-forward no produjo curva fuera de muestra (¿faltan datos?)")
    data_start, data_end = walk.stitched_curve[0][0], walk.stitched_curve[-1][0]
    recorded: set[tuple[tuple[str, float], ...]] = set()
    variants_returns: dict[tuple[tuple[str, float], ...], tuple[float, ...]] = {}

    def run_variant(params: Mapping[str, float]) -> WalkForwardResult:
        outcome = runner.run(spec, params)
        key = tuple(sorted(params.items()))
        if key not in recorded:  # cada variante probada cuenta para el Sharpe deflactado (también las malas)
            recorded.add(key)
            registry.record(
                spec.strategy_id,
                params,
                outcome.stitched_returns,
                periods_per_year=ppy,
                data_start=data_start,
                data_end=data_end,
                notes=f"V1 {options.params_mode}",
                store_returns=False,
                dataset=runner.dataset,
            )
            variants_returns[key] = outcome.stitched_returns
        return outcome

    def score(params: Mapping[str, float]) -> float:
        value = sharpe_ratio(run_variant(params).stitched_returns, ppy)
        return value if math.isfinite(value) else math.nan

    run_variant(base)
    grid = spec.grid
    exclude = tuple(dict.fromkeys((*ALWAYS_EXCLUDED, *grid.exclude)))
    exclude = tuple(k for k in exclude if k in base)
    vary = [k for k in (grid.vary if grid.vary is not None else tuple(base)) if k in base and k not in exclude]
    absolute: dict[str, Sequence[float]] = {k: v for k, v in grid.absolute.items() if k in base and k not in exclude}
    if options.wide:
        for key, values in grid.wide.items():
            absolute[key] = tuple(dict.fromkeys((*absolute.get(key, ()), *values)))
    log(f"  [{spec.strategy_id}] robustez de parámetros (cada variante es otro walk-forward)...")
    plateau = plateau_with_settings(
        base,
        score,
        adv.robustness,
        vary=vary,
        integer_params=[k for k in base if is_integer_param(k) and k not in exclude],
        absolute_values=absolute,
        mirror_grids=grid.mirror,
        exclude=exclude,
        count_trades=lambda p: len(run_variant(p).trades),
    )

    spans = equity_return_spans(walk.stitched_curve)
    returns = walk.stitched_returns
    cpcv: CpcvResult | None = run_cpcv_with_settings(
        len(returns),
        lambda split: [returns[i] for i in split.test_indices],
        adv.cpcv,
        spans=spans,
        periods_per_year=ppy,
    )
    pbo = _pbo(list(variants_returns.values()), adv, spans)
    report = build_advanced_report(
        walk,
        strategy_id=spec.strategy_id,
        registry=registry,
        periods_per_year=ppy,
        thresholds=vsettings.thresholds,
        settings=adv,
        cpcv=cpcv,
        pbo=pbo,
        plateau=plateau,
    )
    stop_sharpes, stop_notes = compare_stops(spec, runner, base, options.stops, ppy)
    return StrategyOutcome(
        spec.strategy_id,
        "ok",
        report=report,
        plateau=plateau,
        stop_sharpes=stop_sharpes,
        stop_notes=stop_notes,
        params_mode=options.params_mode,
        seconds=time.monotonic() - started,
    )


def _pbo(matrix: Sequence[tuple[float, ...]], adv: AdvancedSettings, spans: Sequence[Any]) -> PboResult | None:
    """PBO entre las variantes probadas en ESTA ejecución (todas comparten fechas); ``None`` si no se puede."""
    usable = [row for row in matrix if len(row) == len(spans)]
    if len(usable) < 2 or len(spans) < adv.pbo.n_groups:
        return None
    return probability_of_backtest_overfitting(usable, adv.pbo.n_groups, spans=spans, embargo=adv.cpcv.embargo)


def compare_stops(
    spec: StrategySpec,
    runner: WalkForwardRunner,
    base: Mapping[str, float],
    stops: Sequence[str],
    periods_per_year: float,
) -> tuple[dict[str, float], tuple[str, ...]]:
    """Sharpe neto fuera de muestra con cada tipo de stop pedido. El trailing solo si el motor lo admite."""
    sharpes: dict[str, float] = {}
    notes: list[str] = []
    if len(stops) < 2 and STOP_FIXED in stops:
        return sharpes, tuple(notes)
    for stop in stops:
        if stop == STOP_TRAILING and trailing_stop_field() is None:
            notes.append("trailing: no disponible (EngineConfig solo tiene stop fijo al cierre); queda preparado")
            continue
        sharpes[stop] = runner.run(spec, base, stop=stop).metrics(periods_per_year).sharpe
    return sharpes, tuple(notes)


# ------------------------------------------------------------------------------------------------- informe


def _num(value: float, digits: int = 2) -> str:
    return "n/d" if not math.isfinite(value) else f"{value:.{digits}f}"


def _pct(value: float) -> str:
    return "n/d" if not math.isfinite(value) else f"{value:.1%}"


def outcome_line(outcome: StrategyOutcome) -> str:
    """Una línea de tabla por estrategia: veredicto, Sharpe neto, nº de operaciones, drawdown y motivo."""
    sid = outcome.strategy_id
    if outcome.report is None:
        verdict = "OMITIDA" if outcome.status == "omitida" else "ERROR"
        return f"| {sid} | {verdict} | - | - | - | {outcome.note} |"
    report = outcome.report
    m = report.metrics
    if report.passed:
        why = f"supera los {len(report.checks)} filtros"
    else:
        why = "falla: " + ", ".join(
            f"{c.name} ({_num(c.value, 3)} frente a {_num(c.threshold, 3)})" for c in report.checks if not c.passed
        )
    return (
        f"| {sid} | {'PASA' if report.passed else 'NO PASA'} | {_num(m.sharpe)} | {m.n_trades} | "
        f"{_pct(m.max_drawdown)} | {why} |"
    )


def render_report(
    outcomes: Sequence[StrategyOutcome],
    *,
    today: date,
    universe: Sequence[Instrument],
    start: datetime,
    end: datetime,
    n_windows: int,
    options: Options,
    warnings: Sequence[str] = (),
) -> str:
    """Informe en Markdown: cabecera, tabla de una línea por estrategia, comparación de stops y avisos."""
    lines = [
        f"# Validación con datos reales — {today.isoformat()}",
        "",
        f"- Universo operado ({len(universe)}): {', '.join(i.symbol for i in universe)}",
        f"- Tramo de desarrollo usado: {start.date()} → {end.date()} (el tramo OOS de config/data NO se lee)",
        f"- Walk-forward: {n_windows} ventanas con purga y embargo. Costes reales de `risk/costs.py`. Cifras NETAS y "
        "fuera de muestra.",
        f"- Parámetros base: {'los de I3 «a validar»' if options.params_mode == 'i3' else 'los actuales'}"
        f"{' · meseta amplia incluida' if options.wide else ''}",
    ]
    if options.quick:
        lines.append(
            "- **MODO RÁPIDO: menos variantes y simulaciones. Sirve para probar el comando, NO como validación.**"
        )
    lines += [
        "",
        "| Estrategia | Veredicto | Sharpe neto | Operaciones | Drawdown máx. | Motivo |",
        "| --- | --- | --- | --- | --- | --- |",
        *(outcome_line(o) for o in outcomes),
    ]
    stop_rows = [o for o in outcomes if o.stop_sharpes or o.stop_notes]
    if stop_rows:
        lines += ["", "## Stop fijo frente a trailing (Sharpe neto fuera de muestra)", ""]
        for o in stop_rows:
            parts = [f"{k}: {_num(v)}" for k, v in o.stop_sharpes.items()] + list(o.stop_notes)
            lines.append(f"- {o.strategy_id}: {' · '.join(parts)}")
    if warnings:
        lines += ["", "## Avisos", "", *(f"- {w}" for w in warnings)]
    lines += [
        "",
        "Los umbrales son PROVISIONALES (`config/validation.example.yaml`). Un «PASA» no promete rentabilidad futura: "
        "solo dice que no se ha encontrado sobreajuste con estos datos gratuitos (sin dividendos ajustados ni "
        "supervivencia corregida salvo que lo indiques).",
        "",
    ]
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------- orquestación


def dataset_id(universe: Sequence[Instrument], timeframe: str) -> str:
    """Nombre corto y estable de los datos de una validación: marco, nº de activos y huella de la lista."""
    names = ",".join(sorted(f"{i.symbol}/{i.asset_class.value}/{i.exchange}/{i.currency}" for i in universe))
    return f"{timeframe}:{len(universe)}:{hashlib.sha256(names.encode()).hexdigest()[:12]}"


def development_range(
    first_bar: datetime, config: DataConfig, requested_start: datetime | None, requested_end: datetime | None
) -> tuple[datetime, datetime]:
    """Tramo del walk-forward: desde el primer dato hasta como mucho ``validation_end`` (el OOS sigue cerrado)."""
    start = max(first_bar, config.split.train_start)
    if requested_start is not None:
        start = max(start, requested_start)
    end = config.split.validation_end
    if requested_end is not None:
        end = min(end, requested_end)
    if start >= end:
        raise ValueError(f"el tramo de desarrollo está vacío ({start.date()} → {end.date()}): descarga más datos")
    return start, end


def run_validation(
    *,
    store: BarStore,
    spec: UniverseSpec,
    data_config: DataConfig,
    vsettings: ValidationSettings,
    adv: AdvancedSettings,
    registry: TrialRegistry,
    options: Options,
    strategy_ids: Sequence[str] | None = None,
    walk_config: WalkForwardConfig | None = None,
    requested_start: datetime | None = None,
    requested_end: datetime | None = None,
    capital: float | None = None,
    actions: MemoryCorporateActions | None = None,
    timeframe: str = "1d",
    log: Callable[[str], None] = print,
) -> tuple[str, list[StrategyOutcome]]:
    """Valida las estrategias pedidas con lo que hay en ``store`` y devuelve ``(informe en Markdown, resultados)``."""
    present = set(store.instruments())
    tradable = tuple(i.instrument for i in spec.tradable if i.instrument in present)
    missing = [i.instrument.symbol for i in spec.all_items if i.instrument not in present]
    if len(tradable) < 3:
        raise ValueError(f"hay {len(tradable)} activos del universo en el almacén (mínimo 3): usa --descargar")
    vix = next(
        (i.instrument for i in spec.reference if i.instrument.symbol == "^VIX"), Instrument("^VIX", AssetClass.INDEX)
    )
    reference = tuple(i.instrument for i in spec.reference if i.instrument in present)
    warnings = [f"sin datos en el almacén (no se usan): {', '.join(missing)}"] if missing else []

    wanted = list(strategy_ids) if strategy_ids else None
    specs = catalog()
    if wanted is not None:
        unknown = set(wanted) - {s.strategy_id for s in specs}
        if unknown:
            raise ValueError(f"estrategias desconocidas: {sorted(unknown)}")
        specs = [s for s in specs if s.strategy_id in wanted]

    # Precarga UNA vez todo el universo hasta el fin del tramo de desarrollo: más allá no se lee nada.
    raw_reader = PointInTimeReader(store)
    horizon = requested_end or data_config.split.validation_end
    horizon = min(horizon, data_config.split.validation_end)
    firsts = [raw_reader.latest(i, as_of=horizon, count=10**9) for i in tradable]
    earliest = min((bars[0].timestamp for bars in firsts if bars), default=None)
    if earliest is None:
        raise ValueError("el almacén no tiene velas del universo en el tramo de desarrollo")
    dev_start, dev_end = development_range(earliest, data_config, requested_start, requested_end)
    walk_cfg = walk_config or vsettings.walk_forward
    windows = walk_forward_windows(dev_start, dev_end, walk_cfg)
    if not windows:
        raise ValueError(
            f"no cabe ninguna ventana de walk-forward en {dev_start.date()} → {dev_end.date()} "
            f"(entrenamiento {walk_cfg.train.days} d + prueba {walk_cfg.test.days} d): descarga más historia"
        )
    reader = PreloadedReader(raw_reader, (*tradable, *reference), dev_end)

    limits = load_risk_limits()
    engine_cfg = dataclasses.replace(EngineConfig.from_config(), lookback_bars=ENGINE_LOOKBACK_BARS)
    runner = WalkForwardRunner(
        reader=reader,
        tradable=tradable,
        vix=vix,
        windows=windows,
        periods_per_year=vsettings.periods_per_year_for(i.asset_class for i in tradable),
        costs=CostModel.from_config(),
        limits=limits,
        capital=capital or engine_cfg.allocated_capital or limits.allocated_capital,
        actions=actions or MemoryCorporateActions(),
        engine_config=engine_cfg,
        dataset=dataset_id(tradable, timeframe),
    )
    jumps = suspicious_jumps(AdjustedReader(raw_reader, runner.actions), tradable, dev_end, data_config.max_abs_return)
    if jumps:
        warnings.append(
            "saltos sospechosos sin acción corporativa que los explique (¿falta un split en el CSV?): "
            + ", ".join(jumps[:10])
            + (" ..." if len(jumps) > 10 else "")
        )
    if actions is None:
        warnings.append("sin acciones corporativas (splits/dividendos): precios sin ajustar; ver data/README.md")

    outcomes: list[StrategyOutcome] = []
    for strategy in specs:
        log(f"Validando {strategy.strategy_id}...")
        outcome = validate_strategy(strategy, runner, vsettings, adv, registry, options, log=log)
        log(outcome_line(outcome))
        outcomes.append(outcome)
    text = render_report(
        outcomes,
        today=datetime.now(UTC).date(),
        universe=tradable,
        start=dev_start,
        end=dev_end,
        n_windows=len(windows),
        options=options,
        warnings=warnings,
    )
    return text, outcomes


# --------------------------------------------------------------------------------------------------- CLI


def _day(value: str) -> datetime:
    return datetime.combine(date.fromisoformat(value), dt_time(0), tzinfo=UTC)


_SAFE_ID = re.compile(r"^[a-z0-9_]+$")


def main(argv: Sequence[str] | None = None, *, backend: StorageBackend | None = None) -> int:
    """Punto de entrada. ``backend`` permite a los tests usar un almacén en memoria (sin pyarrow)."""
    utf8_output()
    parser = argparse.ArgumentParser(
        prog="python -m tools.validar_todo", description="Descarga datos gratis y valida todas las estrategias"
    )
    parser.add_argument("--descargar", action="store_true", help="descarga el universo antes de validar")
    parser.add_argument("--solo-descargar", action="store_true", help="solo descarga el universo")
    parser.add_argument(
        "--universo", type=Path, default=None, help="YAML del universo (por defecto, config/validation_universe)"
    )
    parser.add_argument("--estrategias", nargs="*", default=None, help="ids a validar (por defecto, todas)")
    parser.add_argument("--desde", type=_day, default=None, help="primer día del tramo de desarrollo (AAAA-MM-DD)")
    parser.add_argument("--hasta", type=_day, default=None, help="último día (nunca pasa de validation_end)")
    parser.add_argument("--parametros", choices=("i3", "actuales"), default="i3", help="valores base (por defecto, I3)")
    parser.add_argument("--meseta-amplia", action="store_true", help="añade la «meseta amplia» de I3 a la rejilla")
    parser.add_argument("--rapido", action="store_true", help="menos variantes y simulaciones (solo para probar)")
    parser.add_argument("--stops", nargs="+", choices=(STOP_FIXED, STOP_TRAILING), default=[STOP_FIXED])
    parser.add_argument(
        "--marco",
        choices=("1d", HOURLY),
        default="1d",
        help="velas diarias (por defecto) o de 1 h de la sesión (S24: almacén propio data_store/bars_1h)",
    )
    parser.add_argument(
        "--fuente-1h",
        choices=("ibkr", "yahoo"),
        default="ibkr",
        help="con --marco 1h: de dónde salen las velas de 1 h de bolsa (ibkr = años de historia, TWS abierto; "
        "yahoo = solo ~730 días)",
    )
    parser.add_argument(
        "--store", type=Path, default=None, help="almacén Parquet (por defecto, config/data; con 1 h, bars_1h)"
    )
    parser.add_argument(
        "--registro", type=Path, default=None, help="registro de pruebas (por defecto, el de la config)"
    )
    parser.add_argument("--capital", type=float, default=None, help="capital asignado del backtest")
    parser.add_argument("--salida", type=Path, default=REPO_ROOT / "reports", help="carpeta del informe")
    args = parser.parse_args(argv)

    if args.capital is not None and not (math.isfinite(args.capital) and args.capital > 0):
        print("--capital debe ser un número positivo", file=sys.stderr)
        return 2
    for sid in args.estrategias or []:
        if not _SAFE_ID.match(sid):
            print(f"id de estrategia no válido: {sid!r}", file=sys.stderr)
            return 2

    try:
        spec = load_universe(args.universo)
        data_config = load_data_config()
        notes: list[str] = []
        store_path = args.store or data_config.store_path
        if args.marco == HOURLY:
            spec, notes = hourly_universe(spec, args.fuente_1h)
            store_path = args.store or data_config.store_path.parent / HOURLY_STORE_NAME
            for note in notes:
                print(f"AVISO: {note}", file=sys.stderr)
        store = BarStore(backend if backend is not None else ParquetBackend(store_path))
        if args.descargar or args.solo_descargar:
            print(f"Descargando {len(spec.all_items)} activos (fuentes gratis)...")
            failures = download_universe(spec, store, data_config, end=datetime.now(UTC))
            if failures:
                print(f"AVISO: {len(failures)} descarga(s) fallaron: " + "; ".join(failures), file=sys.stderr)
            if args.solo_descargar:
                return 0 if not failures else 1

        vsettings = load_validation_settings()
        adv = load_advanced_settings()
        registry = TrialRegistry(args.registro or adv.registry_path)
        actions: MemoryCorporateActions | None = None
        actions_path = data_config.corporate_actions_path
        if actions_path is not None and actions_path.exists():
            actions = load_actions_csv(actions_path, store.instruments(), sessions=data_config.sessions)
        options = Options(args.parametros, args.meseta_amplia, args.rapido, tuple(dict.fromkeys(args.stops)))
        text, outcomes = run_validation(
            store=store,
            spec=spec,
            data_config=data_config,
            vsettings=vsettings,
            adv=adv,
            registry=registry,
            options=options,
            strategy_ids=args.estrategias,
            requested_start=args.desde,
            requested_end=args.hasta,
            capital=args.capital,
            actions=actions,
            timeframe=args.marco,
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"No se pudo validar: {exc}", file=sys.stderr)
        return 2

    if not args.rapido:
        # Autonomía con aviso (14 dic): lo que pasa la validación vota solo tras 24 h de plazo de veto. Con velas de
        # 1 h solo cuentan las estrategias que no se pueden validar en diario (#52); las demás se aprueban en diario.
        from engine.narrator import append_notices
        from engine.strategy_roster import (
            INTRADAY_ONLY_IDS,
            record_validation,
            record_validation_results,
            roster_settings,
            validation_results_path,
        )

        results = {
            o.strategy_id: (o.report.passed, outcome_line(o))
            for o in outcomes
            if o.status == "ok" and o.report is not None
        }
        # Con qué parámetros se ha validado: la que pase votará con ESOS (los de I3 no son los de config/strategies).
        params = {s.strategy_id: base_params(s, args.parametros) for s in catalog() if s.strategy_id in results}
        approvals_path, _ = roster_settings()
        record_validation_results(
            validation_results_path(approvals_path), results, datetime.now(UTC), timeframe=args.marco, params=params
        )
        hourly = args.marco == HOURLY
        votable = {sid: r for sid, r in results.items() if (sid in INTRADAY_ONLY_IDS) == hourly}
        notices = record_validation(approvals_path, votable, datetime.now(UTC), params=params)
        append_notices(notices, datetime.now(UTC))
        for line in notices:
            print(line)
    if args.marco == HOURLY:
        header = f"> Marco temporal: velas de **1 h** de la sesión (`{store_path}`). " + " ".join(notes)
        text = header.rstrip() + "\n\n" + text
    args.salida.mkdir(parents=True, exist_ok=True)
    suffix = "_1h" if args.marco == HOURLY else ""
    now = datetime.now(UTC)
    path = args.salida / f"validacion{suffix}_{now.date().isoformat()}.md"
    if path.exists():  # p. ej. una estrategia por proceso, en cadena: el segundo informe del día no pisa el primero
        path = path.with_stem(f"{path.stem}_{now:%H%M%S}")
    path.write_text(text, encoding="utf-8")
    print(f"\nInforme: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
