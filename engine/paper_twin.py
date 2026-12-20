"""Paper interno con precios reales, en paralelo al paper de IBKR (bloque S32, «paper doble»).

Cada **perfil** de ``config/paper_twin.example.yaml`` es una versión del bot que opera con el ``SimBroker`` (mismos
costes, stops, estilo de órdenes de S31 y salidas parciales de S38) sobre las MISMAS velas que el paper de IBKR
(``store_path`` de ``config/live``). Así se comparan a la vez: IBKR paper (ejecución real) frente a interno
(ejecución simulada), y varias versiones del bot entre sí, sin pisarse:

- Cada perfil tiene su carpeta ``engine_state/paper/<nombre>/`` (estado, diario, candado y ``status.json``).
- Un perfil nunca envía órdenes a IBKR: solo usa el simulador. No hay forma de pasarle un broker real.
- Los perfiles pueden cambiar el capital y usar o no el modelo de ML aprobado; el resto sale de la config común.
- No descarga datos por su cuenta: lee el almacén que actualiza ``engine.live`` (``--actualizar`` para hacerlo él).

Uso: ``python -m engine.paper_twin --una-vez`` (todos los perfiles encendidos) o ``--bucle``. El informe semanal
(``engine.weekly_report``) lee sus diarios.
"""

from __future__ import annotations

import argparse
import re
import time as time_module
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backtest_and_sim.sim_broker import SimBroker
from core.config import load_config
from core.interfaces import CostEstimator
from data.config import DataConfig, load_data_config
from data.corporate_actions import AdjustedReader, MemoryCorporateActions
from data.store import BarStore, PointInTimeReader
from engine.backtest import default_strategies
from engine.clock import GuardedReader, require_utc
from engine.control import write_status
from engine.journal import EngineJournal, JsonlJournal
from engine.narrator import sync_notices
from engine.runner import Engine, EngineConfig, StepResult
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

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ROOT = Path("engine_state/paper")


class PaperTwinError(ValueError):
    """Configuración de los perfiles inválida."""


@dataclass(frozen=True, slots=True)
class TwinProfile:
    """Una versión del bot en paper interno."""

    name: str
    enabled: bool = True
    capital: float | None = None  # None = el mismo capital que el paper de IBKR
    use_ml: bool = True  # usar el modelo de ML aprobado (si hay)

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise PaperTwinError(f"perfil {self.name!r}: solo minúsculas, números, '-' y '_' (máx. 32)")
        if self.capital is not None and not self.capital > 0:
            raise PaperTwinError(f"perfil {self.name}: el capital debe ser positivo")

    def folder(self, root: Path = ROOT) -> Path:
        return root / self.name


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
                bool(item.get("enabled", True)),
                None if cap is None else float(cap),
                bool(item.get("use_ml", True)),
            )
        )
    names = [p.name for p in out]
    if len(names) != len(set(names)):
        raise PaperTwinError("paper_twin.profiles: nombres repetidos (cada perfil necesita su carpeta)")
    return out


def load_profiles() -> tuple[bool, list[TwinProfile]]:
    """``(encendido, perfiles)`` de ``config/paper_twin(.example).yaml``."""
    raw = load_config("paper_twin")
    return bool(raw.get("enabled", False)), profiles_from_dict(raw)


@dataclass
class TwinSession:
    """Un perfil montado: motor con ``SimBroker`` y su propia carpeta."""

    profile: TwinProfile
    engine: Engine
    broker: SimBroker
    journal: EngineJournal
    folder: Path

    def run_once(self, now: datetime) -> StepResult:
        """Un paso del perfil (las velas ya las ha puesto el paper de IBKR en el almacén)."""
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
    store: BarStore,
    universe: Sequence[Any],
    data_config: DataConfig,
    journal: EngineJournal | None = None,
    root: Path = ROOT,
    limits: RiskLimits | None = None,
    costs: CostEstimator | None = None,
    engine_config: EngineConfig | None = None,
    capital: float | None = None,
    ml_model: Any = None,
) -> TwinSession:
    """Monta un perfil: mismas piezas que ``engine.live.build_session`` pero con ``SimBroker`` y su carpeta."""
    folder = profile.folder(root)
    folder.mkdir(parents=True, exist_ok=True)
    limits = limits or load_risk_limits()
    costs = costs or CostModel.from_config()
    base = engine_config or EngineConfig.from_config()
    engine_config = replace(base, state_path=folder / "engine_state.json", journal_path=folder / "journal.jsonl")
    journal = journal if journal is not None else JsonlJournal(folder / "journal.jsonl")
    allocated = profile.capital or capital or base.allocated_capital or limits.allocated_capital
    actions = MemoryCorporateActions()
    raw = PointInTimeReader(store)
    reader = GuardedReader(AdjustedReader(raw, actions))
    exec_reader = GuardedReader(raw)  # el simulador ejecuta a precios reales
    params = apply_weights(load_params(), ml_model if profile.use_ml else None)
    kill_switch = KillSwitch()
    broker = SimBroker(
        exec_reader, costs, initial_cash=allocated, actions=actions, order_style=OrderStyle.from_config()
    )
    engine = Engine(
        reader=reader,
        universe=list(universe),
        strategies=default_strategies(reader, list(universe)),
        director=VotingDirector(reader, costs, params, allow_short=limits.allow_short),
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
    )
    return TwinSession(profile, engine, broker, journal, folder)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Paper interno con precios reales (S32)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--una-vez", action="store_true")
    mode.add_argument("--bucle", action="store_true")
    args = parser.parse_args(argv)
    enabled, profiles = load_profiles()
    active = [p for p in profiles if p.enabled]
    if not enabled or not active:
        print("paper interno apagado (config/paper_twin: enabled y algún perfil encendido)")
        return 0
    from engine.live import LiveConfig, _load_ml_model

    live = LiveConfig.from_config()
    data_config = load_data_config()
    from engine.timeframes import TimeframeRoutedBackend

    routes = TimeframeRoutedBackend(Path(live.store_path or data_config.store_path))  # #47
    routes.set_assets(live.assets)
    store = BarStore(routes)
    ml = _load_ml_model()
    sessions = [
        build_twin(p, store=store, universe=live.universe, data_config=data_config, ml_model=ml) for p in active
    ]
    while True:
        now = datetime.now(UTC)
        for s in sessions:
            try:
                s.run_once(now)
            except Exception as exc:  # un perfil que falla no para a los demás
                print(f"perfil {s.profile.name}: {type(exc).__name__}: {exc}")
        if args.una_vez:
            return 0
        time_module.sleep(max(60.0, live.interval_minutes * 60))


if __name__ == "__main__":
    raise SystemExit(main())
