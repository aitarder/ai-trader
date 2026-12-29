"""Broker simulado (S3): cumple ``core.interfaces.Broker`` con el mismo contrato que el broker real.

Reglas (las del docstring de ``Broker`` en ``core/interfaces.py``, más las decisiones propias del simulador):

- ``submit`` no ejecuta: guarda la orden como pendiente junto con el instante de envío. BLOCK no hace nada.
  Si el activo ya tiene una orden pendiente, la nueva se ignora con un aviso en el log (evita entradas duplicadas
  cuando el motor vuelve a decidir antes de que se conozca la vela de ejecución; mismo criterio que ``IbkrBroker``).
  Excepción: un FLAT nunca se descarta; anula las entradas pendientes de ese activo y queda él solo (cerrar manda,
  p. ej. con el kill-switch).
- ``configure(kill_switch_active=True)`` anula las entradas (LONG/SHORT) pendientes y, mientras siga activo,
  ``submit`` ignora las entradas nuevas (con aviso, como ``IbkrBroker``): no entra nada nuevo, tampoco lo enviado
  antes de activarlo. Los FLAT (pendientes o nuevos) se mantienen.
- Cantidades: una entrada (LONG/SHORT) cuya ``approved_quantity`` no es múltiplo del paso de cantidad del activo
  o no llega a su mínimo (``risk.quantity``, las mismas reglas que usa ``risk/``) lanza ``ValueError`` y no se
  guarda, igual que ``IbkrBroker``: así el backtest no compra fracciones que luego no se podrían ejecutar.
- ``fills(now)`` ejecuta cada orden pendiente en la APERTURA de la primera vela de su activo con
  ``timestamp > enviado_en`` y ``available_at <= now``. Si esa vela aún no se conoce, la orden sigue pendiente.
  Así la orden nunca se ejecuta con un precio conocido antes de decidir, y el hueco entre el cierre anterior y la
  apertura (gap) se paga entero.
  Si una ejecución lanza un error a mitad (p. ej. el estimador de costes), no se pierde nada: lo ya ejecutado se
  devuelve en el siguiente ``fills`` y lo que faltaba sigue pendiente.
- ``Fill.price`` = apertura bruta; ``Fill.costs`` = ``CostEstimator.estimate`` (aparte, se cuenta una sola vez).
- Sentido: LONG compra ``approved_quantity``, SHORT vende ``approved_quantity``, FLAT cierra TODA la posición que
  haya en el momento de la ejecución (si ya no hay posición, no hay ``Fill``).
- Varias órdenes (de activos distintos) se ejecutan en orden cronológico de su vela y, a igualdad, de envío.
- Contabilidad: compra → ``cash -= q·precio + costes``; venta → ``cash += q·precio − costes``.
  ``equity = cash + Σ cantidad·last_price`` (los cortos restan). ``last_price`` = cierre de la última vela conocida
  en ``now``. El cash puede quedar ligeramente negativo si una apertura con gap encarece una compra aprobada con
  el cierre anterior: se deja así (no se rechaza la orden) para no ocultar el efecto del gap.
- Pico = máximo de la equity observada (empieza en el cash inicial). Equity de inicio de día = equity del último
  ``state`` anterior al día UTC nuevo si fue hace ``DAY_START_MAX_GAP`` (4 días: cubre fines de semana y
  festivos) o menos; si no (primer ``state`` o parada larga), la del primer ``state`` del día. Con velas diarias
  hay un solo ``state`` por día: si se usara siempre el primero del día, la pérdida diaria (gap + caída de la
  sesión) saldría siempre 0 y ``max_daily_loss`` no saltaría nunca.
- Reloj: ``now`` de ``submit``/``fills``/``state`` nunca puede ir hacia atrás (``ValueError``). El simulador solo
  pide al lector datos con ``as_of = now`` y lanza ``LookAheadError`` si el lector devuelve una vela con
  ``available_at > now`` (lector defectuoso).
- Stops en el broker (decisión #29): cada entrada ejecutada deja una orden de stop viva (``proposal.stop_distance`` y
  ``proposal.stop_kind``), imitando la del broker real. Fijo: nivel = precio medio × (1 ∓ distancia). Trailing: el
  nivel sigue al mejor precio (máximo en largos, mínimo en cortos) visto en las velas ANTERIORES: dentro de una
  vela no se sabe si el máximo llegó antes que el mínimo, así que la vela solo mueve el nivel para las siguientes.
  Se ejecuta en la primera vela, desde la de entrada, cuyo rango toca el nivel: al nivel; con gap (si la vela abre
  ya más allá, p. ej. por debajo en un largo) a la APERTURA. Sale como un ``Fill`` normal en ``fills`` (con costes).
  Una orden pendiente de esa misma vela (p. ej. un FLAT) se ejecuta antes, en la apertura. El motor sigue
  comprobando el stop como respaldo y no duplica cierres: con la posición ya cerrada no propone nada ni el FLAT
  tardío ejecuta nada. Un FLAT, un split que deja la posición en 0 o cualquier cierre completo retira el stop.
  El kill-switch NO anula los stops (protegen); solo las entradas pendientes.
- Acciones corporativas (C3, opcional con ``actions``): el lector del simulador da precios REALES (sin ajustar),
  así que un split cambia el precio de golpe y hay que cambiar también la posición, como hace un broker real:
  - Split de ratio ``r``: cantidad × ``r``, precio medio / ``r`` (el valor no cambia). La cantidad se redondea
    hacia cero al paso del activo (``quantity_rules``; por defecto unidades enteras en acciones y ETF; el mínimo
    de orden no cuenta: es de órdenes, no de posiciones) y la fracción se cobra en efectivo ("cash in lieu") al
    último cierre anterior al ex-date ya convertido (sin costes).
  - Dividendo ``D``: ``cash += cantidad × D`` (una posición corta lo paga). Sin retenciones fiscales.
  - Se aplican en su ``effective_at`` (el ex-date), aunque nuestra fuente de datos se entere más tarde: el
    simulador hace de mundo real y un broker real convierte la posición ese mismo día. No es mirar al futuro: es la
    cuenta tal como se vería en el broker. Las estrategias sí esperan a ``available_at`` (lector ajustado).
    Van en orden cronológico con las ejecuciones (la acción con ``effective_at`` anterior o igual al
    ``timestamp`` de la vela de ejecución va antes).
  - Valoración: entre el ex-date y la primera vela posterior, el último cierre conocido aún es el de antes; se pasa
    a las unidades nuevas (÷ ratio, − dividendo) para que la equity no salte ni falsee el pico y el kill-switch.
  - Una orden pendiente que cruza un split se ejecuta con la cantidad convertida (``approved_quantity`` × ``r``,
    redondeada igual); si queda en 0 no se ejecuta.
  - Si alguien añade a la fuente, con el simulador ya en marcha, una acción con efecto ya pasado: el dividendo se
    calcula con la cantidad que había en el ex-date; un split da ``CorporateActionError`` si hubo ejecuciones
    posteriores a su efecto con posición en el ex-date (no se puede reconstruir sin inventar).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from core.config import load_config
from core.contracts import (
    Bar,
    Direction,
    Fill,
    Instrument,
    LookAheadError,
    PortfolioState,
    Position,
    RiskDecision,
    RiskVerdict,
    StopKind,
)
from core.interfaces import BarReader, CostEstimator
from core.stops import TrailTighten
from data.corporate_actions import (
    ADJUSTABLE_CLASSES,
    ActionKind,
    CorporateAction,
    CorporateActionError,
    CorporateActionSource,
    adjust_bars,
)
from execution.order_style import LIMIT, LOC, MARKET, MOC, ExecutionRecord, OrderStyle
from risk.quantity import QuantityRule, QuantityRules

_LOG = logging.getLogger(__name__)
_INITIAL_LOOKBACK = 8  # velas pedidas al lector en el primer intento al buscar la vela de ejecución
_ZERO_TOLERANCE = 1e-9  # cantidades por debajo (relativas a la posición previa) se consideran 0
DAY_START_MAX_GAP = timedelta(days=4)  # el último state sirve de base del día si no es más viejo que esto
_END_OF_TIME = datetime.max.replace(tzinfo=UTC)


@dataclass(slots=True)
class _PendingOrder:
    seq: int
    verdict: RiskVerdict
    submitted_at: datetime
    # S31: estilo de la orden. ``market`` = como siempre (apertura de la vela siguiente).
    style: str = MARKET
    ref_price: float | None = None  # último cierre al enviar (base del precio límite)
    limit: float | None = None
    bars_left: int = 0  # velas que aún puede esperar una limitada
    cursor: datetime | None = None  # última vela ya probada (la orden sigue con las posteriores)
    waited: int = 0
    first_open: float | None = None  # apertura de la primera vela tras el envío: lo que daría mercado
    resolved_bar: Bar | None = None
    exec_price: float | None = None
    partial: bool = False  # S38: cierra solo ``approved_quantity`` (salida parcial), no toda la posición


@dataclass(slots=True)
class _StopOrder:
    """Orden de stop viva de una posición (ver el docstring del módulo)."""

    distance: float
    trailing: bool
    extreme: float  # mejor precio visto (máximo en largos, mínimo en cortos); empieza en el precio medio
    first_ts: datetime  # primera vela (inclusive) en la que puede saltar: la de la entrada
    last_checked: datetime | None = None
    breakeven: bool = False  # S38: tras la primera salida parcial el nivel no baja del precio medio (largo)
    tighten: TrailTighten | None = None  # decisión #60: el trailing se acerca al ir ganando


@dataclass(slots=True)
class _Holding:
    quantity: float
    avg_price: float
    last_price: float


def _require_utc(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} debe llevar zona horaria (UTC)")


class SimBroker:
    """Simulador de broker para backtest y paper con precios históricos.

    ``reader``: lector point-in-time (``BarReader``). ``costs``: estimador de costes (``CostEstimator``,
    lo implementa ``risk.costs.CostModel``). ``initial_cash``: si es ``None`` se lee ``allocated_capital`` de
    ``config/risk_limits``; también es el capital asignado inicial hasta que el motor llame a ``configure``.
    ``quantity_rules``: paso y mínimo de cantidad por activo; si es ``None`` se leen de ``config/risk_limits``.
    ``actions``: fuente de acciones corporativas (``data.corporate_actions``); sin ella no se aplican splits ni
    dividendos a las posiciones. El ``reader`` debe dar precios SIN ajustar (los reales).
    ``broker_stops``: deja un stop vivo por entrada, como el broker real (decisión #29). ``False`` solo sirve para
    probar el respaldo del motor, o para que ``validation/`` mida el efecto del stop del broker.
    ``order_style`` (S31): órdenes limitadas / al cierre en vez de a mercado (``execution.order_style``). Modelo de
    llenado, prudente: una compra limitada a L se llena a la apertura si esta ya es <= L; si no, a L solo si la
    vela baja ESTRICTAMENTE por debajo de L (rozarlo no basta); la venta, al revés. Vive ``timeout_minutes`` (en
    velas: ``ceil(minutos / separación de velas)``, mínimo la vela de ejecución); luego se cancela o pasa a mercado
    (apertura de la vela siguiente). MOC llena al cierre de la primera vela tras el envío (su stop empieza en la
    vela siguiente); LOC, solo si ese cierre cumple el tope. Los stops y los cierres de stop nunca se limitan.
    Cada orden de ese estilo deja un ``ExecutionRecord`` (``take_execution_records``) con el ahorro frente a la
    apertura que habría dado mercado.
    """

    def __init__(
        self,
        reader: BarReader,
        costs: CostEstimator,
        *,
        initial_cash: float | None = None,
        quantity_rules: QuantityRules | None = None,
        actions: CorporateActionSource | None = None,
        broker_stops: bool = True,
        order_style: OrderStyle | None = None,
    ) -> None:
        if getattr(reader, "adjusted", False) is True:
            raise ValueError("el simulador debe ejecutar con precios reales: usa un lector SIN ajustar")
        if initial_cash is None:
            initial_cash = float(load_config("risk_limits")["allocated_capital"])
        if not (math.isfinite(initial_cash) and initial_cash > 0):
            raise ValueError("initial_cash debe ser un número positivo y finito")
        self._reader = reader
        self._costs = costs
        self._quantity_rules = quantity_rules if quantity_rules is not None else QuantityRules.from_config()
        self._cash = float(initial_cash)
        self._allocated_capital = float(initial_cash)
        self._kill_switch_active = False
        self._holdings: dict[Instrument, _Holding] = {}
        self._pending: list[_PendingOrder] = []
        self._next_seq = 0
        self._clock: datetime | None = None
        self._peak_equity = float(initial_cash)
        self._day: date | None = None
        self._day_start_equity = float(initial_cash)
        self._last_equity: float | None = None  # equity del último state (base del día siguiente)
        self._last_state_at: datetime | None = None
        self._equity_curve: list[tuple[datetime, float]] = []
        self._fill_history: list[Fill] = []
        self._actions = actions
        self._seen_actions: set[CorporateAction] = set()
        self._applied_actions: list[CorporateAction] = []
        self._unreported: list[Fill] = []
        self._stops: dict[Instrument, _StopOrder] = {}
        self._broker_stops = broker_stops
        self._style = order_style if order_style is not None else OrderStyle()
        self._exec_records: list[ExecutionRecord] = []

    # ------------------------------------------------------------------ interfaz Broker

    def submit(self, verdict: RiskVerdict, now: datetime) -> None:
        """Deja la orden pendiente; se ejecutará en la apertura de la vela siguiente.

        BLOCK no hace nada; con el kill-switch activo una entrada (LONG/SHORT) se ignora (con aviso); una orden
        para un activo que ya tiene otra pendiente se ignora (con aviso), salvo un FLAT, que anula las entradas
        pendientes de ese activo.
        """
        self._advance_clock(now)
        if verdict.decision is RiskDecision.BLOCK:
            return
        if verdict.proposal.direction is not Direction.FLAT and verdict.approved_quantity <= 0:
            return  # nada que comprar o vender
        if self._kill_switch_active and verdict.proposal.direction is not Direction.FLAT:
            _LOG.warning("orden ignorada (%s): kill-switch activo", verdict.proposal.instrument.symbol)
            return  # segunda barrera tras risk/: con el kill-switch activo no entra nada nuevo (como IbkrBroker)
        instrument = verdict.proposal.instrument
        same = [order for order in self._pending if order.verdict.proposal.instrument == instrument]
        if verdict.proposal.direction is Direction.FLAT and same:
            if any(order.verdict.proposal.direction is Direction.FLAT for order in same):
                return  # ya hay un cierre pendiente
            _LOG.warning("FLAT de %s anula %d entrada(s) pendiente(s)", instrument.symbol, len(same))
            self._pending = [order for order in self._pending if order.verdict.proposal.instrument != instrument]
        elif same:
            _LOG.warning("orden ignorada: %s ya tiene una orden pendiente (evita duplicados)", instrument.symbol)
            return
        if verdict.proposal.direction is not Direction.FLAT and not self._quantity_rules.accepts(
            instrument, verdict.approved_quantity
        ):
            rule = self._quantity_rules.rule_for(instrument)
            raise ValueError(
                f"{instrument.symbol}: {verdict.approved_quantity:g} no cumple paso {rule.step:g} y mínimo "
                f"{rule.min_quantity:g} (el broker real la rechazaría)"
            )
        order = _PendingOrder(self._next_seq, verdict, now)
        self._next_seq += 1
        self._apply_style(order, now)
        self._pending.append(order)

    def submit_partial(self, verdict: RiskVerdict, now: datetime) -> None:
        """Salida parcial (S38): cierra ``approved_quantity`` de la posición (``direction`` FLAT) sin tocar el resto
        ni su stop. Se ejecuta como cualquier cierre; un cierre total pendiente o una orden ya viva en el activo
        la descarta (con aviso)."""
        self._advance_clock(now)
        instrument = verdict.proposal.instrument
        if verdict.proposal.direction is not Direction.FLAT or verdict.approved_quantity <= 0:
            raise ValueError("submit_partial: hace falta un FLAT con cantidad positiva")
        if any(o.verdict.proposal.instrument == instrument for o in self._pending):
            _LOG.warning("salida parcial ignorada: %s ya tiene una orden pendiente", instrument.symbol)
            return
        order = _PendingOrder(self._next_seq, verdict, now, partial=True)
        self._next_seq += 1
        self._apply_style(order, now)
        self._pending.append(order)

    def move_stop_to_breakeven(self, instrument: Instrument) -> bool:
        """S38: sube (largo) o baja (corto) el stop vivo, como mínimo, al precio medio. ``False`` si no hay stop."""
        stop = self._stops.get(instrument)
        if stop is None or instrument not in self._holdings:
            return False
        stop.breakeven = True
        return True

    def trail_stop(self, instrument: Instrument) -> bool:
        """Decisión #50: el stop vivo pasa a trailing (misma distancia) desde el último precio, sin bajar (largo) de la
        entrada. ``False`` si no hay stop."""
        stop = self._stops.get(instrument)
        holding = self._holdings.get(instrument)
        if stop is None or holding is None:
            return False
        if stop.trailing:  # ya seguía al precio: conserva el mejor nivel alcanzado, nunca retrocede
            better = max if holding.quantity > 0 else min
            stop.extreme = better(stop.extreme, holding.last_price)
        else:
            stop.extreme = holding.last_price  # era fijo: sigue al precio desde ahora
        stop.trailing = True
        stop.breakeven = True
        return True

    def tighten_trail(self, instrument: Instrument, tighten: TrailTighten) -> None:
        """Decisión #60: desde ahora el trailing de esta posición se acerca al precio según gana."""
        stop = self._stops.get(instrument)
        if stop is not None and stop.trailing and stop.tighten is None:
            stop.tighten = tighten

    def take_execution_records(self) -> list[ExecutionRecord]:
        """Registros de ahorro de ejecución (S31) desde la última llamada; el motor los pasa al diario."""
        out, self._exec_records = self._exec_records, []
        return out

    def _bar_spacing(self, instrument: Instrument, now: datetime) -> timedelta | None:
        bars = sorted(self._read(instrument, now, _INITIAL_LOOKBACK), key=lambda b: b.timestamp)
        gaps = [b.timestamp - a.timestamp for a, b in zip(bars, bars[1:], strict=False) if b.timestamp > a.timestamp]
        return min(gaps) if gaps else None

    def _apply_style(self, order: _PendingOrder, now: datetime) -> None:
        """Decide si la orden va a mercado, limitada o al cierre y fija su precio límite (S31)."""
        if not self._style.enabled:
            return
        proposal = order.verdict.proposal
        instrument = proposal.instrument
        is_exit = proposal.direction is Direction.FLAT
        spacing = self._bar_spacing(instrument, now)
        style = self._style.plan(instrument, is_exit=is_exit, spacing=spacing)
        known = self._read(instrument, now, 1)
        if style == MARKET or not known:
            return  # sin precio de referencia no hay límite que poner: a mercado, como siempre
        order.style = style
        order.ref_price = known[-1].close
        side = self._side(order)
        if style == LIMIT:
            order.limit = self._style.limit_price(side, order.ref_price)
            lifetime = timedelta(minutes=self._style.limit.timeout_minutes)
            order.bars_left = max(1, math.ceil(lifetime / spacing)) if spacing else 1
        elif style == LOC:
            order.limit = self._style.close_limit(side, order.ref_price)

    def _side(self, order: _PendingOrder) -> int:
        direction = order.verdict.proposal.direction
        if direction is Direction.LONG:
            return 1
        if direction is Direction.SHORT:
            return -1
        holding = self._holdings.get(order.verdict.proposal.instrument)
        return -1 if holding is not None and holding.quantity > 0 else 1

    def fills(self, now: datetime) -> list[Fill]:
        """Ejecuta las órdenes cuya vela de ejecución ya se conoce en ``now`` y devuelve sus ``Fill``."""
        self._advance_clock(now)
        executed: list[Fill] = self._unreported  # ejecutadas en un fills() anterior que se cortó con un error
        self._unreported = []
        ready: list[tuple[datetime, int, _PendingOrder, Bar]] = []
        still_pending: list[_PendingOrder] = []
        self._resolve_styles(now)
        for order in self._pending:
            if order.style != MARKET and order.resolved_bar is None:
                still_pending.append(order)  # limitada / al cierre que aún no se ha resuelto
                continue
            bar = order.resolved_bar or self._execution_bar(
                order.verdict.proposal.instrument, order.cursor or order.submitted_at, now
            )
            if bar is None:
                still_pending.append(order)
            else:
                ready.append((bar.timestamp, order.seq, order, bar))
        self._pending = still_pending
        ready.sort(key=lambda item: (item[0], item[1]))

        actions = self._new_actions(now, extra={item[2].verdict.proposal.instrument for item in ready})
        done = 0
        try:
            for _, _, order, bar in ready:
                while actions and actions[0].effective_at <= bar.timestamp:
                    self._run_stops(now, executed, before=actions[0].effective_at, only=actions[0].instrument)
                    self._apply_action(actions[0], now)
                    actions.pop(0)
                # Los stops de las velas anteriores a la de esta orden saltaron antes que ella.
                self._run_stops(now, executed, before=bar.timestamp, only=order.verdict.proposal.instrument)
                fill = self._execute(order, bar, now)
                done += 1
                if fill is not None:
                    executed.append(fill)
                    self._fill_history.append(fill)
            while actions:
                self._run_stops(now, executed, before=actions[0].effective_at, only=actions[0].instrument)
                self._apply_action(actions[0], now)
                actions.pop(0)
            self._run_stops(now, executed)
        except Exception:
            # Un error a mitad (p. ej. un estimador de costes que falla) no puede perder nada: lo ya ejecutado se
            # entrega en el siguiente fills(), lo que faltaba sigue pendiente y las acciones sin aplicar, también.
            self._unreported = executed
            self._pending = [item[2] for item in ready[done:]] + self._pending
            self._seen_actions.difference_update(actions)
            raise
        executed.sort(key=lambda f: f.filled_at)  # estable: a igual hora, el orden de ejecución
        return executed

    def state(self, now: datetime) -> PortfolioState:
        """Foto de la cuenta en ``now`` (posiciones valoradas al último cierre conocido)."""
        self._advance_clock(now)
        for action in self._new_actions(now, extra=set()):
            self._apply_action(action, now)
        positions: list[Position] = []
        market_value = 0.0
        for instrument, holding in self._holdings.items():
            known = self._read(instrument, now, 1)
            if known:
                holding.last_price = self._value_price(known[-1], now)
            market_value += holding.quantity * holding.last_price
            positions.append(Position(instrument, holding.quantity, holding.avg_price, holding.last_price))
        equity = self._cash + market_value

        self._peak_equity = max(self._peak_equity, equity)
        today = now.astimezone(UTC).date()
        if self._day != today:
            self._day = today
            recent = self._last_state_at is not None and now - self._last_state_at <= DAY_START_MAX_GAP
            self._day_start_equity = self._last_equity if recent and self._last_equity is not None else equity
        self._last_equity = equity
        self._last_state_at = now
        if self._equity_curve and self._equity_curve[-1][0] == now:
            self._equity_curve[-1] = (now, equity)
        else:
            self._equity_curve.append((now, equity))

        return PortfolioState(
            as_of=now,
            allocated_capital=self._allocated_capital,
            cash=self._cash,
            equity=equity,
            peak_equity=self._peak_equity,
            day_start_equity=self._day_start_equity,
            positions=tuple(sorted(positions, key=lambda p: (p.instrument.symbol, p.instrument.asset_class))),
            kill_switch_active=self._kill_switch_active,
        )

    def configure(self, *, allocated_capital: float, kill_switch_active: bool) -> None:
        """Fija el capital asignado (base de los tamaños, no cambia el cash) y la copia del kill-switch.

        Con el kill-switch activo se anulan las entradas pendientes (los FLAT pendientes siguen).
        """
        if not (math.isfinite(allocated_capital) and allocated_capital > 0):
            raise ValueError("allocated_capital debe ser un número positivo y finito")
        self._allocated_capital = float(allocated_capital)
        self._kill_switch_active = bool(kill_switch_active)
        if self._kill_switch_active:
            cancelled = [o for o in self._pending if o.verdict.proposal.direction is not Direction.FLAT]
            if cancelled:
                _LOG.warning("kill-switch activo: se anulan %d entrada(s) pendiente(s)", len(cancelled))
                self._pending = [o for o in self._pending if o.verdict.proposal.direction is Direction.FLAT]

    # ------------------------------------------------------------------ extras para el motor y validation/

    def settle_delisting(
        self, instrument: Instrument, price_for: Callable[[float], float], now: datetime
    ) -> Fill | None:
        """Deslistado (S13): cierra la posición a ``price_for(último precio)`` sin costes (no hay mercado: es el
        pago o el último precio) y anula sus órdenes pendientes. ``None`` si no había posición."""
        self._advance_clock(now)
        self._pending = [o for o in self._pending if o.verdict.proposal.instrument != instrument]
        holding = self._holdings.get(instrument)
        if holding is None or holding.quantity == 0:
            return None
        known = self._read(instrument, now, 1)
        last = self._value_price(known[-1], now) if known else holding.last_price
        price = price_for(last)
        quantity = -holding.quantity
        self._cash -= quantity * price
        self._apply_to_holding(instrument, holding, holding.quantity, quantity, price)
        fill = Fill(instrument=instrument, filled_at=now, quantity=quantity, price=price, costs=0.0)
        self._fill_history.append(fill)
        return fill

    def pending_instruments(self) -> frozenset[Instrument]:
        """Activos con alguna orden aún sin ejecutar (el motor lo usa para soltar órdenes que ya no existen)."""
        return frozenset(order.verdict.proposal.instrument for order in self._pending)

    @property
    def pending_orders(self) -> tuple[RiskVerdict, ...]:
        """Órdenes enviadas que aún no se han ejecutado (para evitar duplicar entradas en el motor)."""
        return tuple(order.verdict for order in self._pending)

    @property
    def stop_orders(self) -> dict[Instrument, tuple[StopKind, float, float]]:
        """Stops vivos: activo → (tipo, distancia, nivel actual). El nivel sale del precio medio (fijo) o del mejor
        precio visto (trailing)."""
        return {
            instrument: (
                StopKind.TRAILING if stop.trailing else StopKind.FIXED,
                stop.distance,
                self._stop_level(stop, self._holdings[instrument]),
            )
            for instrument, stop in self._stops.items()
            if instrument in self._holdings
        }

    @property
    def equity_curve(self) -> list[tuple[datetime, float]]:
        """Equity en cada ``state`` (formato que espera ``validation/``). Copia: modificarla no afecta al broker."""
        return list(self._equity_curve)

    @property
    def fill_history(self) -> list[Fill]:
        """Todas las ejecuciones desde el inicio, en orden."""
        return list(self._fill_history)

    @property
    def applied_actions(self) -> list[CorporateAction]:
        """Splits y dividendos aplicados a posiciones, en el orden en que se aplicaron."""
        return list(self._applied_actions)

    # ------------------------------------------------------------------ internos

    def _advance_clock(self, now: datetime) -> None:
        _require_utc("now", now)
        if self._clock is not None and now < self._clock:
            raise ValueError(f"el reloj no puede retroceder: {now.isoformat()} < {self._clock.isoformat()}")
        self._clock = now

    def _read(self, instrument: Instrument, now: datetime, count: int) -> list[Bar]:
        bars = self._reader.latest(instrument, as_of=now, count=count)
        for bar in bars:
            if bar.available_at > now:
                raise LookAheadError(
                    f"el lector devolvió una vela de {instrument.symbol} disponible en "
                    f"{bar.available_at.isoformat()} con ahora = {now.isoformat()}"
                )
            if bar.instrument != instrument:
                raise ValueError(f"el lector devolvió velas de {bar.instrument.symbol} al pedir {instrument.symbol}")
        return bars

    def _execution_bar(self, instrument: Instrument, submitted_at: datetime, now: datetime) -> Bar | None:
        """Primera vela con ``timestamp > submitted_at`` conocida en ``now`` (o ``None``)."""
        count = _INITIAL_LOOKBACK
        while True:
            bars = self._read(instrument, now, count)
            if not bars:
                return None
            candidates = [b for b in bars if b.timestamp > submitted_at]
            reached_submission = min(b.timestamp for b in bars) <= submitted_at
            if reached_submission or len(bars) < count:
                return min(candidates, key=lambda b: b.timestamp) if candidates else None
            count *= 2

    def _resolve_styles(self, now: datetime) -> None:
        """S31: resuelve las órdenes limitadas / al cierre con las velas nuevas conocidas en ``now``."""
        kept: list[_PendingOrder] = []
        for order in self._pending:
            if order.style == MARKET or order.resolved_bar is not None or not self._resolve(order, now):
                kept.append(order)
        self._pending = kept

    @staticmethod
    def _limit_fill(order: _PendingOrder, side: int, bar: Bar) -> float | None:
        """Precio al que se llena una limitada en ``bar`` (modelo prudente, ver el docstring de la clase)."""
        limit = order.limit
        assert limit is not None
        if side > 0:
            return bar.open if bar.open <= limit else (limit if bar.low < limit else None)
        return bar.open if bar.open >= limit else (limit if bar.high > limit else None)

    def _resolve(self, order: _PendingOrder, now: datetime) -> bool:
        """Avanza una orden con estilo por las velas nuevas. ``True`` si se cancela (hay que quitarla)."""
        instrument = order.verdict.proposal.instrument
        start = (order.cursor or order.submitted_at) + timedelta(microseconds=1)
        side = self._side(order)
        for bar in self._bars_from(instrument, start, now):
            if bar.timestamp <= order.submitted_at:
                continue
            if order.first_open is None:
                order.first_open = bar.open
            if order.style == MOC:
                order.resolved_bar, order.exec_price = bar, bar.close
                return False
            if order.style == LOC:
                assert order.limit is not None
                ok = bar.close <= order.limit if side > 0 else bar.close >= order.limit
                if ok:
                    order.resolved_bar, order.exec_price = bar, bar.close
                    return False
                self._record(order, bar.timestamp, side, "loc_cancelled", None)
                return True
            price = self._limit_fill(order, side, bar)
            if price is not None:
                order.resolved_bar, order.exec_price = bar, price
                return False
            order.cursor = bar.timestamp
            order.waited += 1
            order.bars_left -= 1
            if order.bars_left <= 0:
                if self._style.limit.on_timeout == "market":
                    order.style = MARKET  # sigue pendiente: a mercado en la apertura de la vela siguiente
                    return False
                self._record(order, bar.timestamp, side, "limit_cancelled", None)
                return True
        return False

    def _record(
        self, order: _PendingOrder, at: datetime, side: int, kind: str, price: float | None, qty: float = 0.0
    ) -> None:
        reference = order.first_open or order.ref_price
        quantity = qty or order.verdict.approved_quantity
        if reference is None or quantity <= 0:
            return
        if kind in ("moc", "loc") and price is not None:
            reference = price  # el ahorro de entrar en la subasta de cierre no se puede medir con velas
        self._exec_records.append(
            ExecutionRecord(at, order.verdict.proposal.instrument, side, quantity, kind, reference, price, order.waited)
        )

    def _execute(self, order: _PendingOrder, bar: Bar, now: datetime) -> Fill | None:
        proposal = order.verdict.proposal
        instrument = proposal.instrument
        holding = self._holdings.get(instrument)
        current = holding.quantity if holding is not None else 0.0

        if proposal.direction is Direction.FLAT and order.partial:
            size = order.verdict.approved_quantity
            ratio = self._split_ratio(instrument, order.submitted_at, bar, now)
            if ratio != 1.0:
                size = self._quantity_rules.round_down(instrument, size * ratio)
            size = min(size, abs(current))
            quantity = -math.copysign(size, current) if size > 0 else 0.0
        elif proposal.direction is Direction.FLAT:
            quantity = -current
        else:
            size = order.verdict.approved_quantity
            ratio = self._split_ratio(instrument, order.submitted_at, bar, now)
            if ratio != 1.0:  # sin split, la cantidad aprobada por risk/ se respeta tal cual
                size = self._quantity_rules.round_down(instrument, size * ratio)
            if size <= 0:
                _LOG.warning("orden de %s anulada: tras el split la cantidad queda en 0", instrument.symbol)
                return None
            quantity = size if proposal.direction is Direction.LONG else -size
        if quantity == 0:
            return None  # FLAT sin posición en el momento de ejecutar

        price = order.exec_price if order.exec_price is not None else bar.open
        costs = float(self._costs.estimate(instrument, quantity, price))  # con signo: + compra, − venta (S8)
        if not (math.isfinite(costs) and costs >= 0):  # NaN dejaría cash y equity en NaN y el drawdown en 0
            raise ValueError(f"el estimador devolvió costes negativos o no finitos ({costs})")
        self._cash -= quantity * price + costs
        self._apply_to_holding(instrument, holding, current, quantity, price)
        after = self._holdings.get(instrument)
        if after is None:
            self._stops.pop(instrument, None)  # posición cerrada: su stop ya no tiene nada que proteger
        elif proposal.direction is not Direction.FLAT and self._broker_stops:
            # Entrada: el stop vive desde la vela de ejecución (y sustituye al anterior si se amplía la posición).
            self._stops[instrument] = _StopOrder(
                distance=proposal.stop_distance,
                trailing=proposal.stop_kind is StopKind.TRAILING,
                extreme=after.avg_price,
                # MOC: se llena al cierre, así que el stop solo cuenta desde la vela siguiente.
                first_ts=bar.timestamp + timedelta(microseconds=1) if order.style == MOC else bar.timestamp,
            )
        if order.style != MARKET or order.limit is not None:
            side = 1 if quantity > 0 else -1
            kind = order.style if order.style in (MOC, LOC) else ("limit" if order.style == LIMIT else "limit_market")
            self._record(order, bar.timestamp, side, kind, price, abs(quantity))
        return Fill(instrument=instrument, filled_at=bar.timestamp, quantity=quantity, price=price, costs=costs)

    # ------------------------------------------------------------------ stops en el broker

    @staticmethod
    def _stop_level(stop: _StopOrder, holding: _Holding) -> float:
        long = holding.quantity > 0
        if stop.trailing:
            base = max(holding.avg_price, stop.extreme) if long else min(holding.avg_price, stop.extreme)
        else:
            base = holding.avg_price
        distance = stop.distance
        if stop.trailing and stop.tighten is not None:
            distance = stop.tighten.distance(distance, base / holding.avg_price, long=long)
        level = base * (1 - distance) if long else base * (1 + distance)
        if stop.breakeven:  # S38: tras la primera salida parcial, nunca peor que el precio medio
            level = max(level, holding.avg_price) if long else min(level, holding.avg_price)
        return level

    def _bars_from(self, instrument: Instrument, start: datetime, now: datetime) -> list[Bar]:
        """Velas conocidas en ``now`` con ``timestamp >= start``, en orden."""
        count = _INITIAL_LOOKBACK
        while True:
            bars = self._read(instrument, now, count)
            if not bars:
                return []
            ordered = sorted(bars, key=lambda b: b.timestamp)
            if ordered[0].timestamp < start or len(bars) < count:
                return [b for b in ordered if b.timestamp >= start]
            count *= 2

    def _run_stops(
        self, now: datetime, executed: list[Fill], *, before: datetime | None = None, only: Instrument | None = None
    ) -> None:
        """Comprueba los stops vivos contra las velas nuevas (``timestamp < before`` si se da) y ejecuta los que
        saltan; los ``Fill`` se añaden a ``executed``."""
        for instrument in sorted(self._stops, key=lambda i: (i.symbol, i.asset_class)):
            if only is not None and instrument != only:
                continue
            stop = self._stops[instrument]
            holding = self._holdings.get(instrument)
            if holding is None:
                del self._stops[instrument]
                continue
            start = stop.first_ts if stop.last_checked is None else stop.last_checked + timedelta(microseconds=1)
            for bar in self._bars_from(instrument, start, now):
                if before is not None and bar.timestamp >= before:
                    break
                long = holding.quantity > 0
                level = self._stop_level(stop, holding)
                price: float | None = None
                if long:
                    price = bar.open if bar.open <= level else (level if bar.low <= level else None)
                else:
                    price = bar.open if bar.open >= level else (level if bar.high >= level else None)
                if price is not None:
                    fill = self._close_by_stop(instrument, holding, price, bar)
                    executed.append(fill)
                    self._fill_history.append(fill)
                    del self._stops[instrument]
                    break
                # No saltó: el máximo (o mínimo) de esta vela solo cuenta para las siguientes.
                stop.extreme = max(stop.extreme, bar.high) if long else min(stop.extreme, bar.low)
                stop.last_checked = bar.timestamp

    def _close_by_stop(self, instrument: Instrument, holding: _Holding, price: float, bar: Bar) -> Fill:
        quantity = -holding.quantity
        costs = float(self._costs.estimate(instrument, quantity, price))
        if not (math.isfinite(costs) and costs >= 0):
            raise ValueError(f"el estimador devolvió costes negativos o no finitos ({costs})")
        self._cash -= quantity * price + costs
        self._apply_to_holding(instrument, holding, holding.quantity, quantity, price)
        _LOG.info("stop de %s ejecutado: %+g a %g", instrument.symbol, quantity, price)
        return Fill(instrument=instrument, filled_at=bar.timestamp, quantity=quantity, price=price, costs=costs)

    # ------------------------------------------------------------------ acciones corporativas

    def _world_actions(self, instrument: Instrument, now: datetime) -> list[CorporateAction]:
        """Acciones del activo que YA OCURRIERON en ``now`` (``effective_at <= now``), se supieran o no.

        El simulador hace de mundo real: un broker convierte la posición el mismo ex-date aunque nuestra fuente de
        datos se entere más tarde. No es mirar al futuro: lo que ve el motor es la cuenta tal como la vería en el
        broker real ese día. Las estrategias, en cambio, solo ven lo ya conocido (``AdjustedReader``).
        """
        if self._actions is None:
            return []
        occurred = [a for a in self._actions.actions(instrument, as_of=_END_OF_TIME) if a.effective_at <= now]
        for action in occurred:
            if action.instrument != instrument:
                raise ValueError(
                    f"la fuente devolvió una acción de {action.instrument.symbol} pidiendo {instrument.symbol}"
                )
        return sorted(occurred, key=lambda a: (a.effective_at, a.kind.value))

    def _new_actions(self, now: datetime, *, extra: set[Instrument]) -> list[CorporateAction]:
        """Acciones ya ocurridas que aún no se han tratado, de los activos que importan (con posición, alguna vez
        operados o con orden que se va a ejecutar ahora), ordenadas por ``effective_at``.

        Se recuerda cada acción tratada (no un cursor de tiempo): así una acción añadida a la fuente con efecto ya
        pasado no se pierde en silencio.
        """
        if self._actions is None:
            return []
        found: list[CorporateAction] = []
        traded = {f.instrument for f in self._fill_history}
        for instrument in sorted(set(self._holdings) | traded | extra, key=lambda i: (i.symbol, i.asset_class)):
            found += [a for a in self._world_actions(instrument, now) if a not in self._seen_actions]
        self._seen_actions.update(found)
        return sorted(found, key=lambda a: (a.effective_at, a.instrument.symbol, a.kind.value))

    def _split_ratio(self, instrument: Instrument, submitted_at: datetime, bar: Bar, now: datetime) -> float:
        """Producto de los splits con efecto entre el envío y la vela de ejecución (1 si no hay)."""
        ratio = 1.0
        for action in self._world_actions(instrument, now):
            if action.kind is ActionKind.SPLIT and submitted_at < action.effective_at <= bar.timestamp:
                ratio *= action.value
        return ratio

    def _value_price(self, last: Bar, now: datetime) -> float:
        """Precio para valorar la posición: el último cierre real, pasado a las unidades de hoy si desde entonces
        hubo un split o un dividendo (entre el ex-date y la primera vela posterior el cierre conocido aún es el de
        antes; sin esto la posición ya convertida se valoraría ×ratio y falsearía equity, pico y kill-switch)."""
        if self._actions is None or last.instrument.asset_class not in ADJUSTABLE_CLASSES:
            return last.close
        later = [a for a in self._world_actions(last.instrument, now) if a.effective_at > last.timestamp]
        return adjust_bars([last], later)[0].close if later else last.close

    def _price_before(self, action: CorporateAction, now: datetime, fallback: float) -> float:
        """Último cierre real anterior al ``effective_at`` de ``action``, pasado a las unidades de justo antes de
        ella (si entre esa vela y la acción hubo otras). ``fallback`` si no se conoce ninguna vela anterior."""
        instrument = action.instrument
        before = [b for b in self._read(instrument, now, _INITIAL_LOOKBACK) if b.timestamp < action.effective_at]
        if not before:
            return fallback
        last = before[-1]
        between = [
            a for a in self._world_actions(instrument, now) if last.timestamp < a.effective_at < action.effective_at
        ]
        return adjust_bars([last], between)[0].close if between else last.close

    def _apply_action(self, action: CorporateAction, now: datetime) -> None:
        instrument = action.instrument
        holding = self._holdings.get(instrument)
        after_ex = sum(
            f.quantity for f in self._fill_history if f.instrument == instrument and f.filled_at > action.effective_at
        )
        if action.kind is ActionKind.DIVIDEND:
            held = (holding.quantity if holding is not None else 0.0) - after_ex
            if held != 0:
                self._cash += held * action.value
                self._applied_actions.append(action)
                _LOG.info("dividendo de %s: %g × %g = %g", instrument.symbol, held, action.value, held * action.value)
            return
        held_at_ex = (holding.quantity if holding is not None else 0.0) - after_ex
        if held_at_ex == 0:
            return  # no había posición en el ex-date: lo comprado después ya va en unidades nuevas
        if after_ex != 0 or holding is None:
            # Solo pasa si alguien añade a la fuente un split con efecto ya pasado mientras el simulador corre.
            raise CorporateActionError(
                f"split de {instrument.symbol} con efecto {action.effective_at.isoformat()} añadido después de "
                "ejecutar órdenes posteriores a su efecto: el simulador no puede reconstruir la posición"
            )
        ratio = action.value
        quantity = holding.quantity * ratio
        # Precio de la fracción: el último cierre antes del ex-date (``last_price`` puede ser la apertura de una
        # compra ejecutada en este mismo fills() o un cierre más antiguo si no hubo ``state`` entre medias).
        price = self._price_before(action, now, holding.last_price) / ratio
        # La posición se redondea solo al PASO: el mínimo es de órdenes, no de posiciones (un broker real conserva
        # 3 acciones aunque el mínimo de orden sea 10).
        step = self._quantity_rules.rule_for(instrument).step
        lot = QuantityRule(step=step, min_quantity=step)
        whole = lot.round_down(quantity) if quantity > 0 else -lot.round_down(-quantity)
        self._cash += (quantity - whole) * price  # fracción por debajo del paso, en efectivo (cash in lieu)
        quantity = whole
        self._applied_actions.append(action)
        _LOG.info("split %g de %s: %g → %g", ratio, instrument.symbol, holding.quantity, quantity)
        stop = self._stops.get(instrument)
        if quantity == 0:
            del self._holdings[instrument]
            self._stops.pop(instrument, None)
            return
        if stop is not None:
            stop.extreme /= ratio  # el mejor precio visto pasa a las unidades nuevas, como el precio medio
        holding.quantity = quantity
        holding.avg_price /= ratio
        holding.last_price = price

    def _apply_to_holding(
        self, instrument: Instrument, holding: _Holding | None, current: float, quantity: float, price: float
    ) -> None:
        new_quantity = current + quantity
        if abs(new_quantity) <= _ZERO_TOLERANCE * max(1.0, abs(current)):
            self._holdings.pop(instrument, None)
            return
        if holding is None or current == 0:
            self._holdings[instrument] = _Holding(new_quantity, price, price)
            return
        if (current > 0) == (quantity > 0):  # amplía: precio medio ponderado
            holding.avg_price = (current * holding.avg_price + quantity * price) / new_quantity
        elif (current > 0) != (new_quantity > 0):  # se da la vuelta: el resto abre a este precio
            holding.avg_price = price
        # si solo reduce, el precio medio no cambia
        holding.quantity = new_quantity
        holding.last_price = price
