"""``IbkrBroker``: cumple ``core.interfaces.Broker`` contra la cuenta PAPER de IBKR (TWS/Gateway).

Mismo contrato que ``SimBroker`` (S3), con lo que cambia al ser un broker real:

- ``submit`` ENVÍA la orden (acciones/ETF a mercado DAY; cripto LMT IOC "marcable", ver config) y no devuelve
  nada. BLOCK no hace nada. FLAT cierra la posición que tiene el libro (si no hay, no hace nada). Abrir en contra
  de una posición, una orden con otra aún viva en el mismo activo o una entrada con el sistema detenido se
  ignoran con aviso en el log (el riesgo ya debería haberlas bloqueado: esto es una segunda barrera).
- ``fills(now)`` devuelve las ejecuciones de NUESTRAS órdenes desde la última llamada con ``filled_at <= now``
  (las posteriores esperan al siguiente ``fills``). El lote entregado queda en el libro hasta ``ack_fills`` (o la
  siguiente llamada): si el proceso cae antes de que el motor lo apunte, se vuelve a entregar tras reiniciar.
  ``Fill.price`` = precio
  real de IBKR (ya incluye spread y slippage reales) y ``Fill.costs`` = comisión real de IBKR; solo si no llega
  en ``commission_timeout_s`` se usa ``CostEstimator.estimate``. Así no se cuentan costes dos veces.
  ``Fill.filled_at`` = hora real de la ejecución.
- ``state(now)``: cash y posiciones del libro propio (``execution.ledger``), precios de IBKR, pico y equity de
  inicio de día UTC (último ``state`` anterior, si es de hace 4 días o menos).
  ``kill_switch_active`` = copia de ``configure`` O sistema
  detenido por descuadre, para que ``risk/`` bloquee entradas nuevas y deje cerrar.
- ``configure`` solo fija capital asignado y copia del kill-switch (no mueve cash).
- Stop en el broker (decisión #29): tras ejecutarse una entrada, el broker deja VIVA en IBKR una orden de stop GTC
  por toda la posición: ``STP`` al nivel precio medio × (1 ∓ distancia) si el stop es fijo, ``TRAIL`` (porcentaje) si
  es trailing; en cripto ``STP LMT`` (con el mismo tope de deslizamiento que las entradas) y siempre fijo. Si la
  posición cambia (ejecución parcial, ampliación), cancela la orden vieja y envía otra con la cantidad nueva. La
  ejecución del stop llega como un ``Fill`` más. Un FLAT cancela primero el stop y cierra cuando IBKR confirma la
  cancelación (si no, el stop podría abrir un corto al cerrar). El kill-switch NO cancela stops (protegen) y las
  órdenes de stop no cuentan como "orden viva" (ni en ``pending_instruments`` ni al enviar entradas).
- Lo que espera a una cancelación (cierre, salida parcial, stop nuevo) sale en la MISMA llamada: IBKR confirma en
  décimas de segundo y se le espera hasta ``entry_fill_wait_s`` (``_settle``). Si tarda más, queda guardado y sale
  en la siguiente sincronización. Una cancelación sin confirmar en un minuto, o de antes de reconectar, se repite.

- S31 · ejecución barata (``order_style``, apagado por defecto): en acciones, ETF e índices la orden puede ir
  ``LMT`` (precio conocido × (1 ∓ margen), al tick y nunca peor que ese nivel; si no se llena en
  ``timeout_minutes`` se cancela o el resto pasa a ``MKT`` según ``on_timeout``), ``MOC`` o ``LOC`` (solo con
  decisiones diarias si ``daily_only``). Cripto sigue con su LMT IOC marcable. Sin un precio de ahora mismo, a mercado.
  Cada orden de ese estilo deja al terminar un ``ExecutionRecord`` (``take_execution_records``) con su precio
  medio frente al precio conocido al enviarla; el motor lo apunta en el diario (informe semanal de S32).
- S38 · salidas parciales (``submit_partial``): cierra solo una parte. Antes se REDIMENSIONA el stop del broker:
  se cancela el stop vivo y, cuando IBKR lo confirma, en la misma sincronización salen la venta parcial y un stop
  nuevo por el resto (cantidad de la posición − lo que falta de la parcial), así la suma nunca pasa de la
  posición y no puede abrir una contraria. Si la parcial se cancela, el stop vuelve a cubrir toda la posición.
  ``move_stop_to_breakeven``: el siguiente stop que se envíe (el redimensionado) no queda peor que el precio medio
  (fijo y cripto; en un ``TRAIL`` como nivel inicial, ``trailStopPrice``): se llama ANTES de ``submit_partial``, que
  ya repone el stop. Un FLAT anula la parcial.
  ``trail_stop`` (decisión #50): ese stop redimensionado es un ``TRAIL`` con la misma distancia y nivel inicial en
  el precio medio, así sigue al precio y lo ganado no se devuelve entero (en cripto sigue fijo, con suelo).
  ``tighten_trail`` (decisión #60): según crece la ganancia ese ``TRAIL`` se repone con menos distancia, a saltos.

Seguridad: rechaza puertos y cuentas de dinero real; reconcilia posiciones al arrancar (descuadre → no arranca,
salvo ``on_startup_mismatch: adopt``) y tras cada reconexión; nunca reenvía una orden por su cuenta; las
ejecuciones se cuentan una sola vez (por ``execId``) aunque IBKR las repita al reconectar. IB Gateway solo repite las
de hoy: si la diferencia es justo lo que le faltaba a una orden nuestra que IBKR ya no tiene (un stop que saltó ayer
con el ordenador apagado), se da por ejecutada a un precio estimado y se sigue (``_settle_past_executions``). Con el
sistema detenido por un descuadre, nunca se cierra ni se protege más de lo que IBKR dice que hay.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from itertools import combinations

from core.config import load_config
from core.contracts import (
    AssetClass,
    Direction,
    Fill,
    Instrument,
    PortfolioState,
    Position,
    RiskDecision,
    RiskVerdict,
    StopKind,
)
from core.interfaces import CostEstimator
from core.stops import TrailTighten
from execution.ibkr_client import (
    BrokerConnectionError,
    BrokerError,
    ContractSpec,
    ExecutionReport,
    IbkrClient,
    LiveTradingRefusedError,
    OrderAction,
    OrderRequest,
    OrderStatus,
    SecType,
    contract_to_instrument,
    instrument_to_contract,
)
from execution.ledger import Ledger, OrderRecord, PendingFill, SplitRecord, StopSpec
from execution.order_style import LIMIT, LOC, MARKET, MOC, ExecutionRecord, OrderStyle
from execution.settings import IbkrSettings
from execution.splits import is_common, on_scale, split_ratio
from risk.quantity import QuantityRules

DAY_START_MAX_GAP = timedelta(days=4)  # el último state sirve de base del día si no es más viejo (fin de semana)

log = logging.getLogger(__name__)

_FILL_POLL_S = 0.25  # cada cuánto se mira si IBKR ya ejecutó la entrada o confirmó una cancelación
_CANCEL_RETRY = timedelta(seconds=60)  # una cancelación sin confirmar en este tiempo se da por perdida y se repite
_EXECUTIONS_LAG = timedelta(seconds=30)  # máximo que se esperan unas ejecuciones que IBKR ya da por hechas
# Decisión #60: el TRAIL se repone si toca acercarlo al menos esta parte de la distancia inicial: 10 veces como mucho.
_TRAIL_STEP = 0.05
_STOP_RETRY = timedelta(seconds=60)  # tras un stop rechazado no se manda otro antes (IBKR limita los rechazos)
_MISMATCH_MIN_AGE = timedelta(seconds=60)  # un descuadre más corto es una carrera entre avisos de IBKR
_RECONCILE_CHECKS = 3  # veces que se repasa un descuadre al conectar antes de darlo por bueno
_RECONCILE_WAIT_S = 2.0
# Tras este rato sin pasos, antes de fiarse de is_connected() se lee la conexión (``_still_connected``)
_IDLE_CHECK = timedelta(minutes=10)
_IDLE_READS = 100  # lecturas seguidas para llegar al final de lo acumulado (cada una trae entre 64 y 256 KB)
_PAST_DAYS = 7  # ejecuciones de otros días que se le piden a IBKR (es su máximo)
_SPLIT_WINDOW = timedelta(days=5)  # lo que puede tardar la fuente de precios en ajustarse (con un fin de semana)
_EXPECTED_SPLIT_WINDOW = timedelta(days=2)  # si IBKR no lo aplica en este tiempo, no era un split de la posición
_MAX_BEHIND = 3  # un activo nunca tiene más órdenes vivas a la vez: la entrada o la salida, el stop y su recambio
_PROTECTIVE_TIF = "GTC"  # el stop sobrevive a la sesión (si no, caduca cada tarde y la posición queda sin protección)

# IBKR usa Double.MAX_VALUE como "sin valor" en comisiones y precios.
_IB_UNSET = 1e300
# Fuentes de precio que no son de ahora mismo (nombres de ``ib_async_client``): no valen para poner un precio límite.
_STALE_SOURCES = frozenset({"ibkr_ultimo_cierre", "ibkr_diferido", "ibkr_diferido_congelado", "ibkr_congelado"})


class ReconciliationError(BrokerError):
    """Las posiciones del libro no cuadran con IBKR al arrancar: hace falta que una persona lo revise."""

    def __init__(self, report: ReconciliationReport) -> None:
        super().__init__(report.describe())
        self.report = report


@dataclass(frozen=True, slots=True)
class PositionMismatch:
    key: str
    instrument: Instrument
    contract: ContractSpec
    ledger_quantity: float
    broker_quantity: float
    broker_avg_cost: float


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    checked_at: datetime
    account: str
    mismatches: tuple[PositionMismatch, ...]

    @property
    def ok(self) -> bool:
        return not self.mismatches

    def describe(self) -> str:
        if self.ok:
            return f"posiciones cuadradas con IBKR ({self.account})"
        parts = [f"{m.key}: libro {m.ledger_quantity:g} vs IBKR {m.broker_quantity:g}" for m in self.mismatches]
        return f"descuadre de posiciones con IBKR ({self.account}): " + "; ".join(parts)


def _valid_number(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and abs(value) < _IB_UNSET


class IbkrBroker:
    """Broker IBKR paper. Ver el docstring del módulo."""

    def __init__(
        self,
        client: IbkrClient,
        costs: CostEstimator,
        settings: IbkrSettings | None = None,
        *,
        initial_cash: float | None = None,
        sleep: Callable[[float], None] = time.sleep,
        quantity_rules: QuantityRules | None = None,
        universe: Sequence[Instrument] = (),
        order_style: OrderStyle | None = None,
    ) -> None:
        """``order_style`` (S31): estilo de órdenes; ``None`` = todo a mercado, como siempre.
        ``universe``: los activos del motor. Una posición que se adopta de IBKR (o que ya estaba en el libro)
        toma de aquí su ``Instrument`` exacto: el contrato solo no distingue un ETF de una acción, y el motor y
        ``risk/`` buscan las posiciones por ``Instrument``."""
        self._quantity_rules = quantity_rules if quantity_rules is not None else QuantityRules.from_config()
        for asset_class in _WHOLE_UNIT_CLASSES:
            rules = [self._quantity_rules.rule_for_class(asset_class), *self._quantity_rules.symbol_rules(asset_class)]
            if any(rule.fractional for rule in rules):
                raise ValueError(
                    f"quantity.{asset_class.value} admite fracciones, pero IBKR no acepta fracciones de acción, ETF, "
                    "índice ni futuro por su API (error 10243): usa un step entero en config/risk_limits"
                )
        self._client = client
        self._costs = costs
        self._settings = settings if settings is not None else IbkrSettings.load()
        self._sleep = sleep
        self._ledger = Ledger.load(self._settings.ledger_path)
        self._universe = {self._contract(i).key: i for i in universe}
        clash = sorted({i.symbol.upper() for i in universe} & self._settings.ignore_symbols)
        if clash:
            raise ValueError(
                f"ignore_symbols {clash} están en el universo del motor: el sistema los opera, no se ignoran"
            )
        for pos in self._ledger.positions.values():
            pos.instrument = self._universe.get(pos.contract.key, pos.instrument)
        if self._ledger.cash is None:
            cash = initial_cash if initial_cash is not None else float(load_config("risk_limits")["allocated_capital"])
            if not (math.isfinite(cash) and cash > 0):
                raise ValueError("el cash inicial debe ser positivo")
            self._ledger.cash = cash
            self._save()
        self._allocated: float | None = None
        self._kill_switch = False
        self._account: str | None = None
        self._ready = False  # conectado, cuenta comprobada y posiciones reconciliadas
        self._ever_ready = False
        self._used_at: datetime | None = None  # último paso con la conexión comprobada (``_still_connected``)
        self._mismatch_strikes = 0
        self._mismatch_since: datetime | None = None
        self._now: datetime | None = None  # ``now`` de la última sincronización
        self._cancel_asked_at: dict[str, datetime] = {}
        self._waited_for: set[str] = set()  # órdenes por las que ya se esperó el máximo: no se vuelve a esperar
        self._late_since: dict[str, datetime] = {}  # orden -> desde cuándo faltan ejecuciones suyas por llegar
        self._foreign_execs: set[str] = set()
        self._unprotected: set[str] = set()  # contratos cuyo stop no acepta IBKR (ya contado en el diario)
        self._redelivered = False  # el lote sin confirmar de un proceso anterior ya se volvió a entregar
        self.last_reconciliation: ReconciliationReport | None = None
        self._price_sources: dict[Instrument, str] = {}
        self._style = order_style if order_style is not None else OrderStyle()
        self._exec_records: list[ExecutionRecord] = []
        self._notes: list[tuple[Instrument | None, str]] = []

    # --- Broker -------------------------------------------------------------------------------------------

    def configure(self, *, allocated_capital: float, kill_switch_active: bool) -> None:
        if not (math.isfinite(allocated_capital) and allocated_capital > 0):
            raise ValueError("allocated_capital debe ser positivo")
        self._allocated = allocated_capital
        self._kill_switch = kill_switch_active
        if kill_switch_active and self._ready and self._client.is_connected():
            for order in list(self._ledger.orders.values()):
                if not order.status.is_terminal and not order.is_exit and not order.protective:
                    self._request_cancel(order, "kill-switch activo")
            self._save()

    def submit(self, verdict: RiskVerdict, now: datetime) -> None:
        _require_utc(now)
        if verdict.decision is RiskDecision.BLOCK:
            return
        proposal = verdict.proposal
        instrument = proposal.instrument
        direction = proposal.direction
        contract = self._contract(instrument)
        self._ensure_ready(now)
        self._sync(now)
        if direction is not Direction.FLAT:
            if self._ledger.halted_reason is not None:
                log.error(
                    "orden ignorada (%s %s): sistema detenido: %s",
                    direction,
                    instrument.symbol,
                    self._ledger.halted_reason,
                )
                return
            if self._kill_switch:
                log.error("orden ignorada (%s %s): kill-switch activo", direction, instrument.symbol)
                return
        live = self._live_orders(contract.key, with_protective=direction is Direction.FLAT)
        if direction is Direction.FLAT:
            if self._ledger.pending_partials.pop(contract.key, None) is not None:
                log.warning("FLAT %s: anula la salida parcial que esperaba a redimensionar el stop", instrument.symbol)
                self._save()
            if contract.key in self._ledger.pending_flats or any(o.is_exit and not o.partial for o in live):
                log.warning("FLAT %s ignorado: ya hay un cierre en curso", instrument.symbol)
                return
            if live or self._lagging(contract.key, now):
                # Un FLAT nunca se descarta: anula las entradas vivas (y el stop del broker) y cierra cuando IBKR
                # confirme la cancelación (lo que se haya ejecutado entretanto también se cierra).
                self._ledger.pending_flats[contract.key] = instrument
                for order in live:
                    self._request_cancel(order, "anulada por un FLAT")
                self._save()
                log.warning("FLAT %s: anulando %d orden(es) viva(s) antes de cerrar", instrument.symbol, len(live))
                self._finish_now(contract.key, now)
                return
            try:
                self._send_close(instrument, contract, now, verdict.approved_quantity)
            except BrokerConnectionError:
                raise
            except BrokerError as exc:  # un FLAT nunca se descarta: se reintenta en cada sincronización
                self._ledger.pending_flats[contract.key] = instrument
                self._save()
                log.error("cierre de %s no enviado; se reintenta en la siguiente sincronización: %s", contract.key, exc)
            return

        if live or contract.key in self._ledger.pending_flats or contract.key in self._ledger.pending_partials:
            log.warning("orden ignorada (%s %s): ya hay una orden viva en el activo", direction, instrument.symbol)
            return
        tol = self._settings.quantity_tolerance
        held = self._position_qty(contract)
        if (direction is Direction.LONG and held < -tol) or (direction is Direction.SHORT and held > tol):
            log.error(
                "orden ignorada (%s %s): abre en contra de una posición de %g; primero FLAT",
                direction,
                instrument.symbol,
                held,
            )
            return
        if direction is Direction.SHORT and contract.sec_type is SecType.CRYPTO:
            # S29: con cortos permitidos (decisión #37) el director puede proponer un corto en cripto, pero IBKR
            # (Paxos) no presta cripto: la orden se rechazaría. Se descarta aquí, con motivo, sin llegar a IBKR.
            log.error("orden ignorada (SHORT %s): IBKR no permite cortos en cripto", instrument.symbol)
            return
        action = OrderAction.BUY if direction is Direction.LONG else OrderAction.SELL
        quantity = verdict.approved_quantity
        _check_quantity(instrument, quantity, self._quantity_rules)
        stop = None
        if self._settings.protective_stops:
            stop = StopSpec(proposal.stop_distance, proposal.stop_kind is StopKind.TRAILING)
        self._send(instrument, contract, action, quantity, now, is_exit=False, stop=stop)
        if stop is not None:
            # Solo si la entrada salió: el stop que llevará la posición cuando se ejecute (decisión #29). Si la
            # conexión cae al enviarla, lo recupera ``_ingest`` de la propia orden.
            self._ledger.stop_specs[contract.key] = stop
            self._save()
            self._protect_new_entry(contract.key, now)

    def submit_partial(self, verdict: RiskVerdict, now: datetime) -> None:
        """S38: cierra ``approved_quantity`` de la posición (FLAT) y redimensiona el stop del broker al resto.

        El stop del resto se repone aquí mismo: si debe quedar en la entrada o seguir al precio, hay que llamar ANTES a
        ``move_stop_to_breakeven`` / ``trail_stop``. Se descarta (con aviso) si hay otra orden viva o un cierre en curso
        en el activo, o si la cantidad no deja nada abierto (para cerrar todo está el FLAT normal)."""
        _require_utc(now)
        proposal = verdict.proposal
        if proposal.direction is not Direction.FLAT or not verdict.approved_quantity > 0:
            raise ValueError("submit_partial: hace falta un FLAT con cantidad positiva")
        if verdict.decision is RiskDecision.BLOCK:
            return
        instrument = proposal.instrument
        contract = self._contract(instrument)
        self._ensure_ready(now)
        self._sync(now)
        key = contract.key
        if key in self._ledger.pending_flats or key in self._ledger.pending_partials or self._live_orders(key):
            log.warning("salida parcial de %s ignorada: ya hay una orden o un cierre en curso", instrument.symbol)
            return
        tol = self._settings.quantity_tolerance
        held = self._position_qty(contract)
        quantity = verdict.approved_quantity
        if quantity >= abs(held) - tol:
            log.warning(
                "salida parcial de %s ignorada: %g no deja nada abierto (posición %g)",
                instrument.symbol,
                quantity,
                held,
            )
            return
        _check_quantity(instrument, quantity, self._quantity_rules)
        stops = [o for o in self._live_orders(key, with_protective=True) if o.protective]
        if stops or self._lagging(key, now):
            # Primero se quita el stop de toda la posición; la parcial y el stop del resto salen al confirmarse.
            self._ledger.pending_partials[key] = (instrument, quantity)
            for order in stops:
                self._request_cancel(order, "salida parcial: se redimensiona el stop")
            self._save()
            self._finish_now(key, now)
            return
        self._send_partial(instrument, contract, quantity, held, now)

    def move_stop_to_breakeven(self, instrument: Instrument) -> bool:
        """S38: el próximo stop del broker de esta posición no queda peor que su precio medio (el vivo no se toca: se
        llama justo antes de ``submit_partial``, que lo repone). ``False`` si la posición no tiene stop del broker."""
        contract = self._contract(instrument)
        spec = self._ledger.stop_specs.get(contract.key)
        position = self._ledger.positions.get(contract.key)
        if spec is None or position is None or abs(position.quantity) <= self._settings.quantity_tolerance:
            return False
        self._ledger.stop_specs[contract.key] = replace(spec, breakeven=True)
        self._save()
        return True

    def trail_stop(self, instrument: Instrument) -> bool:
        """Decisión #50: el próximo stop del broker de esta posición (el redimensionado tras la salida parcial) es un
        ``TRAIL`` con la misma distancia, que arranca en el mejor nivel ya alcanzado y nunca peor que el precio
        medio. En cripto sigue fijo (con suelo).
        ``False`` si la posición no tiene stop del broker."""
        contract = self._contract(instrument)
        spec = self._ledger.stop_specs.get(contract.key)
        position = self._ledger.positions.get(contract.key)
        if spec is None or position is None or abs(position.quantity) <= self._settings.quantity_tolerance:
            return False
        self._ledger.stop_specs[contract.key] = replace(spec, trailing=True, breakeven=True)
        self._advance_trailing(contract.key, position.last_price)
        self._save()
        return True

    def tighten_trail(self, instrument: Instrument, tighten: TrailTighten) -> None:
        """Decisión #60: desde ahora el trailing de esta posición se acerca al precio según gana. ``_manage_protective``
        repone el ``TRAIL`` vivo cuando la distancia ha bajado lo bastante (``_TRAIL_STEP``)."""
        key = self._contract(instrument).key
        spec = self._ledger.stop_specs.get(key)
        if spec is not None and spec.trailing and spec.tighten is None:
            self._ledger.stop_specs[key] = replace(spec, tighten=tighten)
            self._save()

    def _advance_trailing(self, key: str, price: float) -> None:
        """Apunta el mejor precio visto de un stop trailing, para que al reponerlo no retroceda."""
        spec = self._ledger.stop_specs.get(key)
        pos = self._ledger.positions.get(key)
        if spec is None or pos is None or abs(pos.quantity) <= self._settings.quantity_tolerance or pos.avg_price <= 0:
            return
        self._ledger.stop_specs[key] = spec.advanced(price / pos.avg_price, long=pos.quantity > 0)

    def note_trailing_best(self, instrument: Instrument, best_ratio: float) -> None:
        """Mejor cierre / precio medio que guarda el motor: si mejora lo que tiene el libro (p. ej. una posición de
        antes de que lo apuntara), el stop que se reponga arranca en ese nivel. No toca la orden viva."""
        key = self._contract(instrument).key
        position = self._ledger.positions.get(key)
        if position is None or not (_valid_number(best_ratio) and best_ratio > 0):
            return
        before = self._ledger.stop_specs.get(key)
        self._advance_trailing(key, best_ratio * position.avg_price)
        if self._ledger.stop_specs.get(key) != before:
            self._save()

    def take_execution_records(self) -> list[ExecutionRecord]:
        """S31: registros de ahorro de las órdenes limitadas o al cierre ya terminadas, desde la última llamada."""
        out, self._exec_records = self._exec_records, []
        return out

    def take_notes(self) -> list[tuple[Instrument | None, str]]:
        """Lo que hay que contar en el diario desde la última llamada: ejecuciones con el precio estimado y que el
        sistema está detenido."""
        out, self._notes = self._notes, []
        return out

    def _send_partial(
        self, instrument: Instrument, contract: ContractSpec, quantity: float, held: float, now: datetime
    ) -> None:
        action = OrderAction.SELL if held > 0 else OrderAction.BUY
        self._send(instrument, contract, action, quantity, now, is_exit=True, partial=True)

    def _send_close(
        self, instrument: Instrument, contract: ContractSpec, now: datetime, approved: float | None
    ) -> None:
        """Envía la orden que cierra toda la posición del libro (si la hay)."""
        tol = self._settings.quantity_tolerance
        held = self._position_qty(contract)
        if abs(held) <= tol:
            log.info("FLAT %s: nada que cerrar", instrument.symbol)
            return
        quantity = abs(held)
        if approved is not None and abs(quantity - approved) > tol:
            log.warning(
                "FLAT %s: el riesgo aprobó %g pero el libro tiene %g; se cierra lo del libro",
                instrument.symbol,
                approved,
                quantity,
            )
        action = OrderAction.SELL if held > 0 else OrderAction.BUY
        self._send(instrument, contract, action, quantity, now, is_exit=True)

    def _send(
        self,
        instrument: Instrument,
        contract: ContractSpec,
        action: OrderAction,
        quantity: float,
        now: datetime,
        *,
        is_exit: bool,
        partial: bool = False,
        market: bool = False,
        stop: StopSpec | None = None,
    ) -> None:
        """``market``: a mercado aunque haya estilo (el resto de una limitada caducada con ``on_timeout: market``).
        ``stop``: en una entrada, el que debe llevar la posición."""
        style, ref_price = (MARKET, None) if market else self._plan_style(instrument, contract, is_exit)
        request = self._build_request(instrument, contract, action, quantity, style, ref_price)
        expires = now + timedelta(minutes=self._style.limit.timeout_minutes) if style == LIMIT else None
        record = OrderRecord(
            order_ref=request.order_ref,
            instrument=instrument,
            contract=contract,
            action=action,
            quantity=quantity,
            submitted_at=now,
            is_exit=is_exit,
            partial=partial,
            style=style,
            ref_price=ref_price,
            expires_at=expires,
            stop=stop,
        )
        # Se guarda ANTES de enviar: si el proceso cae a mitad, al volver se busca por order_ref en IBKR.
        self._ledger.orders[record.order_ref] = record
        self._save()
        try:
            order_id = self._client.place_order(request)
        except Exception as exc:
            if self._client.is_connected():
                record.status = OrderStatus.REJECTED
                record.message = f"no enviada: {exc}"
                self._save()
                raise BrokerError(f"IBKR no aceptó la orden {record.order_ref}: {exc}") from exc
            self._ready = False  # estado desconocido: se resuelve al reconectar (por order_ref)
            self._save()
            raise BrokerConnectionError(f"conexión perdida al enviar {record.order_ref}") from exc
        record.order_id = order_id
        record.status = OrderStatus.SUBMITTED
        self._save()
        log.info(
            "orden %s enviada: %s %g %s (%s)",
            record.order_ref,
            action.value,
            quantity,
            instrument.symbol,
            request.order_type,
        )

    def _live_orders(self, key: str, *, with_protective: bool = False) -> list[OrderRecord]:
        """Órdenes vivas del contrato. Las de stop solo cuentan si se piden (las usa el FLAT, que debe esperar a
        cancelarlas): para el resto del broker un stop vivo no es una "orden en curso"."""
        return [
            o
            for o in self._ledger.orders.values()
            if o.contract.key == key and not o.status.is_terminal and (with_protective or not o.protective)
        ]

    def _request_cancel(self, order: OrderRecord, why: str) -> None:
        if order.cancel_requested:
            return
        try:
            self._client.cancel_order(order.order_ref)
        except BrokerConnectionError:
            raise
        except Exception as exc:  # p. ej. ya ejecutada: IBKR confirmará el estado real en el siguiente sync
            log.warning("no se pudo cancelar %s: %s", order.order_ref, exc)
            return
        order.cancel_requested = True
        self._waited_for.discard(order.order_ref)
        if self._now is not None:
            self._cancel_asked_at[order.order_ref] = self._now
        log.warning("cancelación pedida para %s (%s)", order.order_ref, why)

    def _repeat_lost_cancellations(self, now: datetime) -> None:
        """Una cancelación que IBKR no confirma en un minuto se da por perdida: quien la necesitaba la repite."""
        for order in self._ledger.orders.values():
            asked = self._cancel_asked_at.get(order.order_ref)
            if order.status.is_terminal or not order.cancel_requested or asked is None:
                continue
            if now - asked >= _CANCEL_RETRY:
                log.warning("%s sigue viva: se vuelve a pedir su cancelación", order.order_ref)
                order.cancel_requested = False
                del self._cancel_asked_at[order.order_ref]

    def _lagging(self, key: str, now: datetime) -> bool:
        """IBKR ya da por ejecutada (entera o en parte) una orden del activo y sus ejecuciones aún no han llegado: la
        posición del libro está a punto de cambiar y cerrar o proteger con la de ahora sería de más."""
        late = [o for o in self._ledger.orders.values() if o.contract.key == key and self._late(o, now)]
        return bool(late)

    def _late(self, order: OrderRecord, now: datetime) -> bool:
        """¿Hay ejecuciones de la orden de camino? No se esperan más de ``_EXECUTIONS_LAG`` (si no llegan nunca, lo
        detecta la reconciliación). El plazo es de cada orden: una a la que ya no le va a llegar el detalle no puede
        dejar sin espera a las siguientes."""
        if order.settled or order.filled <= order.executed + self._settings.quantity_tolerance:
            self._late_since.pop(order.order_ref, None)
            return False
        return now - self._late_since.setdefault(order.order_ref, now) < _EXECUTIONS_LAG

    def _owed(self) -> frozenset[str]:
        """Órdenes de las que IBKR debe algo: confirmar su cancelación o mandar ejecuciones que ya da por hechas."""
        tol = self._settings.quantity_tolerance
        return frozenset(
            o.order_ref
            for o in self._ledger.orders.values()
            if (not o.status.is_terminal and o.cancel_requested) or (not o.settled and o.filled > o.executed + tol)
        ).difference(self._waited_for)

    def _settle(self, now: datetime) -> None:
        """Espera (hasta ``entry_fill_wait_s``) a que IBKR confirme lo recién cancelado y remata lo que depende de ello.

        Antes el cierre, la salida parcial o el stop nuevo salían en la siguiente sincronización, que suele ser la del
        paso siguiente: la posición pasaba unos minutos sin stop en IBKR y sin cerrar (23-12, parcial de DIS). Si
        IBKR tarda más, salen entonces como antes, y no se vuelve a esperar por esas órdenes."""
        wait, waited = self._settings.entry_fill_wait_s, 0.0
        while wait > 0 and (owed := self._owed()):
            self._read_ibkr(now)
            if self._owed() != owed:
                self._act(now)
                continue
            if waited >= wait:
                self._waited_for |= owed
                return
            self._sleep(_FILL_POLL_S)
            waited += _FILL_POLL_S

    def _finish_now(self, key: str, now: datetime) -> None:
        """Remata en esta misma llamada lo que acaba de quedar a la espera de una cancelación. Nunca lanza: está en el
        libro y, si algo falla, sale en la siguiente sincronización."""
        try:
            self._settle(now)
        except BrokerError as exc:
            log.warning("%s: queda pendiente para la siguiente sincronización (%s)", key, exc)

    def _process_cancellations(self, now: datetime) -> None:
        """Kill-switch o sistema detenido → anula entradas vivas. FLAT pendientes → reintenta anular lo vivo y
        se envían cuando no queda nada vivo."""
        if self._kill_switch or self._ledger.halted_reason is not None:
            why = "kill-switch activo" if self._kill_switch else "sistema detenido"
            for order in list(self._ledger.orders.values()):
                if not order.status.is_terminal and not order.is_exit and not order.protective:
                    self._request_cancel(order, why)
        for key, instrument in list(self._ledger.pending_flats.items()):
            live = self._live_orders(key, with_protective=True)
            if any(o.is_exit and not o.partial for o in live):  # el cierre ya está en IBKR (enviado antes de un corte)
                del self._ledger.pending_flats[key]
                self._save()
                continue
            if live:
                for order in live:  # reintenta si la petición anterior falló (no repite si ya se pidió)
                    self._request_cancel(order, "anulada por un FLAT")
                continue
            if self._lagging(key, now):
                continue
            # El FLAT sigue pendiente hasta que el cierre se envía de verdad: "un FLAT nunca se descarta".
            try:
                self._send_close(instrument, self._contract(instrument), now, None)
            except BrokerConnectionError:
                raise  # sigue pendiente: al reconectar, la orden se marca perdida y se vuelve a intentar
            except BrokerError as exc:
                log.error("cierre de %s no enviado; se reintenta en la siguiente sincronización: %s", key, exc)
                continue
            del self._ledger.pending_flats[key]
            self._save()
        self._process_pending_partials(now)

    def _process_pending_partials(self, now: datetime) -> None:
        """S38: cuando IBKR confirma la cancelación del stop, sale la venta parcial (y luego el stop del resto)."""
        tol = self._settings.quantity_tolerance
        for key, (instrument, quantity) in list(self._ledger.pending_partials.items()):
            alive = self._live_orders(key, with_protective=True)
            if alive:
                for order in alive:
                    if order.protective:  # reintenta si la petición anterior falló
                        self._request_cancel(order, "salida parcial: se redimensiona el stop")
                continue
            if self._lagging(key, now):
                continue
            contract = self._contract(instrument)
            held = self._position_qty(contract)
            del self._ledger.pending_partials[key]
            if quantity >= abs(held) - tol:
                log.warning("salida parcial de %s anulada: la posición ya no da para ella (%g)", key, held)
                self._save()
                continue
            try:
                self._send_partial(instrument, contract, quantity, held, now)
            except BrokerConnectionError:
                # No vuelve a la espera: la orden pudo llegar a IBKR y mandarla otra vez vendería el doble. Al
                # reconectar se busca por su ``order_ref``; si IBKR no la conoce, el motor repite la salida parcial.
                raise
            except BrokerError as exc:
                log.error("salida parcial de %s no enviada: %s", key, exc)
            self._save()

    def fills(self, now: datetime) -> list[Fill]:
        _require_utc(now)
        self._ensure_ready(now)
        self._sync(now)
        # Solo las ejecuciones con hora <= ``now``: ``_sync`` lee de IBKR todo lo ocurrido hasta este instante real,
        # que ya es posterior a ``now`` (una orden puede ejecutarse mientras corre el paso, o el reloj del servidor
        # ir unos milisegundos por delante). El motor rechaza un Fill futuro con LookAheadError y, si ya se hubiera
        # sacado del outbox, se perdería para siempre (sin diario y sin stop). Las demás esperan al siguiente paso.
        ready = sorted((f for f in self._ledger.outbox if f.filled_at <= now), key=lambda f: f.filled_at)
        self._ledger.outbox = [f for f in self._ledger.outbox if f.filled_at > now]
        if not self._redelivered:
            # Primera llamada de este proceso: el lote que el anterior entregó y no llegó a confirmar se repite.
            # Después, cada llamada confirma la anterior.
            self._redelivered = True
            ready = sorted([*self._ledger.inflight, *ready], key=lambda f: f.filled_at)
        self._ledger.inflight = list(ready)
        if ready:
            self._ledger.batch += 1
        self._save()
        return ready

    @property
    def fills_batch(self) -> int:
        """Número del último lote (con ejecuciones) que entregó ``fills``."""
        return self._ledger.batch

    def ack_fills(self, batch: int | None = None) -> None:
        """El motor ya apuntó (y guardó) el último lote de ``fills``: no hace falta repetirlo tras un reinicio.

        ``batch``: solo si es ese lote. Al arrancar, el motor confirma así el último que apuntó: comparar las
        ejecuciones no vale, porque IBKR reparte una orden en trozos idénticos (mismo segundo, cantidad y precio)."""
        if self._ledger.inflight and batch in (None, self._ledger.batch):
            self._ledger.inflight = []
            self._save()

    def state(self, now: datetime) -> PortfolioState:
        _require_utc(now)
        if self._allocated is None:
            raise RuntimeError("falta configure(allocated_capital=..., kill_switch_active=...)")
        self._ensure_ready(now)
        self._sync(now)
        self._runtime_reconcile(now)

        ledger = self._ledger
        assert ledger.cash is not None
        positions: list[Position] = []
        for pos in ledger.positions.values():
            price = self._client.market_price(pos.contract)
            if price is not None and _valid_number(price) and price > 0:
                price = self._same_scale(pos.contract.key, price, pos.last_price, now)
                pos.last_price = price
                self._advance_trailing(pos.contract.key, price)
                self._price_sources[pos.instrument] = self._client.price_source(pos.contract) or "ibkr"
            else:
                self._price_sources[pos.instrument] = "ultimo_conocido"  # se mantiene el último precio del libro
            positions.append(Position(pos.instrument, pos.quantity, pos.avg_price, pos.last_price))
        equity = ledger.cash + sum(p.quantity * p.last_price for p in positions)
        day = now.astimezone(UTC).date().isoformat()
        if ledger.day != day or ledger.day_start_equity is None:
            # Base del día = equity del último state anterior (con un solo state diario, usar el primero del día
            # dejaría la pérdida diaria siempre en 0), salvo que sea de hace más de DAY_START_MAX_GAP (parada larga:
            # esa pérdida no es de hoy). Sin state anterior reciente: la de ahora.
            last_at = ledger.last_state_at
            recent = last_at is not None and now - last_at <= DAY_START_MAX_GAP
            ledger.day = day
            ledger.day_start_equity = ledger.last_equity if recent and ledger.last_equity is not None else equity
            ledger.forget_old_orders(now)
        ledger.last_equity = equity
        ledger.peak_equity = equity if ledger.peak_equity is None else max(ledger.peak_equity, equity)
        ledger.last_state_at = now
        self._save()
        return PortfolioState(
            as_of=now,
            allocated_capital=self._allocated,
            cash=ledger.cash,
            equity=equity,
            peak_equity=ledger.peak_equity,
            day_start_equity=ledger.day_start_equity,
            positions=tuple(positions),
            kill_switch_active=self._kill_switch or self._ledger.halted_reason is not None,
        )

    # --- Extras para el motor y la app ---------------------------------------------------------------------

    @property
    def price_sources(self) -> dict[Instrument, str]:
        """Fuente del precio con el que se valoró cada posición en el último ``state`` (``coinbase``,
        ``ibkr_vivo``, ``ibkr_diferido``, ``ibkr_ultimo_cierre``...). El motor la apunta en el diario."""
        return dict(self._price_sources)

    @property
    def halted_reason(self) -> str | None:
        """Motivo por el que el broker no abre posiciones nuevas (descuadre o corrección), o None.

        Se guarda en el libro: un reinicio NO lo borra; solo una persona, con ``adopt_broker_positions`` o arrancando
        con ``--adoptar-posiciones``."""
        return self._ledger.halted_reason

    @property
    def account(self) -> str | None:
        return self._account

    def open_orders(self) -> list[OrderRecord]:
        """Órdenes vivas de entrada y cierre (los stops del broker van aparte, en ``protective_orders``)."""
        return [o for o in self._ledger.orders.values() if not o.status.is_terminal and not o.protective]

    def protective_orders(self) -> list[OrderRecord]:
        """Stops vivos en IBKR (decisión #29), uno por posición protegida."""
        return [o for o in self._ledger.orders.values() if not o.status.is_terminal and o.protective]

    def pending_instruments(self) -> frozenset[Instrument]:
        """Activos con alguna orden viva en IBKR o con una ejecución que ``fills`` aún no ha entregado (que IBKR ya da
        por hecha pero no ha mandado, esperando su comisión, o con hora posterior al ``now`` del último paso). Una
        cancelada o rechazada sin ejecuciones deja de contar: así el motor sabe que no llegará su ``Fill`` y puede
        volver a decidir sobre el activo; y mientras quede un ``Fill`` por llegar, no da la orden por perdida."""
        undelivered = [f.instrument for f in self._ledger.outbox]
        tol = self._settings.quantity_tolerance
        owed = {o.contract.key: o.instrument for o in self._ledger.orders.values() if o.filled > o.executed + tol}
        undelivered += [i for key, i in owed.items() if self._now is not None and self._lagging(key, self._now)]
        undelivered += [p.instrument for p in self._ledger.awaiting_commission.values()]
        undelivered += list(self._ledger.pending_flats.values())  # FLAT esperando a que se anulen las entradas
        undelivered += [i for i, _ in self._ledger.pending_partials.values()]  # parcial esperando al stop
        return frozenset([*(o.instrument for o in self.open_orders()), *undelivered])

    def connect(self, now: datetime) -> None:
        """Conecta, comprueba que la cuenta es paper y reconcilia. Lo hacen solas las demás llamadas."""
        _require_utc(now)
        self._ensure_ready(now)

    def disconnect(self) -> None:
        self._ready = False
        if self._client.is_connected():
            self._client.disconnect()

    def reconcile(self, now: datetime) -> ReconciliationReport:
        """Compara posiciones del libro con IBKR (no cambia nada)."""
        _require_utc(now)
        self._ensure_ready(now)
        self._sync(now)
        return self._reconcile(now)

    def adopt_broker_positions(self, now: datetime, note: str) -> ReconciliationReport:
        """Decisión HUMANA tras revisar un descuadre: el libro toma las posiciones de IBKR y se reanuda.

        El cash absorbe la diferencia al coste medio de IBKR; queda anotado en el libro con ``note``.
        """
        _require_utc(now)
        if not note.strip():
            raise ValueError("explica por qué se adoptan las posiciones de IBKR")
        if not self._client.is_connected():
            self._connect_with_retries()
            self._check_account()
            self._client.refresh()
        self._sync(now)
        report = self._reconcile(now)
        self._adopt(report, note)
        self._resume()
        self._ready = True
        self._ever_ready = True
        return report

    # --- Conexión -----------------------------------------------------------------------------------------

    def _still_connected(self, now: datetime) -> bool:
        """Tras un rato sin pasos, lee lo que IB Gateway haya mandado y dice si la conexión sigue viva.

        Con la bolsa cerrada nadie lee la conexión: si IB Gateway se reinicia (lo hace cada día a su hora), su cierre se
        queda sin leer e ``is_connected()`` sigue diciendo que sí. El 29-12, el primer paso de la sesión falló por eso
        al pedir algo («Socket disconnect») y no reconectó hasta el siguiente. Leyendo antes, el cierre se nota y se
        reconecta aquí, con la comprobación completa. Si la lectura misma falla, también se da la conexión por rota.
        El cierre va detrás de todo lo que mandó mientras tanto (los valores de la cuenta, cada pocos minutos) y cada
        lectura trae solo una parte: medido con ib_async, 1 basta para 100 KB y 3 MB necesitan 5. Con la conexión viva,
        las ``_IDLE_READS`` tardan unos milisegundos.
        """
        idle = self._used_at is None or now - self._used_at >= _IDLE_CHECK
        self._used_at = now
        if not idle:
            return True
        try:
            for _ in range(_IDLE_READS):
                self._client.pump()
                if not self._client.is_connected():
                    return False
        except (OSError, BrokerConnectionError) as exc:  # ConnectionError es un OSError
            log.warning("conexión con IBKR rota al leerla tras un rato sin pasos (%s)", exc)
            self._client.disconnect()
            return False
        return True

    def _ensure_ready(self, now: datetime) -> None:
        if self._ready and self._client.is_connected() and self._still_connected(now):
            return
        if self._ready:
            log.warning("conexión con IBKR perdida; reconectando")
        self._ready = False
        if not self._client.is_connected():
            self._connect_with_retries()
        self._check_account()
        self._client.refresh()
        self._sync(now)
        self._mark_lost_orders()
        for order in self._ledger.orders.values():
            if not order.status.is_terminal:  # la petición pudo perderse con la conexión: si aún hace falta, se repite
                order.cancel_requested = False
        self._cancel_asked_at.clear()
        self._waited_for.clear()
        report = self._reconcile(now)
        for _ in range(_RECONCILE_CHECKS):
            if report.ok:
                break
            # Una orden que se ejecuta justo al conectar puede mover la posición antes de que llegue su ejecución.
            self._sleep(_RECONCILE_WAIT_S)
            self._client.refresh()
            self._sync(now)
            report = self._reconcile(now)
        if not report.ok:
            report = self._settle_past_executions(now)
        if not self._ever_ready and self._settings.on_startup_mismatch == "adopt":
            # Quien arranca así (``--adoptar-posiciones``) da por buenas las de IBKR: también reanuda lo detenido.
            self._adopt(report, "adopción automática al arrancar (on_startup_mismatch: adopt)")
            self._resume()
        elif report.ok:
            log.info("%s", report.describe())
        elif self._ever_ready:
            self._halt(report.describe() + " (tras reconectar)")
        else:
            log.error("%s", report.describe())
            raise ReconciliationError(report)
        if not self._ever_ready and self._ledger.halted_reason is not None:
            self._note_halted()  # sigue detenido desde la vez anterior: que no se olvide
        self._ready = True
        self._ever_ready = True
        self._used_at = now
        self._save()

    def _connect_with_retries(self) -> None:
        s = self._settings
        last: Exception | None = None
        for attempt in range(s.reconnect_attempts):
            try:
                self._client.connect(s.host, s.port, s.client_id, s.connect_timeout_s)
            except Exception as exc:
                last = exc
                log.warning("conexión con IBKR fallida (intento %d/%d): %s", attempt + 1, s.reconnect_attempts, exc)
                if attempt + 1 < s.reconnect_attempts:
                    self._sleep(s.reconnect_backoff_s * 2**attempt)
                continue
            if self._client.is_connected():
                return
        raise BrokerConnectionError(f"sin conexión con IBKR en {s.host}:{s.port}: {last}")

    def _check_account(self) -> None:
        accounts = self._client.managed_accounts()
        wanted = self._settings.account
        if wanted:
            if wanted not in accounts:
                self.disconnect()
                raise BrokerError(f"la sesión de IBKR no gestiona la cuenta {wanted} (gestiona {accounts})")
            account = wanted
        elif len(accounts) == 1:
            account = accounts[0]
        else:
            self.disconnect()
            raise BrokerError(f"la sesión gestiona {len(accounts)} cuentas ({accounts}): fija IBKR_ACCOUNT")
        if self._settings.real_money:  # S33: solo la cuenta real fijada, y nunca una paper por error
            if account != self._settings.account or account.startswith(self._settings.paper_account_prefixes):
                self.disconnect()
                raise LiveTradingRefusedError(f"modo real: la cuenta {account} no es la real configurada")
        elif not account.startswith(self._settings.paper_account_prefixes):
            self.disconnect()
            raise LiveTradingRefusedError(f"la cuenta {account} no es paper: S4 solo opera en paper")
        if self._ledger.account is None:
            self._ledger.account = account
        elif self._ledger.account != account:
            self.disconnect()
            raise BrokerError(f"el libro es de la cuenta {self._ledger.account}, no de {account}")
        self._account = account

    # --- Sincronización -----------------------------------------------------------------------------------

    def _sync(self, now: datetime) -> None:
        """Pone al día el libro con IBKR y, si se puede operar, actúa en consecuencia. Idempotente."""
        self._read_ibkr(now)
        self._detect_splits(now)
        if self._ready:
            self._act(now)
            self._settle(now)
        self._collect_execution_records(now)

    def _act(self, now: datetime) -> None:
        """Lo que el libro pide a IBKR ahora: cancelaciones, cierres y salidas parciales en espera, y los stops."""
        self._repeat_lost_cancellations(now)
        self._expire_limits(now)
        self._process_cancellations(now)
        if self._settings.protective_stops:
            self._manage_protective(now)

    def _read_ibkr(self, now: datetime) -> None:
        """Procesa estados de orden, ejecuciones nuevas y comisiones."""
        self._now = now
        self._client.pump()
        prefix = self._settings.order_ref_prefix + "-"
        updates = {u.order_ref: u for u in self._client.order_updates() if u.order_ref.startswith(prefix)}
        for record in self._ledger.orders.values():
            update = updates.get(record.order_ref)
            if update is None:
                continue
            record.order_id = update.order_id
            # Nunca baja: al reconectar, IBKR devuelve las órdenes terminadas sin decir cuánto se ejecutó (0).
            record.filled = max(record.filled, update.filled)
            # Solo FILLED y CANCELLED son definitivos. REJECTED (un "Inactive" de IBKR o un envío que falló aquí) y
            # LOST pueden reabrirse si IBKR informa luego de que la orden está viva: tratarla como muerta dejaría
            # enviar otra entrada en el mismo activo.
            if record.status in (OrderStatus.FILLED, OrderStatus.CANCELLED) or update.status is record.status:
                continue
            if record.status is OrderStatus.REJECTED and update.status is OrderStatus.CANCELLED:
                continue  # al reconectar, IBKR da la rechazada por cancelada y sin decir el motivo
            record.status = update.status
            if update.status in (OrderStatus.REJECTED, OrderStatus.CANCELLED):
                record.message = update.message
                log.warning(
                    "orden %s %s: %s (ejecutado %g de %g)",
                    record.order_ref,
                    update.status.value,
                    update.message or "sin motivo",
                    update.filled,
                    record.quantity,
                )

        for execution in self._client.executions():
            if not execution.order_ref.startswith(prefix) or execution.account != self._account:
                continue
            if execution.order_ref not in self._ledger.orders:
                # Nuestro prefijo pero de otro libro (borrado, otra ruta, otra sesión): no es de este libro. Si
                # deja posición, la reconciliación lo detecta; contarla aquí inventaría cash (o una posición).
                if execution.exec_id not in self._foreign_execs:
                    self._foreign_execs.add(execution.exec_id)
                    log.warning(
                        "ejecución %s de la orden %s ignorada: no es de este libro",
                        execution.exec_id,
                        execution.order_ref,
                    )
                continue
            self._ingest(execution)

        timeout = self._settings.commission_timeout_s
        for exec_id, pending in list(self._ledger.awaiting_commission.items()):
            if (now - pending.filled_at).total_seconds() >= timeout:
                log.warning("ejecución %s sin comisión de IBKR tras %gs: se usa el CostEstimator", exec_id, timeout)
                estimate = self._costs.estimate(pending.instrument, pending.quantity, pending.price)
                self._finalize(pending, estimate)
        self._save()

    def _detect_splits(self, now: datetime) -> None:
        """Ajusta la posición del libro cuando IBKR ha aplicado un split (``execution.splits``). El stop, que es una
        distancia sobre el precio medio, lo repone ``_manage_protective`` con la cantidad y el nivel nuevos."""
        if self._account is None:
            return
        ledger = self._ledger
        tol = self._settings.quantity_tolerance
        for key, expected in list(ledger.expected_splits.items()):
            if key not in ledger.positions or now - expected.at > _EXPECTED_SPLIT_WINDOW:
                del ledger.expected_splits[key]
        if not ledger.positions:
            return
        for theirs in self._client.positions(self._account):
            key = theirs.contract.key
            pos = ledger.positions.get(key)
            if pos is None or theirs.account != self._account or theirs.contract.sec_type is not SecType.STOCK:
                continue
            announced = ledger.expected_splits.get(key)
            before = pos.quantity
            ratio = split_ratio(
                before,
                pos.avg_price,
                theirs.quantity,
                theirs.avg_cost,
                announced=None if announced is None else announced.ratio,
                tolerance=tol,
            )
            if ratio is None:
                continue
            for order in self._live_orders(key, with_protective=True):
                if order.protective:  # el de antes del split: IBKR suele cancelarlo solo, pero nunca debe quedar vivo
                    self._request_cancel(order, "split: se repone el stop")
            ledger.apply_split(key, theirs.quantity, ratio, now)
            note = f"split (x{ratio:g}) en IBKR: la posición pasa de {before:g} a {theirs.quantity:g} acciones"
            ledger.audit.append(f"{now.isoformat(timespec='minutes')} {pos.instrument.symbol}: {note}")
            log.warning("%s: %s", pos.instrument.symbol, note)
            self._save()

    def expect_split(self, instrument: Instrument, ratio: float, now: datetime) -> None:
        """Otra fuente ya da un split de una posición. Hasta que IBKR la ajuste no se repone su stop (con la cantidad y
        el nivel de antes saltaría nada más abrir) y su precio se mantiene en la escala de antes, para que el capital
        no parezca caer. Si IBKR ya lo aplicó, no hace nada; ni con un ratio raro (1,067), que es como Yahoo apunta las
        escisiones: ahí las acciones no cambian y la posición no puede quedarse sin stop."""
        if not is_common(ratio):
            return
        key = self._contract(instrument).key
        applied = self._ledger.splits.get(key)
        if key not in self._ledger.positions or key in self._ledger.expected_splits:
            return
        if applied is not None and now - applied.at <= _SPLIT_WINDOW:
            return
        self._ledger.expected_splits[key] = SplitRecord(instrument, ratio, now)
        self._save()

    def applied_splits(self) -> list[SplitRecord]:
        """El último split que IBKR ha aplicado a cada activo, por orden. Se repite en cada llamada (no se pierde si el
        proceso cae): el motor sabe cuáles ha apuntado ya."""
        return sorted(self._ledger.splits.values(), key=lambda s: s.at)

    def _same_scale(self, key: str, price: float, last: float, now: datetime) -> float:
        """El precio de mercado en las acciones que tiene el libro (ver ``expect_split``)."""
        expected = self._ledger.expected_splits.get(key)
        if expected is not None:
            return on_scale(price, last, expected.ratio)
        applied = self._ledger.splits.get(key)
        if applied is not None and now - applied.at <= _SPLIT_WINDOW:
            return on_scale(price, last, 1 / applied.ratio)
        return price

    def _expire_limits(self, now: datetime) -> None:
        """S31: cancela las limitadas caducadas y, con ``on_timeout: market``, manda el resto a mercado cuando IBKR
        confirma la cancelación (nunca una entrada con el kill-switch activo o el sistema detenido)."""
        tol = self._settings.quantity_tolerance
        for order in list(self._ledger.orders.values()):
            if order.style != LIMIT or order.expires_at is None:
                continue
            if not order.status.is_terminal:
                if now >= order.expires_at and not order.cancel_requested:
                    order.timed_out = True
                    self._request_cancel(order, "limitada sin llenar a tiempo")
                continue
            order.expires_at = None  # terminada: se mira una sola vez
            rest = order.quantity - order.filled
            stopped = self._kill_switch or self._ledger.halted_reason is not None
            if (
                not order.timed_out
                or order.status is not OrderStatus.CANCELLED
                or self._style.limit.on_timeout != "market"
            ):
                continue
            key = order.contract.key
            if (
                rest <= tol
                or (stopped and not order.is_exit)
                or key in self._ledger.pending_flats
                or self._live_orders(key)
            ):
                continue  # nada que mandar, o un FLAT u otra orden ya manda sobre este activo
            try:
                self._send(
                    order.instrument,
                    order.contract,
                    order.action,
                    rest,
                    now,
                    is_exit=order.is_exit,
                    partial=order.partial,
                    market=True,
                    stop=order.stop,
                )
            except BrokerConnectionError:
                raise
            except BrokerError as exc:
                log.error("resto de %s a mercado no enviado: %s", order.order_ref, exc)
        self._save()

    def _collect_execution_records(self, now: datetime) -> None:
        """S31: un ``ExecutionRecord`` por cada orden limitada o al cierre que termina (llenada o cancelada)."""
        changed = False
        for order in self._ledger.orders.values():
            if order.style == MARKET or order.reported or not order.status.is_terminal or order.ref_price is None:
                continue
            if order.style == LIMIT and order.expires_at is not None:
                continue  # aún no ha pasado por ``_expire_limits`` (puede faltar mandar el resto a mercado)
            order.reported = True
            changed = True
            filled = order.executed > 0 and order.fill_value > 0
            if order.style == LIMIT:
                market_rest = order.timed_out and self._style.limit.on_timeout == "market"
                kind = ("limit_market" if market_rest else "limit") if filled else "limit_cancelled"
            elif order.style == LOC:
                kind = "loc" if filled else "loc_cancelled"
            else:
                if not filled:
                    continue  # una MOC sin ejecutar no mide nada
                kind = MOC
            self._exec_records.append(
                ExecutionRecord(
                    at=now,
                    instrument=order.instrument,
                    side=1 if order.action is OrderAction.BUY else -1,
                    quantity=order.executed if filled else order.quantity,
                    kind=kind,
                    ref_price=order.ref_price,
                    price=order.fill_value / order.executed if filled else None,
                    waited=max(0, int((now - order.submitted_at).total_seconds() // 60)),
                )
            )
        if changed:
            self._save()

    def _protect_new_entry(self, key: str, now: datetime) -> None:
        """Deja vivo en IBKR el stop de la entrada recién enviada en este mismo paso (decisión #29).

        Antes el stop salía en la sincronización siguiente, que suele ser la del paso siguiente: la posición pasaba
        un paso entero sin stop en IBKR (16-12: UNH, unos 10 minutos). Una entrada a mercado en horario se ejecuta
        en un segundo, así que se espera hasta ``entry_fill_wait_s`` a que IBKR la dé por terminada (con sus
        ejecuciones) y ``_sync`` la mete en el libro y pone el stop. Si no se ejecuta a tiempo (mercado cerrado,
        limitada sin llenar), el stop sale como antes en la sincronización que vea la ejecución; si se ejecutó solo
        en parte, se protege ya lo ejecutado. Nunca lanza: la entrada ya está enviada y un fallo aquí no la deshace.
        """
        wait = self._settings.entry_fill_wait_s
        refs = {o.order_ref for o in self._live_orders(key) if not o.is_exit}
        if wait <= 0 or not refs:
            return
        tol = self._settings.quantity_tolerance
        waited = 0.0
        try:
            while True:
                self._client.pump()
                updates = [u for u in self._client.order_updates() if u.order_ref in refs]
                ended = len(updates) == len(refs) and all(u.status.is_terminal for u in updates)
                filled = sum(u.filled for u in updates)
                shares = {e.exec_id: e.shares for e in self._client.executions() if e.order_ref in refs}
                executed = sum(shares.values())
                if ended and filled <= tol:
                    return  # anulada o rechazada sin ejecutarse: no hay nada que proteger
                synced = False
                if ended and executed >= filled - tol:
                    self._sync(now)
                    synced = True
                    if self._stop_in_place(key):
                        return
                if waited >= wait:
                    if not synced and executed > tol:
                        self._sync(now)
                    return
                self._sleep(_FILL_POLL_S)
                waited += _FILL_POLL_S
        except BrokerError as exc:
            log.warning("stop de %s pendiente: se pondrá en la siguiente sincronización (%s)", key, exc)

    def _stop_in_place(self, key: str) -> bool:
        """Hay posición y un stop vivo (sin cancelación pedida) por toda ella."""
        position = self._ledger.positions.get(key)
        if position is None:
            return False
        tol = self._settings.quantity_tolerance
        return any(
            o.protective and not o.cancel_requested and abs(o.remaining - abs(position.quantity)) <= tol
            for o in self._live_orders(key, with_protective=True)
        )

    def _manage_protective(self, now: datetime) -> None:
        """Deja una orden de stop viva (y solo una) por cada posición con ``StopSpec`` y la mantiene al día (#29)."""
        ledger = self._ledger
        tol = self._settings.quantity_tolerance
        # También los contratos con un stop vivo que ya nadie reclama: sin posición, abriría una contraria al saltar.
        for key in dict.fromkeys([*ledger.stop_specs, *(o.contract.key for o in self.protective_orders())]):
            if self._lagging(key, now):
                continue  # la posición va a cambiar en cuanto lleguen las ejecuciones que faltan
            spec = ledger.stop_specs.get(key)
            alive = self._live_orders(key, with_protective=True)
            protective = [o for o in alive if o.protective]
            position = ledger.positions.get(key)
            held = 0.0 if position is None else self._position_qty(position.contract)
            if position is None or abs(held) <= tol:
                self._unprotected.discard(key)
                for order in protective:
                    self._request_cancel(order, "posición cerrada")
                if position is None and spec is not None and not alive and key not in ledger.pending_flats:
                    del ledger.stop_specs[key]
                    self._save()
                continue
            if spec is None:
                continue  # posición adoptada: sin nivel conocido no se pone (ni se quita) ningún stop
            if key in ledger.expected_splits:
                continue  # IBKR aún no ha ajustado la posición: con la cantidad y el nivel de antes saltaría al abrir
            if key in ledger.pending_partials:
                continue  # el stop se está quitando para redimensionarlo con la salida parcial
            if key in ledger.pending_flats or any(o.is_exit and not o.partial for o in alive):
                # Se va a cerrar (o el cierre ya está en IBKR): el stop no se repone y, si queda alguno vivo,
                # se cancela (un stop que sobrevive al cierre podría abrir una posición contraria).
                for order in protective:
                    self._request_cancel(order, "cierre en curso")
                continue
            action = OrderAction.SELL if held > 0 else OrderAction.BUY
            # S38: lo que aún falta de una salida parcial viva no se protege (ya se está vendiendo): la suma de
            # stop y parcial nunca pasa de la posición.
            selling = sum(o.remaining for o in alive if o.partial and not o.protective)
            quantity = abs(held) - selling
            if quantity <= tol:
                for order in protective:
                    self._request_cancel(order, "la salida parcial cubre la posición")
                continue
            # Un stop a medio ejecutar cubre lo que le queda (la posición ya ha bajado lo mismo). Si hubiera dos por
            # toda la posición (uno que se dio por rechazado o perdido y sigue vivo), se queda solo el último: los
            # dos juntos venderían el doble.
            current = [
                o
                for o in protective
                if o.action is action and abs(o.remaining - quantity) <= tol and not o.cancel_requested
            ][-1:]
            why = "la posición cambió: se repone el stop"
            if current and self._trail_too_wide(current[0], spec):
                current, why = [], "la ganancia ha crecido: se repone el stop más cerca del precio"
            for order in protective:
                if order not in current:
                    self._request_cancel(order, "stop repetido" if current else why)
            if current and key in self._unprotected and now > current[0].submitted_at:
                self._unprotected.remove(key)  # IBKR ha tenido un paso para rechazarlo y sigue vivo
                self._notes.append((position.instrument, "el stop vuelve a estar puesto en IBKR"))
            if current or protective:
                continue  # ya protegida, o esperando a que IBKR confirme la cancelación antes de reponer
            # Lo último enviado sin contar salidas: si es un stop, es de esta posición (el de una anterior queda por
            # detrás de la entrada).
            last = next((o for o in reversed(ledger.orders.values()) if o.contract.key == key and not o.is_exit), None)
            if last is not None and last.protective and last.status is OrderStatus.REJECTED:
                self._note_unprotected(position.instrument, key, last.message)
                if now - last.submitted_at < _STOP_RETRY:
                    continue
            try:
                self._send_protective(
                    position.instrument, position.contract, action, quantity, position.avg_price, spec, now
                )
            except BrokerConnectionError:
                raise
            except BrokerError as exc:
                log.error("stop de %s no enviado; se reintenta en la siguiente sincronización: %s", key, exc)
                self._note_unprotected(position.instrument, key, str(exc))

    @staticmethod
    def _trail_too_wide(order: OrderRecord, spec: StopSpec) -> bool:
        """El ``TRAIL`` vivo lleva más margen del que ya toca (decisión #60). A saltos y no a cada céntimo: cada
        reposición deja la posición unas décimas de segundo sin stop."""
        if spec.tighten is None or not spec.trailing or order.contract.sec_type is SecType.CRYPTO:
            return False
        sent = spec.distance if order.trail is None else order.trail
        return spec.trail_distance(long=order.action is OrderAction.SELL) <= sent - _TRAIL_STEP * spec.distance + 1e-12

    def _note_unprotected(self, instrument: Instrument, key: str, reason: str) -> None:
        """Al diario y, de ahí, al móvil, una vez hasta que vuelva a tenerlo: sin el stop de IBKR, si el ordenador se
        apaga nadie vigila la posición."""
        if key in self._unprotected:
            return
        self._unprotected.add(key)
        why = self._without_account(reason) or "sin motivo"
        text = f"no se pudo dejar puesto el stop en IBKR ({why}): se vuelve a intentar y, mientras, lo vigila el motor"
        self._notes.append((instrument, text))

    def _send_protective(
        self,
        instrument: Instrument,
        contract: ContractSpec,
        action: OrderAction,
        quantity: float,
        avg_price: float,
        spec: StopSpec,
        now: datetime,
    ) -> None:
        assert self._account is not None
        long = action is OrderAction.SELL  # vender para cerrar = posición larga
        # Lleva ya el suelo en la entrada (S38) y, si es trailing, el mejor nivel alcanzado: reponerlo no lo aleja.
        raw = spec.level(avg_price, long=long)
        tick = self._client.min_tick(contract)
        if not (_valid_number(tick) and tick > 0):
            raise BrokerError(f"tick mínimo inválido para {contract.key}: {tick}")
        # Al tick, nunca más holgado que el nivel del motor: en largos hacia arriba, en cortos hacia abajo.
        level = round((math.ceil(raw / tick - 1e-9) if long else math.floor(raw / tick + 1e-9)) * tick, 10)
        ref = self._ledger.next_order_ref(self._settings.order_ref_prefix)
        if contract.sec_type is SecType.CRYPTO:
            if spec.trailing:
                log.warning("%s: IBKR no ofrece trailing en cripto aquí; el stop del broker es fijo", contract.key)
            slip = self._settings.crypto_limit_slippage
            limit = max(tick, round((level * (1 - slip) if long else level * (1 + slip)) / tick) * tick)
            request = OrderRequest(
                ref,
                self._account,
                contract,
                action,
                quantity,
                "STP LMT",
                _PROTECTIVE_TIF,
                limit_price=round(limit, 10),
                stop_price=level,
            )
        elif spec.trailing:
            request = OrderRequest(
                ref,
                self._account,
                contract,
                action,
                quantity,
                "TRAIL",
                _PROTECTIVE_TIF,
                trailing_percent=round(spec.trail_distance(long=long) * 100, 6),
                # Con suelo (S38/#50) o con recorrido ya hecho, arranca en ese nivel. Sin él (recién abierta), IBKR lo
                # calcula desde el precio de mercado.
                trail_stop_price=level if spec.breakeven or spec.best_ratio is not None else None,
            )
        else:
            request = OrderRequest(
                ref, self._account, contract, action, quantity, "STP", _PROTECTIVE_TIF, stop_price=level
            )
        record = OrderRecord(
            order_ref=ref,
            instrument=instrument,
            contract=contract,
            action=action,
            quantity=quantity,
            submitted_at=now,
            protective=True,
            trail=spec.trail_distance(long=long) if request.order_type == "TRAIL" else None,
        )
        self._ledger.orders[ref] = record  # antes de enviar, como el resto (si cae a mitad se busca por order_ref)
        self._save()
        try:
            record.order_id = self._client.place_order(request)
        except Exception as exc:
            if self._client.is_connected():
                record.status = OrderStatus.REJECTED
                record.message = f"no enviada: {exc}"
                self._save()
                raise BrokerError(f"IBKR no aceptó el stop {ref}: {exc}") from exc
            self._ready = False
            self._save()
            raise BrokerConnectionError(f"conexión perdida al enviar el stop {ref}") from exc
        record.status = OrderStatus.SUBMITTED
        self._save()
        log.info("stop %s enviado: %s %g %s (%s)", ref, action.value, quantity, instrument.symbol, request.order_type)

    def _ingest(self, execution: ExecutionReport) -> None:
        ledger = self._ledger
        exec_id = execution.exec_id
        commission = execution.commission if _valid_number(execution.commission) else None
        if exec_id in ledger.seen_exec_ids:
            pending = ledger.awaiting_commission.get(exec_id)
            if pending is not None and commission is not None:
                self._finalize_with_commission(pending, commission, execution.commission_currency)
            return
        record = ledger.orders.get(execution.order_ref)
        tol = self._settings.quantity_tolerance
        if record is not None and 0 < execution.cumulative <= record.inferred + tol:
            ledger.seen_exec_ids.add(exec_id)
            log.info("ejecución %s de %s: ya contada con un precio estimado", exec_id, execution.order_ref)
            return
        base = exec_id.rsplit(".", 1)[0]
        if "." in exec_id and any(seen.rsplit(".", 1)[0] == base for seen in ledger.seen_exec_ids):
            ledger.seen_exec_ids.add(exec_id)
            self._halt(f"IBKR corrigió la ejecución {exec_id}: revisar posiciones antes de seguir")
            return
        if not (execution.shares > 0 and execution.price > 0 and _valid_number(execution.price)):
            log.error(
                "ejecución %s inválida (cantidad %s, precio %s): ignorada", exec_id, execution.shares, execution.price
            )
            ledger.seen_exec_ids.add(exec_id)
            return
        if record is not None:
            record.fill_value += execution.shares * execution.price
            record.executed = min(record.quantity, record.executed + execution.shares)
            record.filled = max(record.filled, record.executed)
        instrument = record.instrument if record is not None else self._instrument_for(execution.contract)
        signed = _signed(execution.side, execution.shares)
        ledger.apply_trade(instrument, execution.contract, signed, execution.price, tol)
        key = execution.contract.key
        if record is not None and record.stop is not None and key in ledger.positions:
            # Entrada cuyo stop no llegó a apuntarse (la conexión cayó al enviarla) o se borró al darla por perdida.
            ledger.stop_specs.setdefault(key, record.stop)
        ledger.seen_exec_ids.add(exec_id)
        pending = PendingFill(exec_id, instrument, execution.time, signed, execution.price)
        log.info("ejecución %s: %+g %s a %g", exec_id, signed, instrument.symbol, execution.price)
        if commission is not None:
            self._finalize_with_commission(pending, commission, execution.commission_currency)
        else:
            ledger.awaiting_commission[exec_id] = pending

    def _finalize_with_commission(self, pending: PendingFill, commission: float, currency: str) -> None:
        if currency and currency.upper() != pending.instrument.currency.upper():
            log.warning(
                "comisión de %s en %s (activo en %s): se usa el CostEstimator",
                pending.exec_id,
                currency,
                pending.instrument.currency,
            )
            commission = self._costs.estimate(pending.instrument, pending.quantity, pending.price)
        self._finalize(pending, commission)

    def _finalize(self, pending: PendingFill, costs: float) -> None:
        """Descuenta los costes del cash y deja el ``Fill`` listo para ``fills``. Una devolución (comisión
        negativa) entra en el cash pero el ``Fill`` lleva 0, porque ``Fill.costs`` no puede ser negativo."""
        ledger = self._ledger
        assert ledger.cash is not None
        ledger.cash -= costs
        ledger.awaiting_commission.pop(pending.exec_id, None)
        ledger.outbox.append(
            Fill(pending.instrument, pending.filled_at, pending.quantity, pending.price, max(0.0, costs))
        )

    def _mark_lost_orders(self) -> None:
        """Tras (re)conectar: una orden nuestra que IBKR no conoce ya no está viva. Sin ejecuciones, no llegó a
        enviarse; con ellas, terminó (entera o en parte) mientras no había conexión. Dejarla viva bloquearía el activo
        y la reconciliación."""
        known = {u.order_ref for u in self._client.order_updates()}
        for record in self._ledger.orders.values():
            if record.status.is_terminal or record.order_ref in known:
                continue
            if record.remaining <= self._settings.quantity_tolerance:
                record.status = OrderStatus.FILLED
                continue
            record.status = OrderStatus.LOST
            done = f" (ejecutado {record.executed:g} de {record.quantity:g})" if record.executed > 0 else ""
            record.message = f"IBKR no la conoce tras reconectar{done}"
            log.error(
                "orden %s (%s %g %s) perdida: IBKR no la conoce",
                record.order_ref,
                record.action.value,
                record.quantity,
                record.instrument.symbol,
            )

    # --- Reconciliación -----------------------------------------------------------------------------------

    def _reconcile(self, now: datetime) -> ReconciliationReport:
        assert self._account is not None
        tol = self._settings.quantity_tolerance
        ignored = self._settings.ignore_symbols
        broker = {
            p.contract.key: p
            for p in self._client.positions(self._account)
            if p.account == self._account
            and abs(p.quantity) > tol
            # Ajenas por decisión humana (IBKR_IGNORAR / ignore_symbols): salvo que el libro ya la lleve como suya.
            and not (p.contract.symbol.upper() in ignored and p.contract.key not in self._ledger.positions)
        }
        mismatches: list[PositionMismatch] = []
        for key in sorted(set(broker) | set(self._ledger.positions)):
            mine = self._ledger.positions.get(key)
            theirs = broker.get(key)
            ledger_qty = 0.0 if mine is None else mine.quantity
            broker_qty = 0.0 if theirs is None else theirs.quantity
            if abs(ledger_qty - broker_qty) <= tol:
                continue
            if mine is not None:
                instrument, contract = mine.instrument, mine.contract
            else:
                assert theirs is not None
                instrument, contract = self._instrument_for(theirs.contract), theirs.contract
            # Sin posición en IBKR (cierre manual): 0 → ``_adopt`` usa el último precio, no el coste medio (que
            # movería el cash como si se hubiera vendido a ese coste y falsearía equity y drawdown).
            avg = theirs.avg_cost if theirs is not None else 0.0
            mismatches.append(PositionMismatch(key, instrument, contract, ledger_qty, broker_qty, avg))
        report = ReconciliationReport(now, self._account, tuple(mismatches))
        self.last_reconciliation = report
        if report.ok:
            for order in self._ledger.orders.values():
                order.settled = order.status.is_terminal and not self._late(order, now)
        return report

    def _settle_past_executions(self, now: datetime) -> ReconciliationReport:
        """Un descuadre que deja una orden nuestra ejecutada OTRO día, con el ordenador apagado o sin conexión.

        IB Gateway solo repite las ejecuciones desde medianoche: si un stop saltó ayer, hoy la posición no está y nada
        dice por qué. El motor se quedaba parado (código 4, hasta que una persona lo mirase) porque el stop había hecho
        su trabajo. Se piden las de la última semana, por si las da. Si no, una diferencia que es justo lo que le
        faltaba a una orden nuestra que IBKR ya no tiene (o lo que IBKR dice que lleva ejecutado una que sigue viva) se
        da por ejecutada, a un precio estimado. Cualquier otra diferencia (una operación a mano, una posición ajena)
        sigue necesitando a una persona."""
        assert self._account is not None
        try:
            self._client.request_past_executions(_PAST_DAYS)
        except BrokerConnectionError:
            raise
        except Exception as exc:
            log.warning("IBKR no da las ejecuciones de otros días: %s", str(exc) or type(exc).__name__)
        self._sync(now)
        report = self._reconcile(now)
        alive = any(not u.status.is_terminal for u in self._client.order_updates())
        if report.ok or not (alive or self._client.positions(self._account)):
            # Ni una posición ni una orden viva en toda la cuenta: puede ser un Gateway que aún no la ha cargado.
            return report
        for mismatch in report.mismatches:
            for order in self._orders_behind(mismatch):
                self._infer_execution(order, mismatch, now)
        return self._reconcile(now)

    def _orders_behind(self, mismatch: PositionMismatch) -> Sequence[OrderRecord]:
        """Las órdenes nuestras cuyas ejecuciones sin detalle (``unseen``) suman justo la diferencia: una o, si no,
        varias (una salida parcial y el stop de lo demás). Si hay donde elegir, las que IBKR dice que ha ejecutado
        antes que las que solo han podido ejecutarse y, a igualdad, el stop y la última enviada.

        No valen las que ya estaban terminadas la última vez que todo cuadró, ni una cancelada sin ejecutarse: si la
        posición tampoco está, alguien la cerró a mano."""
        missing = mismatch.broker_quantity - mismatch.ledger_quantity
        tol = self._settings.quantity_tolerance
        candidates = [
            o
            for o in self._ledger.orders.values()
            if o.contract.key == mismatch.key and o.unseen > tol and not o.settled
        ]
        candidates.sort(key=lambda o: (o.protective, o.submitted_at), reverse=True)
        groups = (
            group
            for size in range(1, _MAX_BEHIND + 1)
            for group in combinations(candidates, size)
            if abs(sum(_signed(o.action, o.unseen) for o in group) - missing) <= tol
        )
        best = max(groups, key=lambda group: sum(o.filled > o.executed + tol for o in group), default=())
        return sorted(best, key=lambda o: o.submitted_at)

    def _infer_execution(self, order: OrderRecord, mismatch: PositionMismatch, now: datetime) -> None:
        """Cuenta como ejecutado lo que IBKR ejecutó de ``order`` sin que haya llegado el detalle. Precio: el nivel del
        stop, el coste medio de IBKR (una entrada) o el último conocido."""
        assert self._account is not None
        position = self._ledger.positions.get(mismatch.key)
        spec = self._ledger.stop_specs.get(mismatch.key)
        if order.protective and position is not None and spec is not None:
            price = spec.level(position.avg_price, long=position.quantity > 0)
        elif position is None and mismatch.broker_avg_cost > 0:
            price = mismatch.broker_avg_cost
        else:
            price = self._last_known_price(order.contract)
        quantity = _signed(order.action, order.unseen)
        prefix = f"{order.order_ref}-deducida-"
        nth = 1 + sum(exec_id.startswith(prefix) for exec_id in self._ledger.seen_exec_ids)
        self._ingest(
            ExecutionReport(
                exec_id=f"{prefix}{nth}",
                order_id=order.order_id or 0,
                order_ref=order.order_ref,
                account=self._account,
                contract=order.contract,
                side=order.action,
                shares=order.unseen,
                price=price,
                time=now,
                commission=self._costs.estimate(order.instrument, quantity, price),
                commission_currency=order.instrument.currency,
            )
        )
        order.inferred = order.executed
        if order.status is OrderStatus.LOST:
            order.status = OrderStatus.FILLED
        what = "el stop saltó" if order.protective else "la orden se ejecutó"
        note = (
            f"{what} en IBKR sin el bot conectado: {quantity:+g}. IBKR ya no da el detalle, así que el "
            f"precio ({price:.2f}) y los costes son estimados"
        )
        self._notes.append((order.instrument, note))
        self._ledger.audit.append(f"{now.isoformat(timespec='minutes')} {order.instrument.symbol}: {note}")
        log.warning("%s: %s", order.instrument.symbol, note)

    def _runtime_reconcile(self, now: datetime) -> None:
        """En marcha: solo sin órdenes vivas (si no, hay carreras normales entre posiciones y ejecuciones; una
        ejecución esperando su comisión ya está aplicada a la posición). Un descuadre debe repetirse y durar al menos
        ``_MISMATCH_MIN_AGE`` para detener el sistema: el motor pide el estado varias veces en el mismo paso, y un
        stop que salta en ese instante mueve la posición de IBKR antes de que llegue su ejecución. Y como solo una
        persona puede reanudarlo, antes de detenerlo se conecta de nuevo y se le pregunta todo otra vez a IBKR."""
        if self._ledger.halted_reason is not None or self.open_orders():
            return
        report = self._reconcile(now)
        if report.ok:
            self._forget_mismatch()
            return
        self._mismatch_strikes += 1
        self._mismatch_since = self._mismatch_since or now
        log.warning("%s (aviso %d)", report.describe(), self._mismatch_strikes)
        if self._mismatch_strikes >= 2 and now - self._mismatch_since >= _MISMATCH_MIN_AGE:
            self.disconnect()
            self._ensure_ready(now)  # si sigue sin cuadrar, lo detiene
            self._forget_mismatch()

    def _halt(self, reason: str) -> None:
        if self._ledger.halted_reason is None:
            log.error("SISTEMA DETENIDO (no abre posiciones; sí deja cerrar): %s", reason)
            self._ledger.halted_reason = reason
            self._ledger.audit.append(f"detenido: {reason}")
            self._note_halted()

    def _resume(self) -> None:
        """Una persona ya lo ha revisado: vuelve a poder abrir posiciones."""
        if self._ledger.halted_reason is not None:
            log.warning("sistema reanudado (estaba detenido: %s)", self._ledger.halted_reason)
            self._ledger.audit.append(f"reanudado (estaba detenido: {self._ledger.halted_reason})")
            self._ledger.halted_reason = None
        self._forget_mismatch()
        self._save()

    def _forget_mismatch(self) -> None:
        self._mismatch_strikes = 0
        self._mismatch_since = None

    def _note_halted(self) -> None:
        """Al diario y, de ahí, al móvil: solo una persona puede reanudarlo, y antes solo se contaba en el log."""
        reason = self._without_account(str(self._ledger.halted_reason))
        text = f"sistema detenido, no abre posiciones (sí las cierra) hasta que lo mire una persona: {reason}"
        self._notes.append((None, text))

    def _without_account(self, text: str) -> str:
        """Las notas salen del ordenador (avisos al móvil): sin el número de cuenta."""
        account = self._ledger.account
        return text if not account else text.replace(f" ({account})", "").replace(account, "")

    def _adopt(self, report: ReconciliationReport, note: str) -> None:
        tol = self._settings.quantity_tolerance
        for m in report.mismatches:
            avg = m.broker_avg_cost if m.broker_avg_cost > 0 else self._last_known_price(m.contract)
            self._ledger.set_position(m.instrument, m.contract, m.broker_quantity, avg, tol)
            entry = f"adoptada {m.key}: libro {m.ledger_quantity:g} → IBKR {m.broker_quantity:g} a {avg:g} ({note})"
            self._ledger.audit.append(entry)
            log.warning("%s", entry)
        self._save()

    # --- Utilidades ---------------------------------------------------------------------------------------

    def _last_known_price(self, contract: ContractSpec) -> float:
        price = self._client.market_price(contract)
        if price is not None and _valid_number(price) and price > 0:
            return price
        pos = self._ledger.positions.get(contract.key)
        if pos is not None:
            return pos.last_price
        raise BrokerError(f"sin precio para {contract.key}")

    def _instrument_for(self, contract: ContractSpec) -> Instrument:
        """``Instrument`` de un contrato: el del universo, el de la posición o la última orden del libro en ese
        contrato y, si no hay ninguno, el que se deduce del contrato."""
        known = self._universe.get(contract.key)
        if known is not None:
            return known
        pos = self._ledger.positions.get(contract.key)
        if pos is not None:
            return pos.instrument
        for order in reversed(list(self._ledger.orders.values())):
            if order.contract.key == contract.key:
                return order.instrument
        return contract_to_instrument(contract)

    def _contract(self, instrument: Instrument) -> ContractSpec:
        s = self._settings
        return instrument_to_contract(instrument, base_currency=s.base_currency, crypto_exchange=s.crypto_exchange)

    def _position_qty(self, contract: ContractSpec) -> float:
        """Posición que se puede cerrar o proteger: la del libro. Con el sistema detenido por un descuadre, nunca más
        de la que da IBKR: vender lo que ya no está abriría una posición contraria, y sin stop."""
        pos = self._ledger.positions.get(contract.key)
        if pos is None:
            return 0.0
        if self._ledger.halted_reason is None or self._account is None:
            return pos.quantity
        theirs = sum(p.quantity for p in self._client.positions(self._account) if p.contract.key == contract.key)
        if pos.quantity * theirs <= 0:
            return 0.0
        return min(pos.quantity, theirs, key=abs)

    def _plan_style(self, instrument: Instrument, contract: ContractSpec, is_exit: bool) -> tuple[str, float | None]:
        """S31: estilo de la orden y precio de referencia. Cripto y sin precio de ahora mismo: mercado.

        Sin datos de EE. UU. en la cuenta, IBKR solo da el cierre de ayer (o un precio con 15 min de retraso): una
        limitada a ese precio no se llenaría justo en los valores que ya se han movido a favor."""
        if not self._style.enabled or contract.sec_type is SecType.CRYPTO:
            return MARKET, None
        style = self._style.plan(instrument, is_exit=is_exit)
        if style == MARKET:
            return MARKET, None
        price = self._client.market_price(contract)
        source = self._client.price_source(contract)
        if price is None or not _valid_number(price) or price <= 0 or source in _STALE_SOURCES:
            log.warning("%s: sin precio de ahora mismo (%s), la orden va a mercado", instrument.symbol, source)
            return MARKET, None
        return style, price

    def _build_request(
        self,
        instrument: Instrument,
        contract: ContractSpec,
        action: OrderAction,
        quantity: float,
        style: str = MARKET,
        ref_price: float | None = None,
    ) -> OrderRequest:
        assert self._account is not None
        ref = self._ledger.next_order_ref(self._settings.order_ref_prefix)
        if contract.sec_type is SecType.CRYPTO:
            # IBKR no acepta compras a mercado en cripto por cantidad (exige cashQty): LMT IOC marcable.
            price = self._last_known_price(contract)
            tick = self._client.min_tick(contract)
            if not (_valid_number(tick) and tick > 0):
                raise BrokerError(f"tick mínimo inválido para {contract.key}: {tick}")
            slip = self._settings.crypto_limit_slippage
            if action is OrderAction.BUY:
                limit = math.ceil(price * (1 + slip) / tick) * tick
            else:
                limit = max(tick, math.floor(price * (1 - slip) / tick) * tick)
            return OrderRequest(ref, self._account, contract, action, quantity, "LMT", "IOC", round(limit, 10))
        if style == MOC:
            return OrderRequest(ref, self._account, contract, action, quantity, "MOC", "DAY")
        if style in (LIMIT, LOC) and ref_price is not None:
            side = 1 if action is OrderAction.BUY else -1
            raw = (
                self._style.limit_price(side, ref_price) if style == LIMIT else self._style.close_limit(side, ref_price)
            )
            tick = self._client.min_tick(contract)
            if not (_valid_number(tick) and tick > 0):
                raise BrokerError(f"tick mínimo inválido para {contract.key}: {tick}")
            # Al tick y nunca peor que el nivel calculado: compra hacia abajo, venta hacia arriba.
            steps = math.floor(raw / tick + 1e-9) if side > 0 else math.ceil(raw / tick - 1e-9)
            limit = round(max(tick, steps * tick), 10)
            order_type, tif = ("LMT", self._settings.stock_tif) if style == LIMIT else ("LOC", "DAY")
            return OrderRequest(ref, self._account, contract, action, quantity, order_type, tif, limit)
        return OrderRequest(ref, self._account, contract, action, quantity, "MKT", self._settings.stock_tif)

    def _save(self) -> None:
        self._ledger.save(self._settings.ledger_path)


def _signed(action: OrderAction, quantity: float) -> float:
    return quantity if action is OrderAction.BUY else -quantity


def _require_utc(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now debe llevar zona horaria (UTC)")


# IBKR no acepta fracciones de acción ni de ETF por su API (error 10243), aunque la cuenta las tenga activadas;
# índices y futuros se operan siempre por contratos enteros.
_WHOLE_UNIT_CLASSES = (AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX, AssetClass.FUTURE)


def _check_quantity(instrument: Instrument, quantity: float, rules: QuantityRules) -> None:
    """Segunda barrera: nunca se envía una cantidad que IBKR rechazaría o que risk/ no habría podido aprobar."""
    if not (math.isfinite(quantity) and quantity > 0):
        raise ValueError(f"cantidad aprobada inválida para {instrument.symbol}: {quantity}")
    whole = instrument.asset_class in _WHOLE_UNIT_CLASSES
    if whole and abs(quantity - round(quantity)) > 1e-9:
        raise ValueError(
            f"{instrument.symbol}: acciones, ETF, índices y futuros van en unidades enteras, recibido {quantity}"
        )
    if not rules.accepts(instrument, quantity):
        rule = rules.rule_for(instrument)
        raise ValueError(
            f"{instrument.symbol}: {quantity:g} no cumple paso {rule.step:g} y mínimo {rule.min_quantity:g}"
        )
