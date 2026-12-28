"""Versiones del bot con dinero simulado y precios reales (bloque S32, «paper doble»).

Cada **perfil** de ``config/paper_twin.example.yaml`` es una versión del bot que opera con el ``SimBroker`` (mismos
costes, stops, estilo de órdenes de S31 y salidas parciales de S38). Aquí se define y se monta un perfil; quien los
hace competir cada noche con los mismos precios es ``engine.competition``.

- Cada perfil tiene su carpeta ``engine_state/paper/<nombre>/`` (diario, foto y punto de guardado).
- Un perfil nunca envía órdenes a IBKR: solo usa el simulador. No hay forma de pasarle un broker real.
- Cambia lo que diga su perfil (estrategias, velas, cortos, ML y, para imitar una cuenta pequeña, capital y tarifa); el
  riesgo, los costes y el resto salen de la config común, igual que en el paper de IBKR.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from backtest_and_sim.sim_broker import SimBroker
from core.config import load_config
from core.contracts import Instrument
from core.interfaces import BarReader, CostEstimator
from data.config import DataConfig
from data.corporate_actions import AdjustedReader, CorporateActionSource, MemoryCorporateActions
from data.store import BarStore, PointInTimeReader
from engine.backtest import default_strategies
from engine.clock import GuardedReader, require_utc
from engine.control import write_status
from engine.earnings_dates import EarningsDates
from engine.journal import EngineJournal, JsonlJournal
from engine.narrator import sync_notices
from engine.runner import Engine, EngineConfig, EntryCalendar, StepResult
from engine.strategy_roster import BUILDERS, CORE_IDS, build_strategy
from engine.timeframes import frame_for_symbol
from execution.order_style import OrderStyle
from portfolio.director import VotingDirector
from portfolio.ml_weights import apply_weights
from portfolio.params import load_params
from risk.costs import CostModel
from risk.entry_filters import EntryFilters
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits, load_risk_limits
from risk.risk_engine import RiskEngine
from risk.vol_target import PortfolioVolTarget
from strategies.base_strategy import BaseStrategy

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ROOT = Path("engine_state/paper")
FRAMES = ("15m", "30m", "1h", "1d")  # velas que puede usar un perfil


class PaperTwinError(ValueError):
    """Configuración de los perfiles inválida."""


@dataclass(frozen=True, slots=True)
class TwinProfile:
    """Una versión del bot en paper interno."""

    name: str
    enabled: bool = True
    capital: float | None = None  # None = el mismo para todos (el de la competición o el del paper de IBKR)
    use_ml: bool = True  # usar el modelo de ML aprobado (si hay)
    label: str = ""  # nombre para la app
    about: str = ""  # qué cambia frente al bot de hoy, en una frase
    strategies: tuple[str, ...] = ()  # vacío = las que votan en el paper de IBKR
    frames: tuple[str, ...] = ()  # vacío = las velas con las que opera cada valor en el paper de IBKR
    allow_short: bool = True  # False = solo compra (nunca abre cortos aunque ``risk_limits`` los permita)
    cash_account: bool = False  # True = como una cuenta pequeña de IBKR (menos de 2.000 $): ni cortos ni margen
    commission_per_share: float | None = None  # otra tarifa de IBKR para acciones y ETF; None = la de ``risk_limits``
    commission_min: float | None = None

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise PaperTwinError(f"perfil {self.name!r}: solo minúsculas, números, '-' y '_' (máx. 32)")
        if self.capital is not None and not self.capital > 0:
            raise PaperTwinError(f"perfil {self.name}: el capital debe ser positivo")
        if any(c is not None and not 0 <= c < math.inf for c in (self.commission_per_share, self.commission_min)):
            raise PaperTwinError(f"perfil {self.name}: las comisiones no pueden ser negativas")
        known = {*CORE_IDS, *BUILDERS}
        if unknown := [s for s in self.strategies if s not in known]:
            raise PaperTwinError(f"perfil {self.name}: estrategias desconocidas {unknown} (hay {sorted(known)})")
        if unknown := [f for f in self.frames if f not in FRAMES]:
            raise PaperTwinError(f"perfil {self.name}: velas no soportadas {unknown} (usa {list(FRAMES)})")
        for field_name, values in (("strategies", self.strategies), ("frames", self.frames)):
            if len(set(values)) != len(values):
                raise PaperTwinError(f"perfil {self.name}: {field_name} tiene repetidos")

    @property
    def like_paper(self) -> bool:
        """¿Son las mismas estrategias y velas que el paper de IBKR? (Entonces también comparte banquillo y pesos.)"""
        return not self.strategies and not self.frames

    def frame_for(self, symbol: str, paper_frame: str) -> str:
        """Velas de ``symbol`` en este perfil; ``paper_frame``, las que usa en el paper de IBKR."""
        return frame_for_symbol(symbol, self.frames) if self.frames else paper_frame

    def build_strategies(self, reader: BarReader, universe: Sequence[Instrument]) -> list[BaseStrategy]:
        """Las estrategias que votan en este perfil."""
        if not self.strategies:
            return default_strategies(reader, universe)
        built = (build_strategy(sid, reader, universe) for sid in self.strategies)
        return [s for s in built if s is not None]

    def limits(self, base: RiskLimits) -> RiskLimits:
        """Los límites comunes con lo que cambia este perfil."""
        if self.cash_account or not self.allow_short:
            base = replace(base, allow_short=False)
        if self.cash_account:
            base = replace(base, max_gross_exposure=min(1.0, base.max_gross_exposure))
        return base

    def costs(self) -> CostModel:
        """Los costes comunes, con la tarifa de este perfil si tiene otra."""
        table = dict(load_config("risk_limits")["costs"])
        changes = {"commission_per_unit": self.commission_per_share, "commission_min": self.commission_min}
        own = {k: v for k, v in changes.items() if v is not None}
        for kind in {"stock", "etf"} & table.keys():
            table[kind] = {**table[kind], **own}
        return CostModel.from_dict(table)

    def folder(self, root: Path = ROOT) -> Path:
        return root / self.name


def _names(item: Mapping[str, Any], key: str) -> tuple[str, ...]:
    raw = item.get(key) or []
    if not isinstance(raw, list):
        raise PaperTwinError(f"paper_twin: {key} debe ser una lista, recibido {raw!r}")
    return tuple(str(x) for x in raw)


def _number(item: Mapping[str, Any], key: str) -> float | None:
    value = item.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
        raise PaperTwinError(f"paper_twin: {key} debe ser un número, recibido {value!r}")
    return None if value is None else float(value)


def _flag(item: Mapping[str, Any], key: str, default: bool = True) -> bool:
    value = item.get(key, default)
    if not isinstance(value, bool):  # «no» entre comillas contaría como sí
        raise PaperTwinError(f"paper_twin: {key} debe ser true o false, recibido {value!r}")
    return value


def profiles_from_dict(raw: Mapping[str, Any]) -> list[TwinProfile]:
    """Perfiles de la config (nombres únicos)."""
    items = raw.get("profiles") or []
    if not isinstance(items, list):
        raise PaperTwinError("paper_twin.profiles debe ser una lista")
    out: list[TwinProfile] = []
    for i, item in enumerate(items):
        if not isinstance(item, Mapping) or "name" not in item:
            raise PaperTwinError(f"paper_twin.profiles[{i}]: falta name")
        cap = item.get("capital")
        out.append(
            TwinProfile(
                str(item["name"]),
                _flag(item, "enabled"),
                None if cap is None else float(cap),
                _flag(item, "use_ml"),
                str(item.get("label") or item["name"]),
                str(item.get("about") or ""),
                _names(item, "strategies"),
                _names(item, "frames"),
                _flag(item, "allow_short"),
                _flag(item, "cash_account", False),
                _number(item, "commission_per_share"),
                _number(item, "commission_min"),
            )
        )
    names = [p.name for p in out]
    if len(names) != len(set(names)):
        raise PaperTwinError("paper_twin.profiles: nombres repetidos (cada perfil necesita su carpeta)")
    return out


@dataclass
class TwinSession:
    """Un perfil montado: motor con ``SimBroker`` y su propia carpeta."""

    profile: TwinProfile
    engine: Engine
    broker: SimBroker
    journal: EngineJournal
    folder: Path

    def run_once(self, now: datetime) -> StepResult:
        """Un paso del perfil con las velas que haya en su almacén."""
        require_utc("now", now)
        from engine.live import process_lock  # import local: engine.live importa mucho (IBKR)

        with process_lock(self.folder / "twin.lock", now):
            result = self.engine.step(now)
            write_status(self.folder / "status.json", self.engine, result)
        try:  # avisos en lenguaje llano (engine.narrator); un fallo aquí nunca para la operativa
            sync_notices(self.folder / "journal.jsonl", self.folder)
        except (OSError, ValueError) as exc:
            print(f"perfil {self.profile.name}: avisos no actualizados ({type(exc).__name__}: {exc})")
        return result


def build_twin(
    profile: TwinProfile,
    *,
    store: BarStore | None = None,
    raw_reader: BarReader | None = None,
    universe: Sequence[Instrument],
    data_config: DataConfig,
    journal: EngineJournal | None = None,
    root: Path = ROOT,
    limits: RiskLimits | None = None,
    costs: CostEstimator | None = None,
    engine_config: EngineConfig | None = None,
    capital: float | None = None,
    ml_model: Any = None,
    actions: CorporateActionSource | None = None,
    calendar: EntryCalendar | None = None,
    earnings: EarningsDates | None = None,
    bench_path: Path | None = None,
    strategy_state_path: Path | None = None,
    daily: Collection[Instrument] = (),
) -> TwinSession:
    """Monta un perfil: mismas piezas que ``engine.live.build_session`` pero con ``SimBroker`` y su carpeta.

    Las velas salen de ``store`` o de ``raw_reader`` (precios sin ajustar). ``calendar``, ``earnings``, ``bench_path``
    y ``strategy_state_path`` son los del paper de IBKR: eventos, días de resultados, banquillo y pesos. ``daily``: los
    valores que van con velas de 1 día (estilo de órdenes de S31)."""
    if (store is None) == (raw_reader is None):
        raise ValueError("build_twin necesita store o raw_reader (uno de los dos)")
    folder = profile.folder(root)
    folder.mkdir(parents=True, exist_ok=True)
    limits = profile.limits(limits or load_risk_limits())
    costs = costs or profile.costs()
    base = engine_config or EngineConfig.from_config()
    engine_config = replace(base, state_path=folder / "engine_state.json", journal_path=folder / "journal.jsonl")
    journal = journal if journal is not None else JsonlJournal(folder / "journal.jsonl")
    allocated = profile.capital or capital or base.allocated_capital or limits.allocated_capital
    actions = actions if actions is not None else MemoryCorporateActions()
    raw: BarReader = raw_reader if raw_reader is not None else PointInTimeReader(store)  # type: ignore[arg-type]
    reader = GuardedReader(AdjustedReader(raw, actions))
    exec_reader = GuardedReader(raw)  # el simulador ejecuta a precios reales
    params = apply_weights(load_params(), ml_model if profile.use_ml else None)
    kill_switch = KillSwitch()
    broker = SimBroker(
        exec_reader,
        costs,
        initial_cash=allocated,
        actions=actions,
        order_style=OrderStyle.from_config().with_daily(daily),
    )
    engine = Engine(
        reader=reader,
        universe=list(universe),
        strategies=profile.build_strategies(reader, list(universe)),
        director=VotingDirector(
            reader,
            costs,
            params,
            allow_short=limits.allow_short,
            bench_path=bench_path,
            strategy_state_path=strategy_state_path,
        ),
        risk=RiskEngine(
            limits,
            costs,
            kill_switch,
            vol_target=PortfolioVolTarget(reader),
            entry_filters=EntryFilters(reader, list(universe)),
        ),
        broker=broker,
        journal=journal,
        kill_switch=kill_switch,
        allocated_capital=allocated,
        mode="paper",
        config=engine_config,
        other_readers=(exec_reader,),
        sessions=data_config.sessions,
        calendar=calendar,
        earnings=earnings if base.earnings_blackout_days > 0 else None,
    )
    return TwinSession(profile, engine, broker, journal, folder)
