"""Estilo de las órdenes (bloque S31, «ejecución barata»): límite en vez de mercado y órdenes al cierre.

Lo usan los DOS brokers (``SimBroker`` e ``IbkrBroker``) para que simulación y paper decidan igual:

- **Orden limitada** (``limit``): en vez de a mercado se envía con un precio límite = precio de referencia
  × (1 − lado × ``margin``) (lado +1 compra, −1 venta o corto). ``margin`` > 0 es PASIVO (pide mejor precio que el
  último; ahorra pero puede no llenarse); ``margin`` < 0 es un tope «marcable» (acepta pagar algo más a cambio de
  llenarse casi siempre). Si no se llena en ``timeout_minutes`` se cancela (``on_timeout: cancel``) o pasa a mercado
  (``on_timeout: market``). Cortos incluidos (decisión #37): el corto es una venta con límite por encima.
- **Orden al cierre** (``close``): para decisiones DIARIAS, MOC (a mercado en la subasta de cierre) o LOC (con
  límite = referencia ± ``loc_margin``). Solo con velas diarias si ``daily_only``.
- Los stops del broker NO se tocan: nunca van limitados (un stop que no se llena no protege).
- Apagado por defecto (``enabled: false``): apagado, el broker se comporta exactamente igual que antes.

Medición (``ExecutionRecord``): cada orden de este estilo deja un registro con el precio de referencia (el que habría
dado una orden a mercado: la apertura de la vela de ejecución en el simulador; el último precio al enviar en IBKR),
el precio logrado y el ahorro en dinero frente a mercado. Se apunta en el diario con ``to_note`` y se vuelve a leer
con ``parse_execution_note`` (informe semanal de S32). No cuenta lo que no se llenó: una orden cancelada se anota
como tal (la «tasa de llenado» es la otra cara del ahorro).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from core.config import load_config
from core.contracts import Instrument

MARKET, LIMIT, MOC, LOC = "market", "limit", "moc", "loc"
KINDS = ("limit", "limit_market", "limit_cancelled", "moc", "loc", "loc_cancelled")
DAILY_SPACING = timedelta(hours=20)  # velas separadas por esto o más = decisiones diarias


def _number(data: Mapping[str, Any], key: str, where: str, default: float) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{where}.{key} debe ser un número")
    return float(value)


def _flag(data: Mapping[str, Any], key: str, where: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{where}.{key} debe ser true o false")
    return value


@dataclass(frozen=True, slots=True)
class LimitConfig:
    enabled: bool = False
    margin: float = 0.0005  # fracción del precio de referencia (0,0005 = 5 puntos básicos)
    timeout_minutes: float = 30.0
    on_timeout: str = "cancel"  # "cancel" | "market"
    apply_to_exits: bool = False  # los cierres (FLAT) van a mercado salvo que se pida lo contrario

    def __post_init__(self) -> None:
        if not -0.2 < self.margin < 0.2:
            raise ValueError("order_style.limit.margin debe estar entre -0.2 y 0.2")
        if self.timeout_minutes <= 0:
            raise ValueError("order_style.limit.timeout_minutes debe ser positivo")
        if self.on_timeout not in ("cancel", "market"):
            raise ValueError("order_style.limit.on_timeout debe ser 'cancel' o 'market'")


@dataclass(frozen=True, slots=True)
class CloseConfig:
    enabled: bool = False
    kind: str = "moc"  # "moc" | "loc"
    loc_margin: float = 0.005  # LOC: tope = referencia × (1 + lado × loc_margin)
    daily_only: bool = True
    apply_to_exits: bool = True

    def __post_init__(self) -> None:
        if self.kind not in ("moc", "loc"):
            raise ValueError("order_style.close.kind debe ser 'moc' o 'loc'")
        if not 0 <= self.loc_margin < 0.2:
            raise ValueError("order_style.close.loc_margin debe estar entre 0 y 0.2")


@dataclass(frozen=True, slots=True)
class OrderStyle:
    """``order_style`` de ``config/execution``."""

    limit: LimitConfig = field(default_factory=LimitConfig)
    close: CloseConfig = field(default_factory=CloseConfig)
    daily_instruments: frozenset[Instrument] = frozenset()  # activos con decisiones diarias (los pone el motor)

    @property
    def enabled(self) -> bool:
        return self.limit.enabled or self.close.enabled

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> OrderStyle:
        if not data:
            return cls()
        lim, clo = cls().limit, cls().close
        raw_limit = data.get("limit") or {}
        raw_close = data.get("close") or {}
        if not isinstance(raw_limit, Mapping) or not isinstance(raw_close, Mapping):
            raise ValueError("order_style.limit y order_style.close deben ser secciones")
        on_timeout = raw_limit.get("on_timeout", lim.on_timeout)
        kind = raw_close.get("kind", clo.kind)
        return cls(
            LimitConfig(
                _flag(raw_limit, "enabled", "order_style.limit", lim.enabled),
                _number(raw_limit, "margin", "order_style.limit", lim.margin),
                _number(raw_limit, "timeout_minutes", "order_style.limit", lim.timeout_minutes),
                str(on_timeout),
                _flag(raw_limit, "apply_to_exits", "order_style.limit", lim.apply_to_exits),
            ),
            CloseConfig(
                _flag(raw_close, "enabled", "order_style.close", clo.enabled),
                str(kind),
                _number(raw_close, "loc_margin", "order_style.close", clo.loc_margin),
                _flag(raw_close, "daily_only", "order_style.close", clo.daily_only),
                _flag(raw_close, "apply_to_exits", "order_style.close", clo.apply_to_exits),
            ),
        )

    @classmethod
    def from_config(cls) -> OrderStyle:
        """Sección ``order_style`` de ``config/execution``; sin ella (o sin archivo), todo apagado."""
        try:
            data = load_config("execution")
        except FileNotFoundError:
            return cls()
        raw = data.get("order_style")
        return cls.from_dict(raw if isinstance(raw, Mapping) else None)

    def with_daily(self, instruments: Iterable[Instrument]) -> OrderStyle:
        return replace(self, daily_instruments=frozenset(instruments))

    def plan(self, instrument: Instrument, *, is_exit: bool, spacing: timedelta | None = None) -> str:
        """Tipo de orden para esta operación: ``market``, ``limit``, ``moc`` o ``loc``.

        ``spacing``: separación de las velas del activo si se conoce (el simulador la mide). Una orden al cierre
        solo vale con decisiones diarias (``daily_only``): ``daily_instruments`` o velas separadas ≥ 20 h."""
        close = self.close
        if close.enabled and (not is_exit or close.apply_to_exits):
            daily = instrument in self.daily_instruments or (spacing is not None and spacing >= DAILY_SPACING)
            if daily or not close.daily_only:
                return close.kind
        if self.limit.enabled and (not is_exit or self.limit.apply_to_exits):
            return LIMIT
        return MARKET

    def limit_price(self, side: int, reference: float) -> float:
        """Precio límite de una orden limitada: referencia × (1 − lado × margen)."""
        return reference * (1 - side * self.limit.margin)

    def close_limit(self, side: int, reference: float) -> float:
        """Tope de una LOC: referencia × (1 + lado × loc_margin) (compra: no más caro; venta: no más barato)."""
        return reference * (1 + side * self.close.loc_margin)


# ---------------------------------------------------------------------------------------------- medición


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    """Resultado de una orden de este estilo, para medir el ahorro frente a mercado."""

    at: datetime
    instrument: Instrument
    side: int  # +1 compra, −1 venta
    quantity: float  # valor absoluto
    kind: str  # uno de KINDS
    ref_price: float  # lo que habría dado una orden a mercado
    price: float | None  # precio logrado; None si no se llenó
    waited: int = 0  # velas (simulador) o minutos (IBKR) que esperó antes de llenarse o cancelarse

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"tipo de ejecución desconocido: {self.kind}")
        if self.side not in (1, -1) or not self.quantity > 0 or not self.ref_price > 0:
            raise ValueError("ExecutionRecord: lado ±1, cantidad y referencia positivas")

    @property
    def filled(self) -> bool:
        return self.price is not None

    @property
    def saving(self) -> float | None:
        """Ahorro en dinero frente a mercado (positivo = mejor que mercado); ``None`` si no se llenó."""
        if self.price is None:
            return None
        return self.side * (self.ref_price - self.price) * self.quantity

    def to_note(self) -> str:
        verb = "compra" if self.side > 0 else "venta"
        if self.price is None:
            human = f"{verb} {self.quantity:g} {self.instrument.symbol} ({self.kind}): no se llenó, sin ahorro"
            px = "none"
        else:
            saving = self.saving or 0.0
            human = (
                f"{verb} {self.quantity:g} {self.instrument.symbol} ({self.kind}): referencia {self.ref_price:g}, "
                f"ejecutada a {self.price:g}, ahorro frente a mercado {saving:+.2f}"
            )
            px = repr(self.price)
        tag = (
            f"[ejec kind={self.kind} side={self.side} qty={self.quantity!r} ref={self.ref_price!r} px={px} "
            f"wait={self.waited}]"
        )
        return f"ejecución barata: {human} {tag}"


_TAG = re.compile(
    r"\[ejec kind=(?P<kind>\w+) side=(?P<side>-?1) qty=(?P<qty>\S+) ref=(?P<ref>\S+) "
    r"px=(?P<px>\S+) wait=(?P<wait>\d+)\]"
)


def parse_execution_note(text: str, at: datetime, instrument: Instrument | None) -> ExecutionRecord | None:
    """Lee de nuevo lo que escribió ``ExecutionRecord.to_note`` (``None`` si la nota es otra cosa)."""
    found = _TAG.search(text)
    if found is None or instrument is None:
        return None
    try:
        price = None if found["px"] == "none" else float(found["px"])
        return ExecutionRecord(
            at,
            instrument,
            int(found["side"]),
            float(found["qty"]),
            found["kind"],
            float(found["ref"]),
            price,
            int(found["wait"]),
        )
    except ValueError:
        return None


def summarize(records: Iterable[ExecutionRecord]) -> dict[str, Any]:
    """Resumen: órdenes, llenadas, canceladas, ahorro total y en puntos básicos del nominal de las llenadas."""
    items = list(records)
    filled = [r for r in items if r.filled]
    saving = sum(r.saving or 0.0 for r in filled)
    notional = sum(r.quantity * r.ref_price for r in filled)
    limited = [r for r in items if r.kind.startswith("limit")]
    limit_filled = [r for r in limited if r.filled]
    return {
        "ordenes": len(items),
        "llenadas": len(filled),
        "canceladas": len(items) - len(filled),
        "ahorro_total": saving,
        "ahorro_bps": 0.0 if notional <= 0 else 1e4 * saving / notional,
        "tasa_llenado_limitadas": None if not limited else len(limit_filled) / len(limited),
        "pasaron_a_mercado": sum(1 for r in items if r.kind == "limit_market"),
        "al_cierre": sum(1 for r in items if r.kind in ("moc", "loc") and r.filled),
    }
