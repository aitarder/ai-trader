"""Broker simulado (S3): cumple ``core.interfaces.Broker`` con el mismo contrato que el broker real.

Reglas (las del docstring de ``Broker`` en ``core/interfaces.py``, más las decisiones propias del simulador):

- ``submit`` no ejecuta: guarda la orden como pendiente junto con el instante de envío. BLOCK no hace nada.
  Si el activo ya tiene una orden pendiente, la nueva se ignora con un aviso en el log (evita entradas duplicadas
  cuando el motor vuelve a decidir antes de que se conozca la vela de ejecución; mismo criterio que ``IbkrBroker``).
  Excepción: un FLAT nunca se descarta; anula las entradas pendientes de ese activo y queda él solo (cerrar manda,
  p. ej. con el kill-switch).
- ``configure(kill_switch_active=True)`` anula las entradas (LONG/SHORT) pendientes: con el kill-switch activo no
  entra nada nuevo, tampoco lo enviado antes de activarlo. Los FLAT pendientes se mantienen.
- Cantidades: una entrada (LONG/SHORT) cuya ``approved_quantity`` no es múltiplo del paso de cantidad del activo
  o no llega a su mínimo (``risk.quantity``, las mismas reglas que usa ``risk/``) lanza ``ValueError`` y no se
  guarda, igual que ``IbkrBroker``: así el backtest no compra fracciones que luego no se podrían ejecutar.
- ``fills(now)`` ejecuta cada orden pendiente en la APERTURA de la primera vela de su activo con
  ``timestamp > enviado_en`` y ``available_at <= now``. Si esa vela aún no se conoce, la orden sigue pendiente.
  Así la orden nunca se ejecuta con un precio conocido antes de decidir, y el hueco entre el cierre anterior y la
  apertura (gap) se paga entero.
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
- No simula stops: el contrato no los incluye; cerrar posiciones es tarea del motor (FLAT).
"""

from __future__ import annotations

import logging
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
)
from core.interfaces import BarReader, CostEstimator
from risk.quantity import QuantityRules

_LOG = logging.getLogger(__name__)
_INITIAL_LOOKBACK = 8  # velas pedidas al lector en el primer intento al buscar la vela de ejecución
_ZERO_TOLERANCE = 1e-9  # cantidades por debajo (relativas a la posición previa) se consideran 0
DAY_START_MAX_GAP = timedelta(days=4)  # el último state sirve de base del día si no es más viejo que esto


@dataclass(slots=True)
class _PendingOrder:
    seq: int
    verdict: RiskVerdict
    submitted_at: datetime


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
    """

    def __init__(
        self,
        reader: BarReader,
        costs: CostEstimator,
        *,
        initial_cash: float | None = None,
        quantity_rules: QuantityRules | None = None,
    ) -> None:
        if initial_cash is None:
            initial_cash = float(load_config("risk_limits")["allocated_capital"])
        if not initial_cash > 0:
            raise ValueError("initial_cash debe ser positivo")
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

    # ------------------------------------------------------------------ interfaz Broker

    def submit(self, verdict: RiskVerdict, now: datetime) -> None:
        """Deja la orden pendiente; se ejecutará en la apertura de la vela siguiente.

        BLOCK no hace nada; una orden para un activo que ya tiene otra pendiente se ignora (con aviso), salvo un
        FLAT, que anula las entradas pendientes de ese activo.
        """
        self._advance_clock(now)
        if verdict.decision is RiskDecision.BLOCK:
            return
        if verdict.proposal.direction is not Direction.FLAT and verdict.approved_quantity <= 0:
            return  # nada que comprar o vender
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
        self._pending.append(_PendingOrder(self._next_seq, verdict, now))
        self._next_seq += 1

    def fills(self, now: datetime) -> list[Fill]:
        """Ejecuta las órdenes cuya vela de ejecución ya se conoce en ``now`` y devuelve sus ``Fill``."""
        self._advance_clock(now)
        ready: list[tuple[datetime, int, _PendingOrder, Bar]] = []
        still_pending: list[_PendingOrder] = []
        for order in self._pending:
            bar = self._execution_bar(order.verdict.proposal.instrument, order.submitted_at, now)
            if bar is None:
                still_pending.append(order)
            else:
                ready.append((bar.timestamp, order.seq, order, bar))
        self._pending = still_pending
        ready.sort(key=lambda item: (item[0], item[1]))

        executed: list[Fill] = []
        for _, _, order, bar in ready:
            fill = self._execute(order, bar)
            if fill is not None:
                executed.append(fill)
        self._fill_history.extend(executed)
        return executed

    def state(self, now: datetime) -> PortfolioState:
        """Foto de la cuenta en ``now`` (posiciones valoradas al último cierre conocido)."""
        self._advance_clock(now)
        positions: list[Position] = []
        market_value = 0.0
        for instrument, holding in self._holdings.items():
            known = self._read(instrument, now, 1)
            if known:
                holding.last_price = known[-1].close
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
        if not allocated_capital > 0:
            raise ValueError("allocated_capital debe ser positivo")
        self._allocated_capital = float(allocated_capital)
        self._kill_switch_active = bool(kill_switch_active)
        if self._kill_switch_active:
            cancelled = [o for o in self._pending if o.verdict.proposal.direction is not Direction.FLAT]
            if cancelled:
                _LOG.warning("kill-switch activo: se anulan %d entrada(s) pendiente(s)", len(cancelled))
                self._pending = [o for o in self._pending if o.verdict.proposal.direction is Direction.FLAT]

    # ------------------------------------------------------------------ extras para el motor y validation/

    def pending_instruments(self) -> frozenset[Instrument]:
        """Activos con alguna orden aún sin ejecutar (el motor lo usa para soltar órdenes que ya no existen)."""
        return frozenset(order.verdict.proposal.instrument for order in self._pending)

    @property
    def pending_orders(self) -> tuple[RiskVerdict, ...]:
        """Órdenes enviadas que aún no se han ejecutado (para evitar duplicar entradas en el motor)."""
        return tuple(order.verdict for order in self._pending)

    @property
    def equity_curve(self) -> list[tuple[datetime, float]]:
        """Equity en cada ``state`` (formato que espera ``validation/``). Copia: modificarla no afecta al broker."""
        return list(self._equity_curve)

    @property
    def fill_history(self) -> list[Fill]:
        """Todas las ejecuciones desde el inicio, en orden."""
        return list(self._fill_history)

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

    def _execute(self, order: _PendingOrder, bar: Bar) -> Fill | None:
        proposal = order.verdict.proposal
        instrument = proposal.instrument
        holding = self._holdings.get(instrument)
        current = holding.quantity if holding is not None else 0.0

        if proposal.direction is Direction.FLAT:
            quantity = -current
        elif proposal.direction is Direction.LONG:
            quantity = order.verdict.approved_quantity
        else:
            quantity = -order.verdict.approved_quantity
        if quantity == 0:
            return None  # FLAT sin posición en el momento de ejecutar

        price = bar.open
        costs = float(self._costs.estimate(instrument, abs(quantity), price))
        if costs < 0:
            raise ValueError(f"el estimador devolvió costes negativos ({costs})")
        self._cash -= quantity * price + costs
        self._apply_to_holding(instrument, holding, current, quantity, price)
        return Fill(instrument=instrument, filled_at=bar.timestamp, quantity=quantity, price=price, costs=costs)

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
