"""Motor de riesgo determinista: aprueba, reduce o bloquea cada ``TradeProposal``.

Cumple ``core.interfaces.RiskGate``. Implementa tal cual las reglas del docstring de
``core.contracts.RiskVerdict`` (tamaño, FLAT, SHORT, redondeo, REDUCE, kill-switch y claves de ``checks``).
Sin IA ni azar: misma propuesta + mismo estado (incluido el kill-switch) → mismo veredicto.
"""

from __future__ import annotations

import math
from datetime import datetime

from core.contracts import (
    Direction,
    Instrument,
    PortfolioState,
    Position,
    RiskDecision,
    RiskVerdict,
    TradeProposal,
)
from core.interfaces import CostEstimator
from risk.entry_filters import EntryFilters
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits
from risk.quantity import QuantityRules
from risk.trade_limit import DailyEntryLimit
from risk.vol_target import PortfolioVolTarget

EPS = 1e-9  # tolerancia de coma flotante: "en el límite" = valor >= límite - EPS

CHECK_KEYS = (
    "kill_switch",
    "daily_loss",
    "drawdown",
    "exposure_per_asset",
    "gross_exposure",
    "short_not_allowed",
    "opposite_position",
    "nothing_to_close",
)


def round_quantity(instrument: Instrument, quantity: float, rules: QuantityRules) -> float:
    """Redondea hacia abajo al paso del activo; 0 si no llega a su mínimo (ver ``risk.quantity``)."""
    return rules.round_down(instrument, quantity)


def _at_limit(value: float, limit: float) -> bool:
    return value >= limit - EPS


def _position_of(state: PortfolioState, instrument: Instrument) -> Position | None:
    for position in state.positions:
        if position.instrument == instrument and position.quantity != 0:
            return position
    return None


def _non_finite_fields(state: PortfolioState) -> list[str]:
    """Nombres de los campos numéricos del estado que son NaN o infinitos (vacío si todo es finito)."""
    bad = [
        name
        for name in ("allocated_capital", "cash", "equity", "peak_equity", "day_start_equity")
        if not math.isfinite(getattr(state, name))
    ]
    for p in state.positions:
        if not (math.isfinite(p.quantity) and math.isfinite(p.last_price)):
            bad.append(f"posición {p.instrument.symbol}")
    return bad


