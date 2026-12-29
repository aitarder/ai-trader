"""Motor: en cada paso de tiempo junta datos → estrategias → director → riesgo → broker → diario.

El mismo código sirve para backtest (``SimBroker``), paper y real (``IbkrBroker``): solo cambia el ``Broker`` y
quién marca el reloj (el backtest recorre las fechas de las velas; en vivo, el reloj de pared).

Orden de un paso ``step(now)`` (fijo, ver ``docs/TAREAS.md`` S5):

1. ``reader.set_now(now)``: a partir de aquí nadie puede leer velas posteriores a ``now``.
2. ``broker.fills(now)`` → diario; las entradas guardan su stop y las órdenes ejecutadas del todo dejan de estar
   pendientes (una parcial sigue pendiente mientras el broker la tenga viva) → guardar → ``ack_fills`` si el
   broker lo ofrece (un lote repetido tras un reinicio que ya estaba apuntado no se apunta otra vez).
3. ``broker.configure(capital asignado, copia del kill-switch)`` → ``broker.state(now)`` → ``risk.check_state``
   (kill-switch por drawdown en cada paso, aunque no haya propuestas; si salta, anula las entradas pendientes)
   → equity al diario.
4. Para cada activo del universo **con una vela nueva** desde el último paso y **sin orden pendiente** (ni del
   motor ni viva en el broker): velas point-in-time → stop (si el cierre lo cruza, FLAT directo) o estrategias →
   ``Director`` → ``RiskGate`` (con el último cierre conocido) → diario (siempre) → si no es BLOCK, la pendiente
   se guarda en disco y luego ``broker.submit``.
5. Guardar el estado (kill-switch, capital, stops, pendientes, última vela vista) si hay ``state_path``.

Decisiones de diseño (ver el PR de S5):
- Solo se decide sobre velas nuevas: la misma vela no genera dos órdenes (ni tras reiniciar). Si una vela se
  publica tan tarde que la siguiente ya ha abierto (con calendario de sesiones, decisión #32: la siguiente sesión de
  su mercado; sin él, ha pasado otro periodo entero desde su cierre), no se decide sobre ella (se ejecutaría
  a un precio anterior a la decisión). Retraso normal (minutos en cripto) se acepta: la decisión no ve nada de
  ese hueco, así que el error de precio no tiene sesgo.
- Un activo con orden pendiente no recibe otra (evita duplicados si el broker tarda en ejecutar). La orden no se
  olvida aunque tarde (se avisa en el diario); con el kill-switch activo, las entradas pendientes se anulan
  (el broker hace lo mismo en ``configure``) y los FLAT siguen.
- Riesgo y director ven un estado **proyectado**: las órdenes aprobadas en este mismo paso (o aún pendientes)
  cuentan ya como posición. Sin esto, dos compras en el mismo paso podrían saltarse ``max_gross_exposure``.
- Stop (decisión #29): el broker lleva el stop VIVO de cada posición (``stop_kind`` de la propuesta: fijo o trailing) y
  lo ejecuta dentro de la vela; su ``Fill`` llega por ``fills`` y el motor solo lo anota. Además el motor lo
  comprueba como respaldo (por cierre): si el cierre lo cruza, propone FLAT (que también pasa por ``risk/``) y se
  ejecuta en la apertura siguiente, con su gap. Con la posición ya cerrada por el broker no propone nada.
- Todo error de un módulo se propaga: un backtest con un fallo silencioso es peor que uno que se para.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from core.bars import usual_spacing
from core.config import load_config
from core.contracts import (
    AssetClass,
    Bar,
    DecisionRecord,
    Direction,
    Fill,
    Instrument,
    LookAheadError,
    MarketEvent,
    PortfolioState,
    Position,
    RiskDecision,
    RiskVerdict,
    Signal,
    StopKind,
    TradeProposal,
)
from core.interfaces import Broker, Director, EventSource, RiskGate
from core.market_calendar import NEW_YORK, UsMarketCalendar
from data.corporate_actions import ActionKind, CorporateAction, CorporateActionSource, newly_applicable
from data.sessions import SessionCalendar
from engine.clock import GuardedReader, require_utc
from engine.delisting import DelistingSource, describe, is_known, settlement_price
from engine.earnings_dates import EarningsDates, near_release
from engine.journal import EngineJournal, EquityPoint, Note, parse_dt
from engine.partial_exits import (
    PartialState,
    SupportsPartialExit,
    SupportsTrailAfterPartial,
    SupportsTrailingBest,
    SupportsTrailTighten,
    quantity_step,
)
from engine.state import EngineState, PendingOrder, StopInfo, load_state, save_state
from engine.trade_ledger import TradeLedger
from execution.ibkr_client import BrokerConnectionError, BrokerError
from execution.splits import is_common
from portfolio.trade_plan import PartialExitConfig, TradePlan
from risk.trade_limit import DailyEntryLimit
from strategies.base_strategy import BaseStrategy

MODES = ("backtest", "paper", "live")
CAPITAL_TOLERANCE = 1e-6
SPLIT_WAIT = timedelta(days=2)  # lo que se espera a que IBKR aplique un split que ya dan los datos
SPLIT_WINDOW = timedelta(days=5)  # IBKR y los datos hablan del mismo split si se llevan menos (con fin de semana)


@runtime_checkable
class ChecksState(Protocol):
    """Extra opcional de ``RiskGate`` (``RiskEngine`` lo cumple): revisa la cuenta en cada paso y activa el
    kill-switch si el drawdown llega al máximo, aunque ese paso no haya ninguna propuesta que evaluar."""

    def check_state(self, state: PortfolioState, now: datetime) -> None: ...


@runtime_checkable
class ReportsPendingOrders(Protocol):
    """Extra opcional del broker (``SimBroker`` e ``IbkrBroker`` lo cumplen): activos con órdenes aún vivas o
    con alguna ejecución que ``fills`` aún no ha entregado.

    Sin esto, una orden cancelada o rechazada por el broker (que nunca da ``Fill``) dejaría el activo bloqueado
    para siempre en el motor, y una ejecución parcial no se distinguiría de la última.
    """

    def pending_instruments(self) -> frozenset[Instrument]: ...


@runtime_checkable
class AcknowledgesFills(Protocol):
    """Extra opcional del broker (``IbkrBroker`` lo cumple): el motor confirma que ya apuntó y guardó el último lote
    de ``fills`` (por su número). Sin confirmar, el broker lo vuelve a entregar tras un reinicio (no se pierde del
    diario)."""

    @property
    def fills_batch(self) -> int: ...

    def ack_fills(self, batch: int | None = None) -> None: ...


class SplitSeen(Protocol):
    """Split que el broker ya ha aplicado a una posición (``execution.ledger.SplitRecord``)."""

    @property
    def instrument(self) -> Instrument: ...

    @property
    def ratio(self) -> float: ...

    @property
    def at(self) -> datetime: ...

    @property
    def quantity_ratio(self) -> float: ...


@runtime_checkable
class AppliesSplits(Protocol):
    """Extra opcional del broker (``IbkrBroker`` lo cumple): ajusta solo sus posiciones cuando IBKR aplica un split."""

    def applied_splits(self) -> Sequence[SplitSeen]: ...

    def expect_split(self, instrument: Instrument, ratio: float, now: datetime) -> None: ...


@runtime_checkable
class LearnsSplits(Protocol):
    """Extra opcional de la fuente de acciones corporativas (``engine.live_splits.LiveSplits`` lo cumple)."""

    def on_broker_split(self, instrument: Instrument, ratio: float, now: datetime) -> None: ...

    def data_behind(self, instrument: Instrument, now: datetime) -> bool:
        """El broker ya ha aplicado un split y las velas guardadas siguen en los precios de antes."""
        ...


class EntryCalendar(Protocol):
    """Calendario de eventos (S36; ``events.live.EventCalendar`` lo cumple): cuándo no abrir y cuánto bajar el riesgo.

    ``entry_check`` devuelve algo con ``blocked`` (bool) y ``reason`` (texto). Solo se consulta para ENTRADAS nuevas:
    las salidas y los stops no pasan por aquí."""

    def entry_check(self, instrument: Instrument, at: datetime) -> Any: ...

    def risk_multiplier(self, instrument: Instrument, at: datetime) -> float: ...


class KillSwitchLike(Protocol):
    """Lo que el motor usa del kill-switch (``risk.kill_switch.KillSwitch`` lo cumple)."""

    @property
    def active(self) -> bool: ...

    @property
    def reason(self) -> str: ...

    @property
    def invalid_state(self) -> bool: ...

    def activate(self, reason: str, now: datetime, *, invalid_state: bool = False) -> None: ...

    def deactivate(self) -> None: ...

    def to_dict(self) -> dict[str, Any]: ...


_NY = ZoneInfo("America/New_York")  # día de bolsa de la pausa por sentido y de los resultados (#50)
_SESSION_CLASSES = frozenset({AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX})  # mercados con sesión diaria


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """Parámetros de ``config/engine.example.yaml``."""

    lookback_bars: int = 300
    enforce_stops: bool = True
    pending_order_timeout: timedelta = timedelta(hours=120)
    allocated_capital: float | None = None  # None = el de config/risk_limits
    state_path: Path | None = None
    journal_path: Path | None = None
    # Pausa tras un stop CON PÉRDIDA: durante estas horas no se vuelve a entrar en el MISMO activo y lado (el
    # contrario sí). Un trader no recompra al día siguiente lo que le acaba de sacar el stop. 0 = sin pausa.
    reentry_cooldown_hours: float = 0.0
    # Pausa por sentido (decisión #50): con tantos stops CON PÉRDIDA en el mismo sentido (largo o corto) el mismo día
    # de Nueva York, no se abre nada más en ese sentido hasta el día siguiente. 0 = sin pausa.
    direction_pause_stops: int = 0
    # Días de resultados (decisión #50): sin entradas nuevas en una acción desde N días de bolsa antes hasta N días
    # después de su presentación de resultados (calendario de ``engine.calendar``). 0 = sin esta regla.
    earnings_blackout_days: int = 0

    def __post_init__(self) -> None:
        if self.lookback_bars < 1:
            raise ValueError("lookback_bars debe ser positivo")
        if self.pending_order_timeout <= timedelta(0):
            raise ValueError("pending_order_timeout debe ser positivo")
        if not (math.isfinite(self.reentry_cooldown_hours) and self.reentry_cooldown_hours >= 0):
            raise ValueError("reentry_cooldown_hours debe ser un número >= 0")
        if self.direction_pause_stops < 0:
            raise ValueError("direction_pause_stops debe ser un entero >= 0")
        if self.earnings_blackout_days < 0:
            raise ValueError("earnings_blackout_days debe ser un entero >= 0")
        if self.allocated_capital is not None and not (
            math.isfinite(self.allocated_capital) and self.allocated_capital > 0
        ):
            raise ValueError("allocated_capital debe ser un número positivo y finito")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EngineConfig:
        capital = data.get("allocated_capital")
        lookback = data.get("lookback_bars", 300)
        stops = data.get("enforce_stops", True)
        timeout = data.get("pending_order_timeout_hours", 120)
        if isinstance(lookback, bool) or not isinstance(lookback, int):
            raise ValueError(f"lookback_bars debe ser un entero, recibido {lookback!r}")
        if not isinstance(stops, bool):
            raise ValueError(f"enforce_stops debe ser true o false, recibido {stops!r}")
        if isinstance(timeout, bool) or not isinstance(timeout, int | float):
            raise ValueError(f"pending_order_timeout_hours debe ser un número, recibido {timeout!r}")
        if capital is not None and (isinstance(capital, bool) or not isinstance(capital, int | float)):
            raise ValueError(f"allocated_capital debe ser un número o null, recibido {capital!r}")
        state_path = data.get("state_path")
        journal_path = data.get("journal_path")
        cooldown = data.get("reentry_cooldown_hours", 0)
        if isinstance(cooldown, bool) or not isinstance(cooldown, int | float):
            raise ValueError(f"reentry_cooldown_hours debe ser un número, recibido {cooldown!r}")
        pause = data.get("direction_pause_stops", 0)
        blackout = data.get("earnings_blackout_days", 0)
        for name, value in (("direction_pause_stops", pause), ("earnings_blackout_days", blackout)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} debe ser un entero, recibido {value!r}")

        return cls(
            lookback_bars=lookback,
            enforce_stops=stops,
            pending_order_timeout=timedelta(hours=float(timeout)),
            allocated_capital=float(capital) if capital is not None else None,
            state_path=Path(state_path) if state_path else None,
            journal_path=Path(journal_path) if journal_path else None,
            reentry_cooldown_hours=float(cooldown),
            direction_pause_stops=pause,
            earnings_blackout_days=blackout,
        )

    @classmethod
    def from_config(cls) -> EngineConfig:
        return cls.from_dict(load_config("engine"))


@dataclass(frozen=True, slots=True)
class StepResult:
    """Lo que pasó en un paso (para la API, la app y los tests)."""

    now: datetime
    state: PortfolioState  # estado de la cuenta al empezar el paso (tras las ejecuciones)
    fills: tuple[Fill, ...]
    decisions: tuple[DecisionRecord, ...]


class Engine:
    """Conecta todos los módulos. Ver el docstring del módulo para el orden exacto de cada paso.

    ``reader`` es el ``GuardedReader`` que también deben usar las estrategias, el director y el simulador
    (constrúyelos con él); así cualquier lectura del futuro, venga de donde venga, da ``LookAheadError``.
    ``kill_switch`` es el mismo objeto que usa el ``RiskEngine``. ``other_readers``: otros lectores vigilados a
    los que el motor también marca el reloj (p. ej. el lector SIN ajustar del broker, que debe ejecutar a precios
    reales mientras las estrategias leen precios ajustados por splits/dividendos).
    ``sessions`` (decisión #32): calendario de sesiones (``data.sessions``). Con él, una vela diaria de acciones, ETF
    o índices solo se descarta por "tardía" si la siguiente sesión de su mercado ya abrió; sin él (o sin hora de
    apertura, o con velas que no son de cierre de sesión, o cripto y forex), vale la regla por periodos.
    """

    def __init__(
        self,
        *,
        reader: GuardedReader,
        universe: Sequence[Instrument],
        strategies: Sequence[BaseStrategy],
        director: Director,
        risk: RiskGate,
        broker: Broker,
        journal: EngineJournal,
        kill_switch: KillSwitchLike,
        allocated_capital: float,
        mode: str,
        config: EngineConfig | None = None,
        event_sources: Sequence[EventSource] = (),
        other_readers: Sequence[GuardedReader] = (),
        delistings: DelistingSource | None = None,
        corporate_actions: CorporateActionSource | None = None,
        sessions: SessionCalendar | None = None,
        calendar: EntryCalendar | None = None,
        earnings: EarningsDates | None = None,
    ) -> None:
        """``corporate_actions`` (S17, decisión #31): con broker real (IBKR) el motor lee cada paso los splits y
        dividendos nuevos, ajusta sus órdenes pendientes y cuadra la posición con la del broker; si no cuadra, ese
        activo no opera ese día. En backtest el simulador ya aplica las acciones: no se pasa.

        ``calendar`` (S36): antes de cada ENTRADA nueva se consulta ``entry_check`` (si bloquea, no se abre y el motivo
        queda en el diario) y ``risk_multiplier`` (baja el riesgo propuesto). Las salidas y los stops no se tocan.
        ``earnings`` (decisión #50, solo en vivo): fechas de resultados por acción; con ``earnings_blackout_days`` > 0
        no se abre en una acción cerca de su presentación.
        Si el director tiene ``update_outcomes`` (S35), el motor le pasa las operaciones cerradas (netas de costes) y
        guarda entre reinicios ese libro y el contador del techo diario de ``risk/``."""
        if mode not in MODES:
            raise ValueError(f"mode debe ser uno de {MODES}, recibido {mode!r}")
        if not universe:
            raise ValueError("el universo está vacío")
        if len(set(universe)) != len(universe):
            raise ValueError("el universo tiene activos repetidos")
        if not strategies:
            raise ValueError("hace falta al menos una estrategia")
        ids = [s.strategy_id for s in strategies]
        if len(set(ids)) != len(ids):
            raise ValueError(f"ids de estrategia repetidos: {ids}")
        self.config = config or EngineConfig()
        needed = max(s.metadata.min_history for s in strategies)
        if self.config.lookback_bars < needed:
            raise ValueError(
                f"lookback_bars={self.config.lookback_bars} es menor que la historia mínima de las estrategias "
                f"({needed})"
            )
        if not (math.isfinite(allocated_capital) and allocated_capital > 0):
            raise ValueError("allocated_capital debe ser un número positivo y finito")

        self.reader = reader
        self.universe = tuple(universe)
        self.strategies = tuple(strategies)
        self.director = director
        self.risk = risk
        self.broker = broker
        self.journal = journal
        self.kill_switch = kill_switch
        self.mode = mode
        self.event_sources = tuple(event_sources)
        self.other_readers = tuple(other_readers)
        self.delistings = delistings
        self.corporate_actions = corporate_actions
        self.sessions = sessions
        self.calendar = calendar
        self.earnings = earnings
        self._earnings_noted: dict[Instrument, date] = {}
        self.ledger = TradeLedger()
        self._warned_no_stop: set[Instrument] = set()
        self._warned_no_partial: set[Instrument] = set()
        self._warned_stale: set[Instrument] = set()
        self._restarted = True  # el broker puede estar esperando la confirmación de un lote ya apuntado

        saved = load_state(self.config.state_path) if self.config.state_path else None
        if saved is None:
            self._state = EngineState(allocated_capital=allocated_capital)
        else:
            # Lo guardado manda: el capital se ajustó desde la app y el kill-switch solo lo quita una persona.
            self._state = saved
            load_memory = getattr(director, "load_dict", None)
            if callable(load_memory) and saved.director:
                load_memory(saved.director)  # el director recuerda sus entradas (salida por tiempo, S9)
            restored = saved.kill_switch
            if restored.get("active") and not kill_switch.active:
                raw = restored.get("activated_at")
                at = parse_dt(raw) if isinstance(raw, str) else None
                if at is None:
                    raise ValueError("estado guardado: kill-switch activo sin 'activated_at'")
                kill_switch.activate(
                    str(restored.get("reason") or "restaurado tras reinicio"),
                    at,
                    invalid_state=bool(restored.get("invalid_state", False)),
                )
            if saved.ledger:
                self.ledger.load_dict(saved.ledger)
            self._restore_entry_limit(saved.entry_limit)
        self._push_outcomes()

    # ------------------------------------------------------------------------------------------ S36

    def _restore_entry_limit(self, saved: Mapping[str, Any]) -> None:
        """Techo diario de ``risk/``: recupera el contador del día (el techo vigente es el de la config actual)."""
        current = getattr(self.risk, "entry_limit", None)
        if saved and isinstance(current, DailyEntryLimit):
            self.risk.entry_limit = DailyEntryLimit.from_dict(saved, current.max_entries)  # type: ignore[attr-defined]

    def _push_outcomes(self) -> None:
        """Pasa al director las operaciones cerradas (si sabe medirlas: ``update_outcomes``)."""
        update = getattr(self.director, "update_outcomes", None)
        if callable(update):
            update(list(self.ledger.closed))

    def _ledger_fill(self, fill: Fill, stop_hint: float | None) -> None:
        if self.ledger.on_fill(fill, stop_hint):
            self._push_outcomes()

    def _entry_at(self, instrument: Instrument, now: datetime) -> datetime:
        """Cuándo se ejecutaría una entrada enviada ahora: ya o, con su bolsa cerrada, en la apertura siguiente.

        El calendario y los resultados se miran para ese momento. Con velas de 1 día se decide tras el cierre: mirando
        la hora de la decisión, la víspera de la Fed o de unos resultados pasaba por un día cualquiera.
        """
        if self.sessions is None or instrument.asset_class not in _SESSION_CLASSES:
            return now
        session = self.sessions.close_for(instrument)
        if session.open_time is None:
            return now
        if session.timezone == NEW_YORK:
            return max(now, UsMarketCalendar().next_session(now)[0])
        today = now.astimezone(ZoneInfo(session.timezone)).date()
        if today.weekday() < 5 and now < session.close_utc(today):
            return max(now, session.open_utc(today))
        return session.next_open_after(now)

    def _calendar_blocks(self, instrument: Instrument, now: datetime, positions: Mapping[Instrument, Position]) -> bool:
        """True si el calendario prohíbe ABRIR en este activo ahora (con posición abierta no se consulta)."""
        if instrument in positions:
            return False
        if self._earnings_blocks(instrument, now):
            return True
        if self.calendar is None:
            return False
        check = self.calendar.entry_check(instrument, self._entry_at(instrument, now))
        if not bool(check.blocked):
            return False
        self.journal.record_note(
            Note(now, f"calendario: no se abre nada nuevo ({check.reason})", instrument), self.mode
        )
        return True

    def _earnings_blocks(self, instrument: Instrument, now: datetime) -> bool:
        """Decisión #50: True si la entrada cae a ``earnings_blackout_days`` días de bolsa o menos de los resultados."""
        days = self.config.earnings_blackout_days
        if days <= 0 or self.earnings is None or instrument.asset_class is not AssetClass.STOCK:
            return False
        entry = self._entry_at(instrument, now)
        release = near_release(self.earnings.release_dates(instrument.symbol, now), entry, days)
        if release is None:
            return False
        if self._earnings_noted.get(instrument) == release:
            return True  # ya apuntado: una nota por presentación, no una por vela
        self._earnings_noted[instrument] = release
        self.journal.record_note(
            Note(now, f"resultados el {release:%Y-%m-%d}: no se abre nada nuevo en días de resultados", instrument),
            self.mode,
        )
        return True

    def _calendar_scaled(
        self, proposal: TradeProposal, positions: Mapping[Instrument, Position], now: datetime
    ) -> TradeProposal | None:
        """Baja el riesgo de una ENTRADA nueva según el calendario (nunca lo sube). ``None`` = multiplicador nulo."""
        instrument = proposal.instrument
        if self.calendar is None or proposal.direction is Direction.FLAT or instrument in positions:
            return proposal
        mult = float(self.calendar.risk_multiplier(instrument, self._entry_at(instrument, now)))
        if not math.isfinite(mult) or mult >= 1.0:
            return proposal
        if mult <= 0:
            self.journal.record_note(Note(now, "calendario: riesgo x0, no se abre", instrument), self.mode)
            return None
        return replace(
            proposal,
            proposed_fraction=proposal.proposed_fraction * mult,
            reason=f"{proposal.reason}; calendario: riesgo x{mult:.2f} por evento ese día",
        )

    # ------------------------------------------------------------------------------------------ controles

    @property
    def allocated_capital(self) -> float:
        return self._state.allocated_capital

    @property
    def pending(self) -> Mapping[Instrument, PendingOrder]:
        return dict(self._state.pending)

    def last_decided(self, instrument: Instrument) -> datetime | None:
        """Cierre de la última vela de ``instrument`` ya evaluada (se conserva tras un reinicio), o ``None``."""
        return self._state.last_seen.get(instrument)

    @property
    def stops(self) -> Mapping[Instrument, StopInfo]:
        return dict(self._state.stops)

    def set_allocated_capital(self, capital: float, now: datetime) -> None:
        """Cambia el capital asignado (desde la app). Se aplica en el siguiente paso y queda en el diario."""
        require_utc("now", now)
        if not (math.isfinite(capital) and capital > 0):
            raise ValueError("allocated_capital debe ser un número positivo y finito")
        old = self._state.allocated_capital
        self._state.allocated_capital = float(capital)
        self.journal.record_note(Note(now, f"capital asignado cambiado de {old:g} a {capital:g}"), self.mode)
        self._save()

    def activate_kill_switch(self, reason: str, now: datetime) -> None:
        """Botón de parada: bloquea toda entrada nueva y, en el siguiente paso, cierra todas las posiciones (#28)."""
        self.kill_switch.activate(reason, now)
        self.journal.record_note(Note(now, f"kill-switch activado: {reason}"), self.mode)
        self._apply_kill_switch(now)
        self._save()

    def deactivate_kill_switch(self, now: datetime, who: str) -> None:
        """Solo por orden de una persona (``who`` queda en el diario)."""
        require_utc("now", now)
        if not who.strip():
            raise ValueError("hay que indicar quién desactiva el kill-switch")
        self.kill_switch.deactivate()
        self.journal.record_note(Note(now, f"kill-switch desactivado por {who}"), self.mode)
        self._save()

    # ------------------------------------------------------------------------------------------ paso

    def step(self, now: datetime) -> StepResult:
        """Un paso completo del motor en el instante ``now`` (UTC).

        En paper/live ``now`` es la hora real UTC. Cualquier error (p. ej. conexión o descuadre del broker) se
        anota en el diario con su tipo y se vuelve a lanzar: quien llama decide si reintentar. El estado se guarda
        también a mitad de paso (tras las ejecuciones y antes de cada envío), así que un reinicio sigue desde lo
        último que ya se hizo, no desde el principio del paso.
        """
        try:
            return self._step(now)
        except Exception as exc:
            if now.tzinfo is not None:
                self.journal.record_note(Note(now, f"error en el paso: {type(exc).__name__}: {exc}"), self.mode)
            raise

    def _step(self, now: datetime) -> StepResult:
        require_utc("now", now)
        last_now = self._state.last_now
        if last_now is not None and now < last_now:
            raise ValueError(f"el reloj no puede retroceder: {now.isoformat()} < {last_now.isoformat()}")
        self.reader.set_now(now)
        for other in self.other_readers:
            other.set_now(now)

        self._announce_splits(now)
        fills = tuple(self._collect_fills(now)) + tuple(self._settle_delistings(now))

        kill_active = self.kill_switch.active
        self.broker.configure(allocated_capital=self._state.allocated_capital, kill_switch_active=kill_active)
        if kill_active:
            self._drop_pending_entries(now)
        state = self.broker.state(now)
        self._record_broker_notes(now)
        invalid = _non_finite_fields(state)
        if invalid:
            return self._halt_invalid_state(state, fills, invalid, now)
        self._check_state(state, now)
        self._apply_broker_splits(now)
        self._apply_corporate_actions(state, now)
        if isinstance(self.risk, ChecksState):
            self.risk.check_state(state, now)
            if self.kill_switch.active and not kill_active:
                self.journal.record_note(Note(now, f"kill-switch activado: {self.kill_switch.reason}"), self.mode)
                self._apply_kill_switch(now)
                kill_active = True
        # La copia del kill-switch del estado es la de antes de ``check_state``: si acaba de saltar, que conste.
        point = replace(EquityPoint.from_state(state), kill_switch_active=self.kill_switch.active)
        self.journal.record_equity(point, self.mode)

        positions = {p.instrument: p for p in state.positions if p.quantity != 0}
        alive = self._broker_pending()
        self._warn_stale_pending(now)
        self._reconcile_pending(now, positions, alive)
        self._drop_closed_stops(positions, alive)
        events = self._collect_events(now)

        projected = self._project(state, self._state.pending)
        decisions: list[DecisionRecord] = []
        if self.kill_switch.active and not self.kill_switch.invalid_state:
            # Decisión #28: kill-switch activo (y estado válido) → cerrar TODAS las posiciones con órdenes normales.
            decisions.extend(self._close_all(now, positions, projected, alive))
            projected = self._project(state, self._state.pending)
        for instrument in self.universe:
            record = self._decide(instrument, now, positions, projected, events, alive)
            if record is None:
                continue
            decisions.append(record)
            pending = self._state.pending.get(instrument)
            if pending is not None and pending.submitted_at == now:
                projected = self._project(projected, {instrument: pending})

        if self.kill_switch.active and not kill_active:
            # risk/ lo ha activado en este paso (drawdown): las entradas aún pendientes no deben ejecutarse en la
            # próxima apertura, que llega antes del siguiente ``configure``.
            self.journal.record_note(Note(now, f"kill-switch activado: {self.kill_switch.reason}"), self.mode)
            self._apply_kill_switch(now)

        self._state.last_now = now
        # Un activo ya cerrado en el broker cuyo ``Fill`` aún no ha llegado conserva lo que se sabía de él: hace falta
        # su precio medio para saber si el stop que lo cerró perdió dinero.
        known = {i: k for i, k in self._state.known_positions.items() if i in alive}
        self._state.known_positions = known | {i: (p.quantity, p.avg_price) for i, p in positions.items()}
        self._save()
        return StepResult(now=now, state=state, fills=fills, decisions=tuple(decisions))

    # ------------------------------------------------------------------------------------------ piezas del paso

    def _settle_delistings(self, now: datetime) -> list[Fill]:
        """S13: cierra las posiciones de los valores deslistados conocidos en ``now`` (una sola vez por valor).

        Con un broker que sabe liquidarlos (``settle_delisting``, el simulador) se cierra al precio de
        ``engine.delisting.settlement_price``; con uno real (IBKR liquida él mismo) solo se anota y la
        reconciliación lo recoge.
        Desde ese momento el activo no recibe más decisiones.
        """
        if self.delistings is None:
            return []
        fills: list[Fill] = []
        universe = set(self.universe)
        for item in sorted(self.delistings.delistings(as_of=now), key=lambda d: (d.delisted_on, d.listing_id)):
            if not is_known(item, now):
                raise LookAheadError(f"deslistado de {item.instrument.symbol} aún no conocido en {now.isoformat()}")
            instrument = item.instrument
            if instrument not in universe or instrument in self._state.delisted:
                continue
            self._state.delisted[instrument] = now
            self._state.pending.pop(instrument, None)
            self._state.released.pop(instrument, None)
            self._state.stops.pop(instrument, None)
            settle = getattr(self.broker, "settle_delisting", None)
            if not callable(settle):
                self.journal.record_note(
                    Note(now, f"deslistado ({item.reason}): el broker liquida la posición; se reconcilia", instrument),
                    self.mode,
                )
                continue
            fill = settle(instrument, partial(settlement_price, item), now)
            how = describe(item)
            if fill is None:
                self.journal.record_note(
                    Note(now, f"deslistado ({item.reason}) sin posición abierta", instrument), self.mode
                )
                continue
            self.journal.record_fill(fill, self.mode)
            self._ledger_fill(fill, None)
            self.journal.record_note(
                Note(now, f"deslistado ({item.reason}): posición cerrada a {fill.price:g} ({how})", instrument),
                self.mode,
            )
            fills.append(fill)
        if fills:
            self._save()
        return fills

    def _broker_pending(self) -> frozenset[Instrument]:
        if isinstance(self.broker, ReportsPendingOrders):
            return self.broker.pending_instruments()
        return frozenset()

    def _collect_fills(self, now: datetime) -> list[Fill]:
        if self._restarted:
            # Tras un reinicio el broker repite el lote que no llegó a confirmarse, salvo que sea el último que quedó en
            # el estado guardado (apuntado en el diario y aplicado): ese se confirma ahora.
            if isinstance(self.broker, AcknowledgesFills) and self._state.last_batch is not None:
                self.broker.ack_fills(self._state.last_batch)
            self._restarted = False
        fills = list(self.broker.fills(now))
        for fill in fills:
            if fill.filled_at > now:
                raise LookAheadError(f"el broker devolvió una ejecución futura ({fill.filled_at.isoformat()})")
        alive = self._broker_pending() if fills else frozenset()
        # IBKR reparte una misma orden en varias ejecuciones: la pendiente no se suelta hasta haber visto todo el lote.
        ended: set[Instrument] = set()
        late: dict[Instrument, PendingOrder] = {}  # entradas ya soltadas que se ejecutan ahora
        broker_stops: dict[Instrument, list[Fill]] = {}  # ejecuciones del stop que vive en el broker (decisión #29)
        for fill in fills:
            instrument = fill.instrument
            self._apply_broker_splits(now, before=fill.filled_at)
            self.journal.record_fill(fill, self.mode)
            pending = self._state.pending.get(instrument)
            self._ledger_fill(fill, self._stop_hint(instrument, pending))
            if pending is not None and pending.takes(fill.quantity):
                pending = replace(pending, filled=pending.filled + abs(fill.quantity))
                self._state.pending[instrument] = pending
                if instrument not in alive:
                    ended.add(instrument)
                self._apply_order_fill(instrument, pending, done=instrument not in alive)
                continue
            held_stop = self._state.stops.get(instrument)
            if held_stop is not None and (fill.quantity > 0) != (held_stop.direction is Direction.LONG):
                broker_stops.setdefault(instrument, []).append(fill)
                continue
            released = late.get(instrument) or self._state.released.pop(instrument, None)
            if released is not None and (fill.quantity > 0) == (released.direction is Direction.LONG):
                self._apply_order_fill(instrument, released, done=True)
                if instrument not in late:
                    late[instrument] = released
                    self.journal.record_note(
                        Note(now, "ejecución tardía de una entrada ya soltada: se le pone su stop", instrument),
                        self.mode,
                    )
                continue
            self.journal.record_note(
                Note(now, "ejecución sin orden pendiente de este motor (¿orden manual?)", instrument), self.mode
            )
        for instrument, hits in broker_stops.items():
            self._record_broker_stop(instrument, hits, now)
        for instrument in ended:
            self._state.pending.pop(instrument, None)
        self._record_execution_style(now)
        if fills:
            # Las ejecuciones ya no se repiten: que un fallo posterior no las pierda al reiniciar. Después se
            # confirman al broker (si cae entre medias, se le confirman al volver: ``last_batch``).
            if isinstance(self.broker, AcknowledgesFills):
                self._state.last_batch = self.broker.fills_batch
            self._save()
            if isinstance(self.broker, AcknowledgesFills):
                self.broker.ack_fills(self._state.last_batch)
        return fills

    def _apply_order_fill(self, instrument: Instrument, order: PendingOrder, *, done: bool) -> None:
        """Stop y salidas parciales tras una ejecución de una entrada. ``done=False``: ejecución parcial, el broker aún
        tiene la orden viva (o un ``Fill`` suyo por entregar), pero guarda ya su stop. Con un cierre no hay nada que
        hacer aquí: el stop se olvida cuando ya no hay posición (``_drop_closed_stops``), no antes, porque un cierre
        puede quedarse a medias (el resto sigue abierto y necesita su stop)."""
        if order.direction is Direction.FLAT:
            return
        self._state.stops[instrument] = StopInfo(order.direction, order.stop_distance, order.stop_kind)
        if done:
            self._remember_partials(instrument, order)

    def _record_broker_stop(self, instrument: Instrument, hits: Sequence[Fill], now: datetime) -> None:
        """El stop que vive en el broker (decisión #29) saltó antes que el respaldo del motor: lo apunta y, si cerró
        con pérdida, empieza la pausa. El stop del motor no se borra aquí: si IBKR solo ha ejecutado una parte, lo que
        queda sigue con su respaldo (``_drop_closed_stops`` lo quita cuando ya no hay posición)."""
        stop = self._state.stops[instrument]
        quantity = sum(f.quantity for f in hits)
        price = sum(f.quantity * f.price for f in hits) / quantity
        known = self._state.known_positions.get(instrument)
        if known is None or _is_loss(stop.direction, known[1], price):
            self._state.stopped_out[instrument] = (now, stop.direction)
        self.journal.record_note(
            Note(now, f"stop {stop.kind.value} ejecutado en el broker: {quantity:+g} a {price:g}", instrument),
            self.mode,
        )

    def _stop_hint(self, instrument: Instrument, pending: PendingOrder | None) -> float | None:
        """Distancia del stop con la que se abrió la operación (para medir el riesgo asumido en el libro)."""
        if pending is not None and pending.direction is not Direction.FLAT:
            return pending.stop_distance
        held = self._state.stops.get(instrument)
        if held is not None:
            return held.stop_distance
        released = self._state.released.get(instrument)
        return released.stop_distance if released is not None else None

    def _check_state(self, state: PortfolioState, now: datetime) -> None:
        if state.as_of > now:
            raise LookAheadError(f"el broker devolvió un estado futuro ({state.as_of.isoformat()})")
        if abs(state.allocated_capital - self._state.allocated_capital) > CAPITAL_TOLERANCE:
            raise RuntimeError(
                f"el broker no aplicó el capital asignado: {state.allocated_capital} != {self._state.allocated_capital}"
            )

    def _halt_invalid_state(
        self, state: PortfolioState, fills: tuple[Fill, ...], invalid: Sequence[str], now: datetime
    ) -> StepResult:
        """Estado de la cuenta no finito (decisión #28): ``PortfolioState.drawdown`` con NaN daría 0 y el kill-switch
        no saltaría nunca. Se activa el kill-switch como ``invalid_state`` (bloquea entradas y anula las pendientes,
        pero NO cierra: con datos rotos no se manda nada al broker) y se avisa en el diario. Sin más decisiones."""
        reason = f"estado de la cuenta no finito ({', '.join(invalid)}): solo se bloquea, NO se cierran posiciones"
        limits = getattr(self.risk, "limits", None)
        if not getattr(limits, "kill_switch_auto", True):
            # Decisión #39: el kill-switch solo se activa a mano. Este paso no decide nada (nada se manda al broker)
            # y se avisa; risk/ además rechaza cualquier entrada con un estado no finito.
            reason = (
                f"estado de la cuenta no finito ({', '.join(invalid)}): paso sin decisiones (kill-switch solo manual)"
            )
            self.journal.record_note(Note(now, f"AVISO: {reason}"), self.mode)
        else:
            if not self.kill_switch.active:
                self.kill_switch.activate(reason, now, invalid_state=True)
            self.journal.record_note(Note(now, f"kill-switch activado: {reason}"), self.mode)
            self._apply_kill_switch(now)
        self._state.last_now = now
        self._save()
        return StepResult(now=now, state=state, fills=fills, decisions=())

    def _close_all(
        self,
        now: datetime,
        positions: Mapping[Instrument, Position],
        projected: PortfolioState,
        alive: frozenset[Instrument],
    ) -> list[DecisionRecord]:
        """Cierra toda posición abierta con un FLAT que pasa por ``risk/`` y por el broker (como cualquier orden).

        Se salta el activo con una orden ya en curso (propia o viva en el broker): si el cierre falla, el paso
        siguiente lo reintenta."""
        records: list[DecisionRecord] = []
        why = self.kill_switch.reason or "activado"
        for instrument, position in positions.items():
            if instrument in self._state.pending or instrument in alive:
                continue
            if self._position_in_doubt(instrument, now):
                continue
            bars = [] if self._data_behind(instrument, now) else self.reader.latest(instrument, as_of=now, count=1)
            price = bars[-1].close if bars else position.last_price
            if not (math.isfinite(price) and price > 0):
                self.journal.record_note(Note(now, "kill-switch: sin precio válido para cerrar", instrument), self.mode)
                continue
            proposal = TradeProposal(
                instrument=instrument,
                created_at=now,
                direction=Direction.FLAT,
                probability=1.0,  # salida forzada, no es una apuesta
                proposed_fraction=0.0,
                stop_distance=0.0,
                contributing_signals=(),
                reason=f"kill-switch: cierre de todas las posiciones ({why})",
            )
            records.append(self._evaluate_and_submit(instrument, proposal, price, projected, positions, now))
        return records

    def _announce_splits(self, now: datetime) -> None:
        """Avisa al broker de los splits nuevos de sus posiciones ANTES de hablar con él en este paso: si IBKR aún no
        los ha aplicado, no debe reponer el stop con el precio de antes."""
        after = self._state.actions_checked_at or self._state.last_now
        if self.corporate_actions is None or after is None or not isinstance(self.broker, AppliesSplits):
            return
        for instrument in self._state.known_positions:
            ratio = _split_ratio(newly_applicable(self.corporate_actions, instrument, after=after, as_of=now))
            if ratio != 1.0:
                self.broker.expect_split(instrument, ratio, now)

    def _apply_broker_splits(self, now: datetime, before: datetime | None = None) -> None:
        """Splits que el broker ya ha aplicado a la posición: ajusta con ella lo que guarda el motor y lo apunta.

        ``before``: solo los que vio antes de esa ejecución (que ya viene en las acciones nuevas)."""
        if not isinstance(self.broker, AppliesSplits):
            return
        for split in self.broker.applied_splits():
            instrument, ratio = split.instrument, split.quantity_ratio
            done = self._state.broker_splits.get(instrument)
            if (done is not None and split.at <= done) or (before is not None and split.at > before):
                continue
            self._state.broker_splits[instrument] = split.at
            if self._state.last_now is None:
                continue  # motor recién estrenado (sin estado): es de antes y no guarda nada que ajustar
            self.ledger.on_split(instrument, ratio)
            known = self._state.known_positions.get(instrument)
            if known is not None:
                self._state.known_positions[instrument] = (known[0] * ratio, known[1] / ratio)
            if self._state.split_waiting.pop(instrument, None) is None:  # si se esperaba, ya se ajustaron
                self._scale_orders(instrument, split.ratio)
            self._state.action_blocked.pop(instrument, None)
            message = f"split (x{split.ratio:g}) aplicado: posición y stop ajustados con los de IBKR"
            self.journal.record_note(Note(now, message, instrument, (ratio, split.at)), self.mode)
            if isinstance(self.corporate_actions, LearnsSplits):
                self.corporate_actions.on_broker_split(instrument, split.ratio, now)
            self._save()

    def _scale_orders(self, instrument: Instrument, ratio: float) -> None:
        for book in (self._state.pending, self._state.released):
            order = book.get(instrument)
            if order is not None:
                book[instrument] = replace(
                    order,
                    quantity=order.quantity * ratio,
                    price=order.price / ratio,
                    base_quantity=None if order.base_quantity is None else order.base_quantity * ratio,
                    filled=order.filled * ratio,
                )

    def _already_applied(self, instrument: Instrument, ratio: float, now: datetime) -> bool:
        """El broker ya aplicó ese split hace poco (suele ir por delante de los datos)."""
        if not isinstance(self.broker, AppliesSplits):
            return False
        return any(
            s.instrument == instrument and now - s.at <= SPLIT_WINDOW and math.isclose(s.ratio, ratio, rel_tol=0.02)
            for s in self.broker.applied_splits()
        )

    def _data_behind(self, instrument: Instrument, now: datetime) -> bool:
        return isinstance(self.corporate_actions, LearnsSplits) and self.corporate_actions.data_behind(instrument, now)

    def _position_in_doubt(self, instrument: Instrument, now: datetime) -> bool:
        """Hay un split conocido y la posición del broker no cuadra con él: no se sabe cuántas acciones hay."""
        blocked = self._state.action_blocked.get(instrument) == now.date().isoformat()
        return blocked or instrument in self._state.split_waiting

    def _apply_corporate_actions(self, state: PortfolioState, now: datetime) -> None:
        """S17 (decisión #31): splits y dividendos nuevos desde el paso anterior.

        Ajusta las órdenes pendientes (cantidad × ratio, precio ÷ ratio; los stops son una distancia relativa al
        precio medio del broker y no cambian) y cuadra la posición con la que devuelve el broker: debe ser la del
        paso anterior × el ratio (y el precio medio ÷ el ratio). Si no cuadra, el activo no opera el resto del día
        y queda un aviso en el diario (el broker puede no haber ajustado aún, o el dato ser erróneo). Con IBKR, que
        ajusta la posición por su cuenta, se espera a que lo haga (``SPLIT_WAIT`` como mucho) y vuelve a operar en ese
        momento, sin perder el día entero.
        """
        today = now.date().isoformat()
        self._state.action_blocked = {i: d for i, d in self._state.action_blocked.items() if d == today}
        if self.corporate_actions is None:
            return
        for instrument, since in list(self._state.split_waiting.items()):
            if now - since > SPLIT_WAIT:
                del self._state.split_waiting[instrument]
                message = "IBKR no ha aplicado el split que daban los datos: se sigue con la posición de IBKR"
                self.journal.record_note(Note(now, message, instrument), self.mode)
        after = self._state.actions_checked_at or self._state.last_now
        self._state.actions_checked_at = now
        if after is None:
            return
        held = {p.instrument: p for p in state.positions if p.quantity != 0}
        for instrument in self.universe:
            actions = newly_applicable(self.corporate_actions, instrument, after=after, as_of=now)
            if not actions:
                continue
            ratio = _split_ratio(actions)
            if ratio != 1.0 and self._already_applied(instrument, ratio, now):
                continue
            detail = ", ".join(f"{a.kind.value} {a.value:g}" for a in actions)
            if ratio == 1.0:
                message = f"acción corporativa ({detail}): sin ajuste de cantidades"
                self.journal.record_note(Note(now, message, instrument), self.mode)
                continue
            self._scale_orders(instrument, ratio)
            problem = self._split_mismatch(held.get(instrument), self._state.known_positions.get(instrument), ratio)
            if problem is None:
                self.journal.record_note(
                    Note(now, f"split ({detail}) aplicado: la posición cuadra con el broker", instrument), self.mode
                )
            else:
                until = "hoy"
                if instrument in held and isinstance(self.broker, AppliesSplits) and is_common(ratio):
                    self._state.split_waiting[instrument] = now
                    until = "hasta que IBKR lo aplique"
                else:
                    self._state.action_blocked[instrument] = today
                message = f"AVISO split ({detail}): {problem}; {instrument.symbol} no opera {until}"
                self.journal.record_note(Note(now, message, instrument), self.mode)
        self._save()

    @staticmethod
    def _split_mismatch(position: Position | None, before: tuple[float, float] | None, ratio: float) -> str | None:
        """None si la posición del broker es la anterior × ``ratio``; si no, el motivo del descuadre."""
        had = before is not None and before[0] != 0
        if position is None:
            return None if not had else "el broker ya no devuelve la posición que había"
        if before is None or not had:
            return "el broker tiene una posición que el motor no conocía antes del split (no se puede cuadrar)"
        expected = before[0] * ratio
        tolerance = max(1e-6 * abs(expected), 1.0 if ratio < 1 else 1e-9)  # contra-split: fracciones en efectivo
        if abs(position.quantity - expected) > tolerance:
            return f"el broker devuelve {position.quantity:g} unidades y se esperaban {expected:g}"
        expected_avg = before[1] / ratio
        if expected_avg > 0 and abs(position.avg_price - expected_avg) > 0.01 * expected_avg:
            return f"el broker devuelve precio medio {position.avg_price:g} y se esperaba {expected_avg:g}"
        return None

    def _is_blocked_by_actions(self, instrument: Instrument, now: datetime) -> bool:
        return self._position_in_doubt(instrument, now) or self._data_behind(instrument, now)

    def _apply_kill_switch(self, now: datetime) -> None:
        """Avisa al broker en el acto (anula entradas pendientes): esperar al siguiente paso dejaría ejecutarse
        en la próxima apertura una entrada enviada antes del botón."""
        self.broker.configure(allocated_capital=self._state.allocated_capital, kill_switch_active=True)
        self._drop_pending_entries(now)

    def _reconcile_pending(
        self, now: datetime, positions: Mapping[Instrument, Position], alive: frozenset[Instrument]
    ) -> None:
        """Suelta las órdenes que el broker ya no tiene vivas y de las que no llegó ``Fill``.

        - Entrada y la posición ha crecido en ese sentido desde que se envió (ejecutada, o en parte, con el ``Fill``
          aún por llegar): se guarda su stop.
        - FLAT y ya no hay posición: cerrada.
        - Salida parcial de la que no se ejecutó nada: el nivel vuelve a estar por hacer y se reintenta.
        - Si no: cancelada o rechazada; se anota y el activo vuelve a decidirse con la siguiente vela.
        """
        if not isinstance(self.broker, ReportsPendingOrders) or not self._state.pending:
            return
        for instrument, pending in list(self._state.pending.items()):
            if instrument in alive:
                continue
            del self._state.pending[instrument]
            position = positions.get(instrument)
            held = position.quantity if position is not None else 0.0
            base = pending.base_quantity
            if pending.direction is Direction.FLAT:
                if position is None:
                    self._state.stops.pop(instrument, None)
                    self._state.partials.pop(instrument, None)
                    continue
                if pending.partial:
                    if pending.filled >= pending.quantity - 1e-9:
                        continue  # hecha: seguía apuntada porque el broker tenía otra ejecución por entregar
                    if pending.filled > 0 or (base is not None and abs(held) < abs(base) - 1e-9):
                        message = "salida parcial ejecutada solo en parte y cancelada por el broker: el resto sigue"
                    else:
                        message = "salida parcial cancelada o rechazada por el broker: la posición sigue entera"
                        self._redo_partial(instrument)
                    self.journal.record_note(Note(now, message, instrument), self.mode)
                    continue
                message = "cierre (FLAT) cancelado o rechazado por el broker: la posición sigue abierta"
            else:
                sign = 1.0 if pending.direction is Direction.LONG else -1.0
                if pending.filled > 0 or (held - (base or 0.0)) * sign > 1e-9:
                    if held * sign > 0:  # si no, ya la cerró su stop
                        self._apply_order_fill(instrument, pending, done=True)
                    continue
                message = f"entrada {pending.direction.value} cancelada o rechazada por el broker sin ejecutarse"
                self._state.released[instrument] = pending
                if pending.submitted_at.astimezone(UTC).date() == now.astimezone(UTC).date():
                    # Nunca se abrió: no debe gastar una de las entradas del día (16-12: tres órdenes rechazadas por
                    # IBKR agotaban el presupuesto y el motor ya no podía entrar en nada más ese día).
                    release = getattr(self.director, "release_entry", None)
                    if callable(release):
                        release(instrument, now)
                        message += "; se devuelve su hueco del presupuesto diario"
            self.journal.record_note(Note(now, message, instrument), self.mode)

    def _redo_partial(self, instrument: Instrument) -> None:
        """S38: la salida parcial no se ejecutó, así que su nivel vuelve a estar por hacer (se da por hecho al enviarla)
        y se reintenta en la siguiente vela que siga más allá del nivel."""
        raw = self._state.partials.get(instrument)
        if raw is not None:
            state = PartialState.from_dict(raw)
            if state.done > 0:
                self._state.partials[instrument] = replace(state, done=state.done - 1).to_dict()

    def _drop_pending_entries(self, now: datetime) -> None:
        """Con el kill-switch activo el broker anula las entradas pendientes (los FLAT siguen): el motor igual."""
        for instrument, pending in list(self._state.pending.items()):
            if pending.direction is not Direction.FLAT:
                del self._state.pending[instrument]
                self._state.released[instrument] = pending
                self.journal.record_note(
                    Note(now, f"entrada {pending.direction.value} pendiente anulada por el kill-switch", instrument),
                    self.mode,
                )

    def _warn_stale_pending(self, now: datetime) -> None:
        """Una orden que tarda demasiado se avisa (una vez) pero NO se olvida: el broker la sigue teniendo y, si
        el motor la soltara, podría enviar otra o perder su stop cuando por fin se ejecute."""
        for instrument, pending in self._state.pending.items():
            if now - pending.submitted_at > self.config.pending_order_timeout and instrument not in self._warned_stale:
                self._warned_stale.add(instrument)
                self.journal.record_note(
                    Note(
                        now,
                        f"orden {pending.direction.value} de {pending.quantity:g} enviada el "
                        f"{pending.submitted_at.isoformat()} sigue sin ejecutarse (¿mercado cerrado o suspendido?)",
                        instrument,
                    ),
                    self.mode,
                )
        self._warned_stale &= set(self._state.pending)

    def _drop_closed_stops(self, positions: Mapping[Instrument, Position], alive: frozenset[Instrument]) -> None:
        """Olvida el stop y las salidas parciales de lo que ya no está abierto.

        Si el broker aún tiene algo por entregar del activo (``alive``) se conservan: un stop que salta mientras corre
        el paso deja la posición a 0, pero su ``Fill`` llega en el paso siguiente y sin el stop no se reconocería (se
        apuntaba «¿orden manual?» y no empezaba la pausa)."""
        for book in (self._state.stops, self._state.partials):
            for instrument in list(book):
                if instrument not in positions and instrument not in self._state.pending and instrument not in alive:
                    del book[instrument]

    def _collect_events(self, now: datetime) -> list[MarketEvent]:
        events: list[MarketEvent] = []
        for source in self.event_sources:
            for event in source.events(as_of=now):
                if event.detected_at > now:
                    raise LookAheadError(f"evento {event.event_id} detectado en el futuro")
                events.append(event)
        return events

    def _decide(
        self,
        instrument: Instrument,
        now: datetime,
        positions: Mapping[Instrument, Position],
        projected: PortfolioState,
        events: Sequence[MarketEvent],
        alive: frozenset[Instrument] = frozenset(),
    ) -> DecisionRecord | None:
        """Decide sobre un activo. Devuelve el registro del diario o ``None`` si no hubo propuesta."""
        if instrument in self._state.delisted:
            return None  # deslistado (S13): ya no cotiza
        if self._is_blocked_by_actions(instrument, now):
            return None  # split que no cuadra con el broker: hoy no se opera (ni stops) en este activo
        bars = self.reader.latest(instrument, as_of=now, count=self.config.lookback_bars)
        if not bars:
            return None
        last = bars[-1]
        seen = self._state.last_seen.get(instrument)
        if seen is not None and last.timestamp <= seen:
            return None  # ninguna vela nueva: misma información → no se vuelve a decidir
        previous_seen = seen
        self._state.last_seen[instrument] = last.timestamp
        try:
            return self._decide_bar(instrument, now, positions, projected, events, bars, alive)
        except Exception:
            # Si el paso falla (p. ej. el director pierde la conexión), la vela no cuenta como vista: quien reintenta
            # el paso con el mismo ``now`` vuelve a decidir sobre ella (igual que tras un reinicio). Si el fallo fue
            # tras guardar la pendiente, esta impide enviar la orden dos veces.
            if previous_seen is None:
                self._state.last_seen.pop(instrument, None)
            else:
                self._state.last_seen[instrument] = previous_seen
            raise

    def _decide_bar(
        self,
        instrument: Instrument,
        now: datetime,
        positions: Mapping[Instrument, Position],
        projected: PortfolioState,
        events: Sequence[MarketEvent],
        bars: Sequence[Bar],
        alive: frozenset[Instrument],
    ) -> DecisionRecord | None:
        """Resto de ``_decide`` para una vela nueva (``bars[-1]``)."""
        last = bars[-1]
        if instrument in self._state.pending:
            return None  # hay una orden en curso; se decide de nuevo cuando se ejecute
        if instrument in alive:
            # El broker aún tiene una orden viva (p. ej. una entrada anulada por el kill-switch cuya cancelación no
            # ha confirmado): otra orden se ignoraría en el broker y, si la vieja se ejecuta, se llevaría el stop
            # de la nueva.
            self.journal.record_note(
                Note(now, "el broker aún tiene una orden viva en el activo: no se decide", instrument), self.mode
            )
            return None
        late = self._late_reason(instrument, bars, now)
        if late is not None:
            # La vela llegó tan tarde que la siguiente ya ha abierto: el simulador ejecutaría a una apertura
            # ANTERIOR a esta decisión, que además ve otros activos publicados a tiempo (fuga entre activos).
            self.journal.record_note(
                Note(
                    now,
                    f"vela de {last.timestamp.isoformat()} publicada demasiado tarde: no se decide ({late})",
                    instrument,
                ),
                self.mode,
            )
            return None

        held = positions.get(instrument)
        proposal = self._stop_proposal(instrument, now, held, last.close)
        if proposal is not None and held is not None:
            side = Direction.LONG if held.quantity > 0 else Direction.SHORT
            if _is_loss(side, held.avg_price, last.close):  # tras un stop trailing en ganancia la tendencia sigue
                self._state.stopped_out[instrument] = (now, side)
        if proposal is None:
            if held is not None:
                self._recover_partials(instrument, held, now)
            partial = self._partial_exit(instrument, now, positions.get(instrument), last.close, projected)
            if partial is not None:
                return partial
            if self._calendar_blocks(instrument, now, positions):
                return None
            signals = [strategy.on_bars(instrument, bars, now) for strategy in self.strategies]
            self._check_signals(instrument, signals, now)
            relevant = [e for e in events if not e.instruments or instrument in e.instruments]
            proposal = self.director.propose(instrument, signals, relevant, projected, now)
            if proposal is None:
                self._note_director_skip(instrument, now)
                return None
            if self._cooling_down(instrument, proposal, held, now):
                self._release_entry(proposal, now)
                return None
            scaled = self._calendar_scaled(proposal, positions, now)
            if scaled is None:
                self._release_entry(proposal, now)
                return None
            proposal = scaled
        self._check_proposal(instrument, proposal, now)

        return self._evaluate_and_submit(instrument, proposal, last.close, projected, positions, now)

    def _note_director_skip(self, instrument: Instrument, now: datetime) -> None:
        """Si el director descartó una ENTRADA con motivo (cupo, beneficio/riesgo, apertura, meta-filtro), lo apunta
        en el diario para el informe diario (``engine.daily_report``). Sin motivo = no había señal: no se apunta."""
        reason = getattr(self.director, "last_skip_reason", None)
        if isinstance(reason, str) and reason:
            self.journal.record_note(Note(now, f"descarte del director: {reason}", instrument), self.mode)

    def _release_entry(self, proposal: TradeProposal, now: datetime) -> None:
        """Una ENTRADA que el director propuso (y contó en su presupuesto diario) no llegó al broker: se le devuelve
        el hueco. Los cierres (FLAT) nunca cuentan, y un director sin presupuesto no tiene ``release_entry``."""
        if proposal.direction is Direction.FLAT:
            return
        release = getattr(self.director, "release_entry", None)
        if callable(release):
            release(proposal.instrument, now)

    def _cooling_down(
        self, instrument: Instrument, proposal: TradeProposal, held: Position | None, now: datetime
    ) -> bool:
        """True si es una entrada en el mismo activo y lado que un stop reciente (``reentry_cooldown_hours``) o en un
        sentido que ya lleva ``direction_pause_stops`` stops con pérdida hoy (decisión #50)."""
        if held is None and self._direction_paused(instrument, proposal, now):
            return True
        stopped = self._state.stopped_out.get(instrument)
        if stopped is None:
            return False
        at, side = stopped
        hours = self.config.reentry_cooldown_hours
        if hours <= 0 or now - at >= timedelta(hours=hours):
            self._state.stopped_out.pop(instrument, None)
            return False
        if proposal.direction is not side or held is not None:
            return False
        self.journal.record_note(
            Note(
                now,
                f"pausa tras el stop del {at:%Y-%m-%d %H:%M}: no se vuelve a entrar {side.value} hasta "
                f"{at + timedelta(hours=hours):%Y-%m-%d %H:%M} ({proposal.reason})",
                instrument,
            ),
            self.mode,
        )
        return True

    def _direction_paused(self, instrument: Instrument, proposal: TradeProposal, now: datetime) -> bool:
        """Decisión #50: ``direction_pause_stops`` stops con pérdida en el mismo sentido el mismo día de Nueva York →
        no se abre nada más en ese sentido hasta mañana. Cuenta los stops de ``stopped_out`` (uno por activo)."""
        limit = self.config.direction_pause_stops
        if limit <= 0 or proposal.direction is Direction.FLAT:
            return False
        today = now.astimezone(_NY).date()
        hits = sorted(
            (at, i.symbol)
            for i, (at, side) in self._state.stopped_out.items()
            if side is proposal.direction and at <= now and at.astimezone(_NY).date() == today
        )
        if len(hits) < limit:
            return False
        names = ", ".join(symbol for _, symbol in hits)
        self.journal.record_note(
            Note(
                now,
                f"pausa por sentido: hoy ya saltaron {len(hits)} stops con pérdida en {proposal.direction.value} "
                f"({names}); no se abre más en ese sentido hasta mañana ({proposal.reason})",
                instrument,
            ),
            self.mode,
        )
        return True

    def _evaluate_and_submit(
        self,
        instrument: Instrument,
        proposal: TradeProposal,
        price: float,
        projected: PortfolioState,
        positions: Mapping[Instrument, Position],
        now: datetime,
        note_prefix: str = "",
    ) -> DecisionRecord:
        """Propuesta → ``risk/`` → diario → (si no es BLOCK) pendiente en disco y envío al broker."""
        verdict = self.risk.evaluate(proposal, projected, price, now)
        if verdict.proposal != proposal:
            raise RuntimeError("risk/ devolvió un veredicto de otra propuesta")
        # Al diario ANTES de enviar: si ``submit`` falla después de llegar al broker, la orden queda con su motivo.
        record = DecisionRecord(
            decided_at=now, verdict=verdict, mode=self.mode, notes=note_prefix + _notes(verdict, price)
        )
        self.journal.record(record)
        if verdict.decision is RiskDecision.BLOCK or verdict.approved_quantity <= 0:
            self._release_entry(proposal, now)
        if verdict.decision is not RiskDecision.BLOCK:
            self._state.released.pop(instrument, None)
            held = positions.get(instrument)
            self._state.pending[instrument] = PendingOrder(
                submitted_at=now,
                direction=proposal.direction,
                quantity=verdict.approved_quantity,
                price=price,
                stop_distance=proposal.stop_distance,
                stop_kind=proposal.stop_kind,
                costs=verdict.estimated_costs,
                base_quantity=held.quantity if held is not None else 0.0,
                partials=self._plan_partials(instrument, proposal.direction, verdict.approved_quantity),
            )
            # Pendiente en disco ANTES de enviarla (como el libro de IbkrBroker): si el proceso cae justo después
            # de enviar, al volver el motor sabe que la orden es suya y le pone su stop al ejecutarse, y no vuelve
            # a decidir sobre la misma vela. Si el envío falla sin llegar al broker y el broker informa de sus
            # pendientes (``ReportsPendingOrders``), ``_reconcile_pending`` la suelta en el paso siguiente; si no
            # informa, queda pendiente y se avisa cuando pase ``pending_order_timeout``.
            self._save()
            self._submit(self.broker.submit, verdict, now)
        return record

    def _submit(self, send: Callable[[RiskVerdict, datetime], None], verdict: RiskVerdict, now: datetime) -> None:
        """Envía una orden al broker. Si rechaza ESA orden (un símbolo que no reconoce, un tick inválido...) se anota
        y el paso sigue con los demás activos; ``_reconcile_pending`` la suelta en el paso siguiente.

        Antes el paso se cortaba ahí y la vela volvía a contar como nueva, así que todos los pasos morían en el mismo
        activo y los que van detrás se quedaban sin decisiones ni stops. Sin conexión sí se corta: afecta a todos y el
        paso se reintenta entero."""
        try:
            send(verdict, now)
        except BrokerConnectionError:
            raise
        except BrokerError as exc:
            note = Note(now, f"orden no enviada, el broker no la acepta: {exc}", verdict.proposal.instrument)
            self.journal.record_note(note, self.mode)

    def decide_extra(
        self,
        instrument: Instrument,
        now: datetime,
        price: float,
        reason: str,
        *,
        provisional: Callable[[Bar], Bar | None] | None = None,
    ) -> DecisionRecord | None:
        """Decisión EXTRA entre velas (S34), pedida por un disparador.

        Mismo director y mismo ``risk/`` que la de cada vela (el tope diario de S35 lo aplica ``risk/``: aquí solo se
        respeta su veredicto). ``price`` es el precio en directo; ``provisional`` construye, desde la última vela
        cerrada, una vela parcial (cierre = precio en directo) que se suma a las velas de las estrategias. No marca
        la vela como vista: la decisión normal sigue haciéndose. ``None`` si no toca decidir (kill-switch, orden en
        curso, sin propuesta...). La razón queda en el diario."""
        require_utc("now", now)
        if not (math.isfinite(price) and price > 0) or self.kill_switch.active or instrument not in self.universe:
            return None
        last_now = self._state.last_now
        if last_now is not None and now < last_now:
            return None
        if instrument in self._state.delisted or self._is_blocked_by_actions(instrument, now):
            return None
        self.reader.set_now(now)
        for other in self.other_readers:
            other.set_now(now)
        if instrument in self._state.pending or instrument in self._broker_pending():
            return None
        bars = self.reader.latest(instrument, as_of=now, count=self.config.lookback_bars)
        if not bars:
            return None
        state = self.broker.state(now)
        if _non_finite_fields(state):
            return None
        positions = {p.instrument: p for p in state.positions if p.quantity != 0}
        if self._calendar_blocks(instrument, now, positions):
            return None
        projected = self._project(state, self._state.pending)
        seen = list(bars)
        partial = provisional(bars[-1]) if provisional is not None else None
        if partial is not None and partial.instrument == instrument and partial.timestamp > bars[-1].timestamp:
            seen.append(partial)
        signals = [strategy.on_bars(instrument, seen, now) for strategy in self.strategies]
        self._check_signals(instrument, signals, now)
        relevant = [e for e in self._collect_events(now) if not e.instruments or instrument in e.instruments]
        proposal = self.director.propose(instrument, signals, relevant, projected, now)
        if proposal is None:
            return None
        if self._cooling_down(instrument, proposal, positions.get(instrument), now):
            # Mismas pausas que en la decisión de cada vela (tras un stop y por sentido, decisión #50): un salto de
            # precio justo después de un stop no debe volver a abrir lo que se acaba de cerrar.
            self._release_entry(proposal, now)
            return None
        scaled = self._calendar_scaled(proposal, positions, now)
        if scaled is None:
            self._release_entry(proposal, now)
            return None
        proposal = scaled
        self._check_proposal(instrument, proposal, now)
        return self._evaluate_and_submit(
            instrument, proposal, price, projected, positions, now, note_prefix=f"disparador: {reason}; "
        )

    def _late_reason(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> str | None:
        """Por qué la última vela llegó demasiado tarde para decidir sobre ella, o ``None`` si aún sirve.

        Con calendario (decisión #32) y una vela diaria de acciones, ETF o índices: tarde solo si la siguiente sesión
        de su mercado ya abrió. Así la vela del viernes sirve hasta la apertura del lunes (con la regla por periodos
        se perdía si el paso corría en fin de semana). En Nueva York, con sus festivos: la del jueves 24 de diciembre
        sirve hasta la apertura del lunes 28. En lo demás (cripto, forex, futuros, sin calendario, sin hora de
        apertura, velas intradía): ha pasado otro periodo entero desde su cierre.
        """
        last = bars[-1]
        if self.sessions is not None and instrument.asset_class in _SESSION_CLASSES:
            session = self.sessions.close_for(instrument)
            if session.open_time is not None and session.is_session_close(last.timestamp):
                if session.timezone == NEW_YORK:
                    opens = UsMarketCalendar().next_session(last.timestamp)[0]
                else:
                    opens = session.next_open_after(last.timestamp)
                if now >= opens:
                    return f"la siguiente sesión abrió el {opens.isoformat()}"
                return None
        spacing = usual_spacing(bars)
        if spacing > timedelta(0) and now - last.timestamp >= spacing:
            return "ya ha pasado otro periodo entero desde su cierre"
        return None

    def _record_execution_style(self, now: datetime) -> None:
        """S31: apunta en el diario el ahorro de cada orden limitada o al cierre (lo lee el informe semanal de S32)."""
        take = getattr(self.broker, "take_execution_records", None)
        if not callable(take):
            return
        for item in take():
            self.journal.record_note(Note(now, f"ejecución: {item.to_note()}", item.instrument), self.mode)

    def _record_broker_notes(self, now: datetime) -> None:
        """Lo que cuenta el broker: que el precio de una ejecución es estimado, o que está detenido y por qué."""
        take = getattr(self.broker, "take_notes", None)
        if callable(take):
            for instrument, text in take():
                self.journal.record_note(Note(now, text, instrument), self.mode)

    def _plan_partials(self, instrument: Instrument, direction: Direction, quantity: float) -> dict[str, Any] | None:
        """S38: niveles de salida parcial del plan del director para una entrada (``None`` si no hay o es un FLAT)."""
        if direction is Direction.FLAT:
            return None
        plans = getattr(self.director, "plans", None)
        plan = plans.get(instrument) if isinstance(plans, Mapping) else None
        if not isinstance(plan, TradePlan) or plan.direction is not direction:
            return None
        state = PartialState.from_plan(plan, quantity)
        return state.to_dict() if state is not None else None

    def _remember_partials(self, instrument: Instrument, pending: PendingOrder) -> None:
        """S38: al ejecutarse una entrada, guarda los niveles de salida parcial de su plan (si los hay).

        Primero los que se guardaron con la orden (sobreviven a un reinicio entre el envío y la ejecución: el 22-12 se
        perdieron así los de HII, XPEV y RBLX) y, si no hay (órdenes de versiones anteriores), el plan del director."""
        saved = pending.partials or self._plan_partials(instrument, pending.direction, pending.quantity)
        if saved is None:
            self._state.partials.pop(instrument, None)
        else:
            self._state.partials[instrument] = saved

    def _recover_partials(self, instrument: Instrument, position: Position, now: datetime) -> None:
        """S38: una posición abierta sin niveles de salida parcial (abierta por una versión anterior, o cuyo plan se
        perdió en un reinicio) los recupera desde su stop: +xR se mide desde su precio medio con la distancia del
        stop con la que se abrió, igual que el director (``portfolio.trade_plan.build_plan``). Solo con
        ``partial_exits`` encendido, un stop conocido en el mismo sentido y sin órdenes en curso."""
        params = getattr(self.director, "params", None)
        cfg = getattr(params, "partial_exits", None)
        if not isinstance(cfg, PartialExitConfig) or not cfg.enabled or not cfg.levels:
            return
        if instrument in self._state.partials or instrument in self._state.pending or position.avg_price <= 0:
            return
        stop = self._state.stops.get(instrument)
        if stop is None or not stop.stop_distance > 0 or stop.direction is Direction.FLAT:
            return
        sign = 1.0 if stop.direction is Direction.LONG else -1.0
        if position.quantity * sign <= 0:
            return
        entry = position.avg_price
        levels = tuple((entry * (1 + sign * lv.at_r * stop.stop_distance), lv.close_fraction) for lv in cfg.levels)
        state = PartialState(
            stop.direction,
            abs(position.quantity),
            levels,
            0,
            cfg.move_stop_to_breakeven,
            cfg.trail_after_first,
            entry,
        )
        self._state.partials[instrument] = state.to_dict()
        self._save()
        text = ", ".join(
            f"{f:.0%} a {price:.4g} (+{lv.at_r:g}R)" for (price, f), lv in zip(levels, cfg.levels, strict=True)
        )
        self.journal.record_note(
            Note(now, f"salidas parciales recuperadas para la posición abierta: {text}", instrument), self.mode
        )

    def _partial_exit(
        self,
        instrument: Instrument,
        now: datetime,
        position: Position | None,
        close: float,
        projected: PortfolioState,
    ) -> DecisionRecord | None:
        """S38: si el cierre cruza el siguiente nivel de salida parcial, cierra esa parte (FLAT que pasa por risk/)."""
        raw = self._state.partials.get(instrument)
        if raw is None:
            return None
        if position is None:
            del self._state.partials[instrument]
            return None
        state = PartialState.from_dict(raw)
        found = state.next_exit(close, position.quantity, quantity_step(instrument), position.avg_price)
        if found is None:
            return None
        if not isinstance(self.broker, SupportsPartialExit):
            if instrument not in self._warned_no_partial:
                self._warned_no_partial.add(instrument)
                self.journal.record_note(
                    Note(now, "salida parcial no disponible con este broker: se mantiene la posición", instrument),
                    self.mode,
                )
            return None
        quantity, level = found
        proposal = TradeProposal(
            instrument=instrument,
            created_at=now,
            direction=Direction.FLAT,
            probability=1.0,  # salida del plan, no es una apuesta
            proposed_fraction=0.0,
            stop_distance=0.0,
            contributing_signals=(),
            reason=(
                f"salida parcial {state.done + 1}/{len(state.levels)}: cierre {close:g} cruza {level:g}; "
                f"se cierran {quantity:g} de {abs(position.quantity):g}"
            ),
        )
        verdict = self.risk.evaluate(proposal, projected, close, now)
        if verdict.proposal != proposal:
            raise RuntimeError("risk/ devolvió un veredicto de otra propuesta")
        if verdict.decision is not RiskDecision.BLOCK:
            # El motor solo puede reducir lo aprobado por risk/ (que aprueba cerrar la posición entera).
            verdict = replace(verdict, approved_quantity=min(quantity, verdict.approved_quantity))
        record = DecisionRecord(decided_at=now, verdict=verdict, mode=self.mode, notes=_notes(verdict, close))
        self.journal.record(record)
        if verdict.decision is RiskDecision.BLOCK or verdict.approved_quantity <= 0:
            return record
        self._state.partials[instrument] = state.advanced().to_dict()
        self._state.pending[instrument] = PendingOrder(
            submitted_at=now,
            direction=Direction.FLAT,
            quantity=verdict.approved_quantity,
            price=close,
            stop_distance=0.0,
            costs=verdict.estimated_costs,
            base_quantity=position.quantity,
            partial=True,
        )
        # El stop del resto se fija ANTES de enviar la parcial: el broker real lo repone (más pequeño) en esa llamada.
        notes: list[str] = []
        if state.done == 0 and state.breakeven and self.broker.move_stop_to_breakeven(instrument):
            held_stop = self._state.stops.get(instrument)
            if held_stop is not None:  # el respaldo (y el nivel que enseña la app) lleva el mismo suelo que el broker
                self._state.stops[instrument] = replace(held_stop, breakeven=True)
            notes.append("stop subido a la entrada tras la primera salida parcial")
        if state.done == 0 and state.trail and self._trail_after_partial(instrument, close, position.avg_price, now):
            notes.append("tras la primera salida parcial el stop sigue al precio (nunca peor que la entrada)")
        self._save()
        self._submit(self.broker.submit_partial, verdict, now)
        for note in notes:
            self.journal.record_note(Note(now, note, instrument), self.mode)
        return record

    def _trail_after_partial(self, instrument: Instrument, close: float, avg_price: float, now: datetime) -> bool:
        """Decisión #50: tras la primera salida parcial, el stop del resto sigue al precio (suelo en la entrada). El
        respaldo del motor pasa también a trailing desde este cierre. ``False`` si el broker no tiene stop que mover."""
        if not isinstance(self.broker, SupportsTrailAfterPartial) or not self.broker.trail_stop(instrument):
            return False
        ratio = close / avg_price if avg_price > 0 else None
        if ratio is not None and isinstance(self.broker, SupportsTrailingBest):
            self.broker.note_trailing_best(instrument, ratio)  # el stop de IBKR arranca donde el respaldo
        stop = self._state.stops.get(instrument)
        if stop is not None and stop.kind is not StopKind.TRAILING:
            stop = replace(stop, kind=StopKind.TRAILING, best_ratio=ratio)
        if stop is not None:
            self._state.stops[instrument] = replace(stop, breakeven=True)
            self._tighten_trail(instrument, now)
        return True

    def _tighten_trail(self, instrument: Instrument, now: datetime) -> None:
        """Decisión #60: el trailing del resto (tras la primera parcial) se acerca al precio según gana.
        Vale también para las posiciones que ya estaban así al encenderlo. Una vez puesto no se quita: el stop
        retrocedería."""
        cfg = getattr(getattr(self.director, "params", None), "partial_exits", None)
        stop = self._state.stops.get(instrument)
        if not isinstance(cfg, PartialExitConfig) or not cfg.trail_after_first or cfg.tighten is None or stop is None:
            return
        if stop.kind is not StopKind.TRAILING or not stop.breakeven or stop.tighten is not None:
            return
        if isinstance(self.broker, SupportsTrailTighten):
            self.broker.tighten_trail(instrument, cfg.tighten)
        self._state.stops[instrument] = replace(stop, tighten=cfg.tighten)
        text = "a partir de aquí, cuanto más gane la posición, más cerca del precio irá su stop"
        self.journal.record_note(Note(now, text, instrument), self.mode)

    def _stop_proposal(
        self, instrument: Instrument, now: datetime, position: Position | None, close: float
    ) -> TradeProposal | None:
        if not self.config.enforce_stops or position is None:
            return None
        stop = self._state.stops.get(instrument)
        direction = Direction.LONG if position.quantity > 0 else Direction.SHORT
        if stop is None or stop.direction is not direction:
            if instrument not in self._warned_no_stop:
                self._warned_no_stop.add(instrument)
                self.journal.record_note(
                    Note(now, "posición abierta sin stop conocido (no la abrió este motor)", instrument), self.mode
                )
            return None
        self._tighten_trail(instrument, now)
        stop = self._state.stops[instrument]
        if not stop.hit(position.avg_price, close):
            advanced = stop.advanced(position.avg_price, close)  # trailing: el mejor cierre sube el nivel
            if advanced is not stop:
                self._state.stops[instrument] = advanced
            if advanced.best_ratio is not None and isinstance(self.broker, SupportsTrailingBest):
                self.broker.note_trailing_best(instrument, advanced.best_ratio)
            return None
        level = stop.level(position.avg_price)
        return TradeProposal(
            instrument=instrument,
            created_at=now,
            direction=Direction.FLAT,
            probability=1.0,  # salida forzada, no es una apuesta
            proposed_fraction=0.0,
            stop_distance=0.0,
            contributing_signals=(),
            reason=(
                f"stop: cierre {close:g} cruza {level:g} ({stop.kind.value}, precio medio {position.avg_price:g}, "
                f"distancia {stop.distance:.2%})"
            ),
        )

    def _check_signals(self, instrument: Instrument, signals: Sequence[Signal], now: datetime) -> None:
        for signal in signals:
            if signal.instrument != instrument:
                raise RuntimeError(f"{signal.strategy_id} votó sobre otro activo")
            if signal.generated_at > now:
                raise LookAheadError(f"{signal.strategy_id}: señal fechada en el futuro")

    def _check_proposal(self, instrument: Instrument, proposal: TradeProposal, now: datetime) -> None:
        if proposal.instrument != instrument:
            raise RuntimeError("el director propuso sobre otro activo")
        if proposal.created_at > now:
            raise LookAheadError("propuesta fechada en el futuro")

    @staticmethod
    def _project(state: PortfolioState, pending: Mapping[Instrument, PendingOrder]) -> PortfolioState:
        """Estado como si las órdenes pendientes ya se hubieran ejecutado al último cierre, con sus costes estimados.

        Solo afecta a posiciones y cash; equity, pico y pérdida diaria no cambian.
        """
        if not pending:
            return state
        positions = {p.instrument: p for p in state.positions}
        cash = state.cash
        for instrument, order in pending.items():
            current = positions.get(instrument)
            current_qty = current.quantity if current is not None else 0.0
            if order.direction is Direction.FLAT:
                cash -= order.costs
                if current is None:
                    continue
                if order.partial and current_qty != 0:
                    # S38: una salida parcial solo vende una parte. El resto sigue abierto y cuenta para el tope
                    # por sentido: antes se borraba entera y en el mismo paso entraba una posición de más (23-12).
                    sign = 1.0 if current_qty > 0 else -1.0
                    done = 0.0
                    if order.base_quantity is not None and order.base_quantity * current_qty > 0:
                        done = max(0.0, abs(order.base_quantity) - abs(current_qty))
                    sold = min(max(0.0, order.quantity - done), abs(current_qty))
                    left = current_qty - sign * sold
                    cash += sign * sold * order.price
                    if abs(left) > 1e-9:
                        positions[instrument] = replace(current, quantity=left, last_price=order.price)
                    else:
                        del positions[instrument]
                    continue
                cash += current_qty * order.price
                del positions[instrument]
                continue
            # Lo ya ejecutado (parcial, o con el Fill aún por entregar) ya está en la posición: solo el resto.
            remaining = order.remaining(current_qty)
            if order.quantity > 0:
                cash -= order.costs * remaining / order.quantity
            if remaining <= 0:
                continue
            signed = remaining if order.direction is Direction.LONG else -remaining
            new_qty = current_qty + signed
            cash -= signed * order.price
            if current is None:
                avg = order.price
            else:
                avg = (current.avg_price * current_qty + order.price * signed) / new_qty if new_qty else order.price
            positions[instrument] = Position(instrument, new_qty, avg, order.price)
        return replace(state, cash=cash, positions=tuple(positions.values()))

    def _save(self) -> None:
        self._state.kill_switch = self.kill_switch.to_dict()
        memory = getattr(self.director, "to_dict", None)
        if callable(memory):
            self._state.director = memory()
        self._state.ledger = self.ledger.to_dict()
        limit = getattr(self.risk, "entry_limit", None)
        self._state.entry_limit = limit.to_dict() if isinstance(limit, DailyEntryLimit) else {}
        if self.config.state_path is not None:
            save_state(self._state, self.config.state_path)


def _split_ratio(actions: Iterable[CorporateAction]) -> float:
    """Ratio total de los splits (1 = ninguno)."""
    return math.prod(a.value for a in actions if a.kind is ActionKind.SPLIT)


def _non_finite_fields(state: PortfolioState) -> list[str]:
    """Campos numéricos del estado que son NaN o infinitos (vacío si todo es finito)."""
    bad = [
        name
        for name in ("allocated_capital", "cash", "equity", "peak_equity", "day_start_equity")
        if not math.isfinite(getattr(state, name))
    ]
    bad += [
        f"posición {p.instrument.symbol}"
        for p in state.positions
        if not (math.isfinite(p.quantity) and math.isfinite(p.last_price))
    ]
    return bad


def _is_loss(side: Direction, avg_price: float, exit_price: float) -> bool:
    """True si salir a ``exit_price`` pierde dinero frente a la entrada (sin costes)."""
    return exit_price < avg_price if side is Direction.LONG else exit_price > avg_price


def _notes(verdict: RiskVerdict, price: float) -> str:
    """Resumen de una línea para el diario y las notificaciones."""
    p = verdict.proposal
    return (
        f"{p.instrument.symbol} {p.direction.value} → {verdict.decision.value} "
        f"{verdict.approved_quantity:g} @ ~{price:g} (p={p.probability:.2f}); {p.reason}; "
        f"riesgo: {'; '.join(verdict.reasons)}"
    )