class RiskEngine:
    """Implementación de ``RiskGate``.

    ``limits``: límites de ``config/``. ``costs``: el ``CostModel`` (o cualquier ``CostEstimator``).
    ``kill_switch``: el botón de parada compartido con el motor; si se omite se crea uno inactivo.
    ``quantity_rules``: paso y mínimo de cantidad por activo; si se omite, se leen de la sección ``quantity``
    de la config de riesgo (las mismas que leen por defecto el director y los brokers).
    """

    def __init__(
        self,
        limits: RiskLimits,
        costs: CostEstimator,
        kill_switch: KillSwitch | None = None,
        quantity_rules: QuantityRules | None = None,
        vol_target: PortfolioVolTarget | None = None,
        entry_limit: DailyEntryLimit | None = None,
        entry_filters: EntryFilters | None = None,
    ) -> None:
        """``vol_target`` (S10, opcional): recorta las entradas para que la volatilidad de la cartera no pase del
        objetivo (``risk.vol_target``). Sin él, no se aplica.

        ``entry_limit`` (S35, opcional): techo fijo de entradas nuevas por día. Si se omite y ``limits`` trae
        ``max_trades_per_day``, se crea uno con ese número; sin ninguno de los dos, no hay techo. Los cierres (FLAT)
        y los stops nunca cuentan ni se bloquean por él.

        ``entry_filters`` (20 dic, opcional): tendencia del activo y del mercado y tope de posiciones por sentido
        antes de cada entrada (``risk.entry_filters``). Sin él, no se aplican."""
        self.limits = limits
        if entry_limit is None and limits.max_trades_per_day is not None:
            entry_limit = DailyEntryLimit(limits.max_trades_per_day)
        self.entry_limit = entry_limit
        self.vol_target = vol_target
        self.entry_filters = entry_filters
        self.costs = costs
        self.kill_switch = kill_switch if kill_switch is not None else KillSwitch()
        self.quantity_rules = quantity_rules if quantity_rules is not None else QuantityRules.from_config()

    def check_state(self, state: PortfolioState, now: datetime) -> None:
        """Activa el kill-switch si el drawdown llega al máximo. El motor lo llama en CADA paso.

        ``evaluate`` hace lo mismo, pero solo cuando hay una propuesta: sin esto, con el drawdown ya en el máximo
        y ninguna señal nueva, el kill-switch seguiría apagado (la app y el diario lo mostrarían inactivo y las
        entradas aún pendientes en el broker no se anularían).
        """
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now debe llevar zona horaria (UTC)")
        if self.limits.kill_switch_auto and _at_limit(state.drawdown, self.limits.max_total_drawdown):
            self.kill_switch.activate(
                f"drawdown {state.drawdown:.2%} >= máximo {self.limits.max_total_drawdown:.2%}", now
            )

    def evaluate(self, proposal: TradeProposal, state: PortfolioState, price: float, now: datetime) -> RiskVerdict:
        """Veredicto para ``proposal`` con el estado ``state`` y el último cierre conocido ``price``."""
        if not price > 0 or not math.isfinite(price):
            raise ValueError(f"el precio debe ser positivo y finito, recibido {price}")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now debe llevar zona horaria (UTC)")

        checks = dict.fromkeys(CHECK_KEYS, False)
        reasons: list[str] = []

        # Llegar al drawdown máximo ACTIVA el kill-switch (y sigue activo hasta que lo quite una persona), salvo con
        # ``kill_switch_auto: false`` (decisión #39): entonces solo queda marcado en ``checks["drawdown"]`` como aviso.
        if _at_limit(state.drawdown, self.limits.max_total_drawdown):
            checks["drawdown"] = True
        if self.limits.kill_switch_auto and checks["drawdown"]:
            self.kill_switch.activate(
                f"drawdown {state.drawdown:.2%} >= máximo {self.limits.max_total_drawdown:.2%}", now
            )
        checks["kill_switch"] = self.kill_switch.active or state.kill_switch_active
        checks["daily_loss"] = _at_limit(state.daily_loss, self.limits.max_daily_loss)

        position = _position_of(state, proposal.instrument)
        if proposal.direction is Direction.FLAT:
            return self._close(proposal, position, price, checks)

        # --- Entrada nueva (LONG o SHORT) ---
        # Un NaN en el estado lo desactiva todo en silencio (``max(0.0, nan)`` = 0 → drawdown y pérdida diaria 0;
        # ``x > nan`` es falso → el tope de efectivo no recorta): mejor no abrir nada. Cerrar sigue permitido.
        bad = _non_finite_fields(state)
        if bad:
            reasons.append(
                f"estado de la cuenta no válido (NaN o infinito en {', '.join(bad)}): no se abren posiciones"
            )
        if checks["kill_switch"]:
            reason = self.kill_switch.reason or "activado en el estado de la cuenta"
            reasons.append(f"kill-switch activo ({reason}): no se abren posiciones")
        if checks["daily_loss"]:
            reasons.append(f"pérdida diaria {state.daily_loss:.2%} en el límite de {self.limits.max_daily_loss:.2%}")
        if proposal.direction is Direction.SHORT and not self.limits.allow_short:
            checks["short_not_allowed"] = True
            reasons.append("cortos no permitidos (allow_short: false)")
        if position is not None and (position.quantity > 0) != (proposal.direction is Direction.LONG):
            checks["opposite_position"] = True
            reasons.append("hay una posición abierta en sentido contrario: primero hay que cerrarla con FLAT")
        if self.entry_limit is not None:
            full = self.entry_limit.reached(now)
            if full is not None:
                reasons.append(full)
        if not reasons and self.entry_filters is not None:
            filtered = self.entry_filters.check(state, proposal.instrument, proposal.direction, now)
            if filtered is not None:
                reasons.append(filtered)
        if reasons:
            return self._block(proposal, reasons, checks)

        verdict = self._size(proposal, state, position, price, checks, now)
        if self.entry_limit is not None and verdict.decision is not RiskDecision.BLOCK:
            self.entry_limit.register(now)  # solo cuentan las entradas que de verdad pasan (no bloqueos ni cierres)
        return verdict

    # ------------------------------------------------------------------ cierres

    def _close(
        self, proposal: TradeProposal, position: Position | None, price: float, checks: dict[str, bool]
    ) -> RiskVerdict:
        """FLAT: se aprueba siempre que haya algo que cerrar; ``checks`` solo informa."""
        if position is None:
            checks["nothing_to_close"] = True
            return self._block(proposal, ["nada que cerrar: no hay posición abierta en este activo"], checks)
        quantity = abs(position.quantity)
        return RiskVerdict(
            proposal=proposal,
            decision=RiskDecision.APPROVE,
            approved_quantity=quantity,
            reasons=(f"cierre de toda la posición ({quantity:g} unidades); cerrar siempre está permitido",),
            estimated_costs=self.costs.estimate(
                proposal.instrument, -position.quantity, price
            ),  # cerrar un largo = venta
            checks=checks,
        )

    # ------------------------------------------------------------------ tamaño

    def _size(
        self,
        proposal: TradeProposal,
        state: PortfolioState,
        position: Position | None,
        price: float,
        checks: dict[str, bool],
        now: datetime,
    ) -> RiskVerdict:
        """Cantidad = capital × min(fraction, risk_per_trade) / (precio × stop), recortada por exposición."""
        capital = state.allocated_capital
        risk_unit = price * proposal.stop_distance
        raw_requested = capital * proposal.proposed_fraction / risk_unit
        requested = round_quantity(proposal.instrument, raw_requested, self.quantity_rules)
        if requested <= 0:
            reason = self._below_minimum(proposal, raw_requested, capital, risk_unit, "pedida")
            return self._block(proposal, [reason], checks)

        limited_by: list[str] = []
        cost_limited = False
        budget = capital * proposal.proposed_fraction
        if proposal.proposed_fraction > self.limits.risk_per_trade + EPS:
            budget = capital * self.limits.risk_per_trade
            limited_by.append(
                f"riesgo por operación recortado de {proposal.proposed_fraction:.2%} a {self.limits.risk_per_trade:.2%}"
            )
        scale = self.limits.drawdown_scale(state.drawdown)
        if scale < 1.0:
            budget *= scale
            limited_by.append(f"racha mala: drawdown {state.drawdown:.1%}, riesgo de la entrada al {scale:.0%}")
        quantity = budget / risk_unit
        # Decisión #30: pérdida al stop + costes estimados (comisión, spread, slippage, impuesto) <= riesgo marcado.
        with_costs = self._max_quantity_with_costs(proposal, price, risk_unit, budget)
        if with_costs < quantity - EPS * max(1.0, quantity):
            limited_by.append(
                f"costes estimados descontados del riesgo por operación: de {quantity:g} a {with_costs:g} unidades"
            )
            quantity = with_costs
            cost_limited = True

        own_value = abs(position.quantity) * price if position is not None else 0.0
        asset_cap = self.limits.exposure_cap(proposal.instrument.asset_class.value)
        asset_room = asset_cap * capital - own_value
        if quantity * price > asset_room + EPS:
            checks["exposure_per_asset"] = True
            quantity = max(0.0, asset_room / price)
            limited_by.append(f"exposición por activo limitada a {asset_cap:.0%}")

        others_value = sum(
            abs(p.quantity) * p.last_price for p in state.positions if p.instrument != proposal.instrument
        )
        gross_room = self.limits.max_gross_exposure * capital - others_value - own_value
        if quantity * price > gross_room + EPS:
            checks["gross_exposure"] = True
            quantity = max(0.0, gross_room / price)
            limited_by.append(f"exposición total limitada a {self.limits.max_gross_exposure:.0%}")

        # Poder de compra: los topes se miden sobre el capital asignado y, tras pérdidas, la equity queda por debajo
        # y dejarían operar con dinero que no hay. Condición: Σ|posiciones| + la nueva + sus costes <= L × equity,
        # con L = ``limits.leverage`` (1 sin margen). Con L = 1 es valor nuevo <= cash − 2 × valor de los cortos (el
        # cobro de un corto no es dinero libre). Se usa el estado proyectado (ya descuenta órdenes pendientes y costes).
        free = self._free_cash(state, self.limits.leverage)
        cash_room = self._cash_room(proposal.instrument, free, price)
        if quantity > cash_room + EPS:
            checks["gross_exposure"] = True
            quantity = cash_room
            if self.limits.leverage > 1.0:
                limited_by.append(
                    f"poder de compra {max(0.0, free):,.2f} ({self.limits.leverage:g} × equity con margen)"
                )
            else:
                limited_by.append(f"efectivo libre {max(0.0, free):,.2f}: no se opera a crédito")

        # Volatilidad objetivo de la cartera (S10): sin clave propia en ``checks`` (son fijas en core/); va en motivos.
        if self.vol_target is not None and quantity > 0:
            side = 1.0 if proposal.direction is Direction.LONG else -1.0
            vol = self.vol_target.limit(state, proposal.instrument, side * quantity, price, now)
            if vol.scale < 1 - EPS:
                quantity *= vol.scale
                limited_by.append(
                    f"volatilidad de la cartera {vol.before or 0:.1%} → limitada al objetivo "
                    f"{self.vol_target.params.target_vol:.0%} (entrada al {vol.scale:.0%})"
                )

        approved = round_quantity(proposal.instrument, quantity, self.quantity_rules)
        if approved <= 0:
            if quantity <= EPS and not cost_limited:
                reason = f"sin margen de exposición en {proposal.instrument.symbol}: la cantidad aprobada es 0"
            else:
                room = max(0.0, min(asset_room, gross_room, cash_room * price))
                reason = self._below_minimum(proposal, quantity, capital, risk_unit, "aprobada", price, room)
            return self._block(proposal, [*limited_by, reason], checks)
        minimum = self.limits.min_trade(capital)
        if approved * price < minimum - EPS:  # solo entradas: los cierres no pasan por aquí
            reason = (
                f"entrada demasiado pequeña: {approved * price:,.2f} de valor y el mínimo es {minimum:,.2f} "
                f"(por debajo, la comisión mínima pesa demasiado)"
            )
            return self._block(proposal, [*limited_by, reason], checks)

        signed = approved if proposal.direction is Direction.LONG else -approved  # positiva = compra
        costs = self.costs.estimate(proposal.instrument, signed, price)
        if approved < requested - EPS:
            return RiskVerdict(
                proposal=proposal,
                decision=RiskDecision.REDUCE,
                approved_quantity=approved,
                reasons=(f"reducida de {requested:g} a {approved:g} unidades", *limited_by),
                estimated_costs=costs,
                checks=checks,
            )
        return RiskVerdict(
            proposal=proposal,
            decision=RiskDecision.APPROVE,
            approved_quantity=approved,
            reasons=(f"aprobada: {approved:g} unidades dentro de todos los límites",),
            estimated_costs=costs,
            checks=checks,
        )

    def _max_quantity_with_costs(self, proposal: TradeProposal, price: float, risk_unit: float, budget: float) -> float:
        """Mayor cantidad ``q`` con ``q × risk_unit + costes(q) <= budget`` (bisección determinista).

        Los costes se estiman con el signo de la operación (compra positiva, venta negativa). Siempre devuelve una
        cantidad factible (su riesgo total no pasa de ``budget``); 0 si ni una cantidad ínfima cabe.
        """
        sign = 1.0 if proposal.direction is Direction.LONG else -1.0

        def total_risk(q: float) -> float:
            return q * risk_unit + self.costs.estimate(proposal.instrument, sign * q, price)

        high = budget / risk_unit
        if total_risk(high) <= budget:
            return high
        low = 0.0
        for _ in range(100):
            mid = (low + high) / 2
            if total_risk(mid) <= budget:
                low = mid
            else:
                high = mid
        return low

    def _below_minimum(
        self,
        proposal: TradeProposal,
        raw: float,
        capital: float,
        risk_unit: float,
        which: str,
        price: float | None = None,
        exposure_room: float | None = None,
    ) -> str:
        """Explica por qué la cantidad (``which`` = pedida o aprobada) no llega a la mínima operable del activo.

        Con ``price`` y ``exposure_room`` añade cuánto valdría la posición mínima frente al margen de exposición.
        """
        rule = self.quantity_rules.rule_for(proposal.instrument)
        allowed = capital * min(proposal.proposed_fraction, self.limits.risk_per_trade)
        sign = 1.0 if proposal.direction is Direction.LONG else -1.0
        min_costs = self.costs.estimate(
            proposal.instrument, sign * rule.min_quantity, risk_unit / proposal.stop_distance
        )
        reason = (
            f"la cantidad {which} redondeada es 0: {raw:.6g} unidades no llegan al mínimo operable de "
            f"{proposal.instrument.symbol} ({rule.min_quantity:g}, paso {rule.step:g}); con el mínimo se "
            f"arriesgarían {rule.min_quantity * risk_unit:.2f} al stop más {min_costs:.2f} de costes estimados "
            f"y el riesgo permitido es {allowed:.2f}"
        )
        if price is not None and exposure_room is not None:
            reason += (
                f"; la posición mínima valdría {rule.min_quantity * price:.2f} y el margen de exposición es "
                f"{exposure_room:.2f}"
            )
        return reason

    @staticmethod
    def _free_cash(state: PortfolioState, leverage: float = 1.0) -> float:
        """Poder de compra: ``leverage`` × equity − Σ|posiciones|.

        Con ``leverage`` = 1 es el cash que se puede gastar sin apalancarse (cash − 2 × cortos: el cobro de los
        cortos está comprometido para recomprarlos). La equity se calcula aquí (cash + Σ cantidad × último precio)
        para que cuadre con las mismas posiciones.
        """
        shorts = sum(-p.quantity * p.last_price for p in state.positions if p.quantity < 0)
        free = state.cash - 2 * shorts
        if leverage > 1.0:
            equity = state.cash + sum(p.quantity * p.last_price for p in state.positions)
            free += (leverage - 1.0) * max(0.0, equity)
        return free

    def _cash_room(self, instrument: Instrument, cash: float, price: float) -> float:
        """Unidades que se pueden pagar con ``cash`` incluyendo costes (estimados por lo alto)."""
        if cash <= 0:
            return 0.0
        upper = cash / price
        return max(0.0, (cash - self.costs.estimate(instrument, upper, price)) / price)

    @staticmethod
    def _block(proposal: TradeProposal, reasons: list[str], checks: dict[str, bool]) -> RiskVerdict:
        return RiskVerdict(
            proposal=proposal,
            decision=RiskDecision.BLOCK,
            approved_quantity=0.0,
            reasons=tuple(reasons),
            estimated_costs=0.0,
            checks=checks,
        )
