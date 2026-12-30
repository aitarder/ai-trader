"""Libro propio del sistema en la cuenta paper: cash, posiciones, órdenes y ejecuciones ya contadas.

Por qué un libro propio y no el saldo de IBKR: la cuenta paper trae ~1 M$ y puede tener otras cosas. Si el
equity fuera el de la cuenta, el drawdown (1 − equity/pico) se diluiría hasta no servir. El libro empieza con
el cash inicial del sistema y solo cambia con ejecuciones reales de NUESTRAS órdenes (precio real y comisión
real), y sus posiciones se reconcilian contra las de IBKR.

Se guarda en JSON con escritura atómica tras cada cambio, para que un reinicio no pierda ni repita nada:
ejecuciones vistas (no se cuentan dos veces), fills aún no entregados al motor, el último lote entregado y aún
sin confirmar (``inflight``: se repite una vez si el proceso cae antes de que el motor lo apunte) y órdenes en
vuelo.
"""

from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.contracts import AssetClass, Fill, Instrument
from core.files import write_text
from core.stops import TrailTighten
from execution.ibkr_client import ContractSpec, OrderAction, OrderStatus, SecType

LEDGER_VERSION = 1
# IBKR repite al reconectar las órdenes y ejecuciones del día (TWS, si se le pide, las de una semana): pasado este
# tiempo desde que terminó, una orden ya no hace falta.
KEEP_ENDED_ORDERS = timedelta(days=10)


@dataclass(slots=True)
class LedgerPosition:
    instrument: Instrument
    contract: ContractSpec
    quantity: float  # con signo
    avg_price: float
    last_price: float


@dataclass(slots=True)
class OrderRecord:
    order_ref: str
    instrument: Instrument
    contract: ContractSpec
    action: OrderAction
    quantity: float
    submitted_at: datetime
    status: OrderStatus = OrderStatus.SENDING
    order_id: int | None = None
    filled: float = 0.0
    message: str = ""
    is_exit: bool = False  # FLAT (cierre) frente a entrada
    cancel_requested: bool = False
    protective: bool = False  # orden de stop viva de una posición (decisión #29); no cuenta como entrada ni como FLAT
    partial: bool = False  # S38: salida parcial (cierra solo una parte; con is_exit=True)
    # S31: estilo de la orden (``market``, ``limit``, ``moc`` o ``loc``) y lo necesario para medir su ahorro.
    style: str = "market"
    ref_price: float | None = None  # precio conocido al enviar: lo que habría dado mercado
    expires_at: datetime | None = None  # una limitada sin llenar se cancela al llegar aquí
    timed_out: bool = False  # cancelada por caducar (con ``on_timeout: market`` el resto va a mercado)
    fill_value: float = 0.0  # Σ cantidad × precio de sus ejecuciones (precio medio = fill_value / executed)
    reported: bool = False  # su ``ExecutionRecord`` ya salió hacia el diario
    # Σ de sus ejecuciones ya contadas en la posición. ``filled`` es lo que dice el estado de la orden en IBKR, que
    # puede llegar antes que las ejecuciones (y al reconectar viene a 0 en las terminadas).
    executed: float = 0.0
    # Entradas: el stop que debe llevar la posición que abran. Va con la orden para que no se pierda si la conexión
    # (o el proceso) cae justo al enviarla.
    stop: StopSpec | None = None
    ended_at: datetime | None = None  # primer repaso (uno al día) en que estaba terminada
    # Ya estaba terminada la última vez que las posiciones cuadraron con IBKR: lo que no conste que ejecutó, no lo
    # ejecutó, y no puede ser la causa de un descuadre posterior.
    settled: bool = False
    # Lo que ejecutó hasta llevar esta cantidad ya está contado, a un precio estimado: si IBKR da luego el detalle,
    # sobra.
    inferred: float = 0.0
    trail: float | None = None  # stop ``TRAIL``: distancia con la que se envió (``None`` = la inicial, libros antiguos)

    @property
    def remaining(self) -> float:
        """Lo que aún puede ejecutarse, según lo ya contado en la posición."""
        return self.quantity - self.executed

    @property
    def unseen(self) -> float:
        """Lo que ha podido ejecutar sin que haya llegado el detalle: si IBKR ya no la tiene, todo lo que le faltaba;
        si la tiene, lo que IBKR dice que lleva."""
        gone = self.status in (OrderStatus.LOST, OrderStatus.FILLED)
        return (self.quantity if gone else self.filled) - self.executed


@dataclass(frozen=True, slots=True)
class StopSpec:
    """Stop que debe proteger la posición de un contrato: lo fija la última entrada enviada."""

    distance: float  # fracción del precio medio (0,05 = 5 %)
    trailing: bool = False
    breakeven: bool = False  # S38: tras la primera salida parcial el stop no queda peor que el precio medio
    # Trailing: mejor precio visto / precio medio (máximo en largos, mínimo en cortos). Si hay que reponer el TRAIL,
    # arranca desde el nivel ya alcanzado y no desde el precio de ese momento. Razón y no precio: aguanta un split.
    best_ratio: float | None = None
    tighten: TrailTighten | None = None  # decisión #60: el trailing se acerca al ir ganando

    def trail_distance(self, *, long: bool) -> float:
        """Distancia de ahora al mejor precio: la inicial, o menos si el trailing se va cerrando."""
        if self.tighten is None or not self.trailing:
            return self.distance
        return self.tighten.distance(self.distance, self.best_ratio, long=long)

    def advanced(self, ratio: float, *, long: bool) -> StopSpec:
        """La misma protección con el mejor precio actualizado (un stop fijo no cambia)."""
        if not self.trailing:
            return self
        best = ratio if self.best_ratio is None else (max if long else min)(self.best_ratio, ratio)
        return self if best == self.best_ratio else replace(self, best_ratio=best)

    def level(self, avg_price: float, *, long: bool) -> float:
        """Precio del stop, sin redondear al tick. Un trailing nunca retrocede del nivel ya alcanzado."""
        best = 1.0 if not self.trailing or self.best_ratio is None else self.best_ratio
        if long:
            level = avg_price * max(1.0, best) * (1 - self.trail_distance(long=True))
            return max(level, avg_price) if self.breakeven else level
        level = avg_price * min(1.0, best) * (1 + self.trail_distance(long=False))
        return min(level, avg_price) if self.breakeven else level


@dataclass(slots=True)
class PendingFill:
    """Ejecución ya aplicada a posiciones y cash, esperando su comisión real para emitirse como ``Fill``."""

    exec_id: str
    instrument: Instrument
    filled_at: datetime
    quantity: float  # con signo
    price: float


@dataclass(frozen=True, slots=True)
class SplitRecord:
    """Split de una posición. En ``splits``: aplicado (IBKR ya dio la posición nueva). En ``expected_splits``: se sabe,
    pero IBKR aún da la posición de antes."""

    instrument: Instrument
    ratio: float  # acciones nuevas por cada antigua
    at: datetime  # cuándo se vio
    quantity_ratio: float = 1.0  # cantidad nueva / anterior: ``ratio``, salvo la fracción que IBKR paga en efectivo


def _new_ledger_id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass(slots=True)
class Ledger:
    # Identificador de ESTE libro: va en cada orderRef para que un libro nuevo (borrado, otra ruta o en memoria)
    # nunca confunda órdenes ni ejecuciones de otro libro del mismo día con las suyas.
    ledger_id: str = field(default_factory=_new_ledger_id)
    account: str | None = None
    cash: float | None = None  # None hasta que IbkrBroker.__init__ fija el cash inicial
    peak_equity: float | None = None
    day_start_equity: float | None = None
    day: str | None = None  # día UTC (ISO) de day_start_equity
    last_equity: float | None = None  # equity del último state: será la de inicio del día siguiente
    last_state_at: datetime | None = None
    order_seq: int = 0
    positions: dict[str, LedgerPosition] = field(default_factory=dict)
    orders: dict[str, OrderRecord] = field(default_factory=dict)
    seen_exec_ids: set[str] = field(default_factory=set)
    awaiting_commission: dict[str, PendingFill] = field(default_factory=dict)
    outbox: list[Fill] = field(default_factory=list)
    inflight: list[Fill] = field(default_factory=list)  # último lote de ``fills`` aún sin confirmar por el motor
    batch: int = 0  # número de ese lote: con él el motor dice, al volver, si llegó a apuntarlo
    halted_reason: str | None = None  # sistema detenido por descuadre/corrección: sobrevive a reinicios
    pending_flats: dict[str, Instrument] = field(default_factory=dict)  # cierres a la espera de cancelar entradas
    # S38: salidas parciales a la espera de que IBKR confirme la cancelación del stop (que se repone más pequeño)
    pending_partials: dict[str, tuple[Instrument, float]] = field(default_factory=dict)
    stop_specs: dict[str, StopSpec] = field(default_factory=dict)  # contrato -> stop que debe llevar su posición
    splits: dict[str, SplitRecord] = field(default_factory=dict)  # contrato -> último split aplicado
    expected_splits: dict[str, SplitRecord] = field(default_factory=dict)
    audit: list[str] = field(default_factory=list)  # ajustes manuales/reconciliaciones, para el diario

    # --- Operaciones ---------------------------------------------------------------------------------------

    def apply_trade(
        self, instrument: Instrument, contract: ContractSpec, quantity: float, price: float, tolerance: float
    ) -> None:
        """Aplica una ejecución con signo al cash y a la posición (precio medio de coste)."""
        if self.cash is None:
            raise RuntimeError("el libro no tiene cash inicial (lo fija IbkrBroker.__init__)")
        self.cash -= quantity * price
        pos = self.positions.get(contract.key)
        if pos is None:
            self.positions[contract.key] = LedgerPosition(instrument, contract, quantity, price, price)
            return
        old = pos.quantity
        new = old + quantity
        if abs(new) <= tolerance:
            del self.positions[contract.key]
            return
        if old == 0 or (old > 0) == (quantity > 0):
            pos.avg_price = (abs(old) * pos.avg_price + abs(quantity) * price) / abs(new)
        elif (old > 0) != (new > 0):  # cruza cero: la parte nueva abre al precio de esta ejecución
            pos.avg_price = price
        pos.instrument = instrument  # el de la orden (el del universo del motor), no uno deducido del contrato
        pos.quantity = new
        pos.last_price = price

    def set_position(
        self, instrument: Instrument, contract: ContractSpec, quantity: float, avg_price: float, tolerance: float
    ) -> None:
        """Fija una posición (reconciliación ``adopt``); el cash absorbe la diferencia a ``avg_price``."""
        if self.cash is None:
            raise RuntimeError("el libro no tiene cash inicial (lo fija IbkrBroker.__init__)")
        pos = self.positions.get(contract.key)
        old = 0.0 if pos is None else pos.quantity
        self.cash -= (quantity - old) * avg_price
        if abs(quantity) <= tolerance:
            self.positions.pop(contract.key, None)
            return
        last = avg_price if pos is None else pos.last_price
        self.positions[contract.key] = LedgerPosition(instrument, contract, quantity, avg_price, last)

    def apply_split(self, key: str, quantity: float, ratio: float, now: datetime) -> None:
        """La posición pasa a ``quantity`` acciones de después del split, con el mismo coste total. Si IBKR paga en
        efectivo la fracción que sobra, va al cash al último precio."""
        if self.cash is None:
            raise RuntimeError("el libro no tiene cash inicial (lo fija IbkrBroker.__init__)")
        pos = self.positions[key]
        fraction = pos.quantity * ratio - quantity
        self.splits[key] = SplitRecord(pos.instrument, ratio, now, quantity / pos.quantity)
        self.expected_splits.pop(key, None)
        pos.quantity = quantity
        pos.avg_price /= ratio
        pos.last_price /= ratio
        self.cash += fraction * pos.last_price
        if key in self.pending_partials:
            instrument, partial = self.pending_partials[key]
            self.pending_partials[key] = (instrument, float(math.floor(partial * ratio + 1e-9)))
            if self.pending_partials[key][1] < 1:
                del self.pending_partials[key]

    def next_order_ref(self, prefix: str) -> str:
        self.order_seq += 1
        return f"{prefix}-{self.ledger_id}-{self.order_seq}"

    def forget_old_orders(self, now: datetime) -> None:
        """Quita las órdenes terminadas hace más de ``KEEP_ENDED_ORDERS``. El libro se reescribe entero varias veces por
        paso: con las órdenes de meses dentro, cada paso sería más lento y gastaría más disco."""
        for ref, order in list(self.orders.items()):
            if not order.status.is_terminal:
                order.ended_at = None  # IBKR puede dar por viva una que parecía rechazada o perdida
            elif order.ended_at is None:
                order.ended_at = now
            elif now - order.ended_at > KEEP_ENDED_ORDERS:
                del self.orders[ref]

    # --- Persistencia --------------------------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": LEDGER_VERSION,
            "ledger_id": self.ledger_id,
            "account": self.account,
            "cash": self.cash,
            "peak_equity": self.peak_equity,
            "day_start_equity": self.day_start_equity,
            "day": self.day,
            "last_equity": self.last_equity,
            "last_state_at": _dt_out(self.last_state_at),
            "order_seq": self.order_seq,
            "positions": {
                k: {
                    "instrument": _inst_out(p.instrument),
                    "contract": _contract_out(p.contract),
                    "quantity": p.quantity,
                    "avg_price": p.avg_price,
                    "last_price": p.last_price,
                }
                for k, p in self.positions.items()
            },
            "orders": {
                ref: {
                    "instrument": _inst_out(o.instrument),
                    "contract": _contract_out(o.contract),
                    "action": o.action.value,
                    "quantity": o.quantity,
                    "submitted_at": _dt_out(o.submitted_at),
                    "status": o.status.value,
                    "order_id": o.order_id,
                    "filled": o.filled,
                    "message": o.message,
                    "is_exit": o.is_exit,
                    "cancel_requested": o.cancel_requested,
                    "protective": o.protective,
                    "partial": o.partial,
                    "style": o.style,
                    "ref_price": o.ref_price,
                    "expires_at": _dt_out(o.expires_at) if o.expires_at is not None else None,
                    "timed_out": o.timed_out,
                    "fill_value": o.fill_value,
                    "reported": o.reported,
                    "executed": o.executed,
                    "stop": None if o.stop is None else _stop_out(o.stop),
                    "ended_at": _dt_out(o.ended_at),
                    "settled": o.settled,
                    "inferred": o.inferred,
                }
                for ref, o in self.orders.items()
            },
            "seen_exec_ids": sorted(self.seen_exec_ids),
            "awaiting_commission": {
                e: {
                    "instrument": _inst_out(p.instrument),
                    "filled_at": _dt_out(p.filled_at),
                    "quantity": p.quantity,
                    "price": p.price,
                }
                for e, p in self.awaiting_commission.items()
            },
            "outbox": [_fill_out(f) for f in self.outbox],
            "inflight": [_fill_out(f) for f in self.inflight],
            "batch": self.batch,
            "halted_reason": self.halted_reason,
            "pending_flats": {k: _inst_out(i) for k, i in self.pending_flats.items()},
            "pending_partials": {
                k: {"instrument": _inst_out(i), "quantity": q} for k, (i, q) in self.pending_partials.items()
            },
            "stop_specs": {k: _stop_out(v) for k, v in self.stop_specs.items()},
            "splits": {k: _split_out(v) for k, v in self.splits.items()},
            "expected_splits": {k: _split_out(v) for k, v in self.expected_splits.items()},
            "audit": list(self.audit),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Ledger:
        if data.get("version") != LEDGER_VERSION:
            raise ValueError(f"versión de libro desconocida: {data.get('version')}")
        ledger = cls(
            ledger_id=str(data.get("ledger_id") or _new_ledger_id()),
            account=data.get("account"),
            cash=data.get("cash"),
            peak_equity=data.get("peak_equity"),
            day_start_equity=data.get("day_start_equity"),
            day=data.get("day"),
            last_equity=data.get("last_equity"),
            last_state_at=_dt_in_opt(data.get("last_state_at")),
            order_seq=int(data.get("order_seq", 0)),
        )
        for k, p in data.get("positions", {}).items():
            ledger.positions[k] = LedgerPosition(
                _inst_in(p["instrument"]),
                _contract_in(p["contract"]),
                float(p["quantity"]),
                float(p["avg_price"]),
                float(p["last_price"]),
            )
        for ref, o in data.get("orders", {}).items():
            ledger.orders[ref] = OrderRecord(
                order_ref=ref,
                instrument=_inst_in(o["instrument"]),
                contract=_contract_in(o["contract"]),
                action=OrderAction(o["action"]),
                quantity=float(o["quantity"]),
                submitted_at=_dt_in(o["submitted_at"]),
                status=OrderStatus(o["status"]),
                order_id=o.get("order_id"),
                filled=float(o.get("filled", 0.0)),
                message=str(o.get("message", "")),
                is_exit=bool(o.get("is_exit", False)),
                cancel_requested=bool(o.get("cancel_requested", False)),
                protective=bool(o.get("protective", False)),
                partial=bool(o.get("partial", False)),
                style=str(o.get("style", "market")),
                ref_price=float(o["ref_price"]) if o.get("ref_price") is not None else None,
                expires_at=_dt_in_opt(o.get("expires_at")),
                timed_out=bool(o.get("timed_out", False)),
                fill_value=float(o.get("fill_value", 0.0)),
                reported=bool(o.get("reported", False)),
                # Libros de antes de contarlas: lo que decía IBKR (el libro las aplicaba en la misma sincronización).
                executed=float(o.get("executed", o.get("filled", 0.0))),
                stop=_stop_in(o["stop"]) if o.get("stop") is not None else None,
                ended_at=_dt_in_opt(o.get("ended_at")),
                settled=bool(o.get("settled", False)),
                inferred=float(o.get("inferred", 0.0)),
            )
        ledger.seen_exec_ids = set(data.get("seen_exec_ids", []))
        for e, p in data.get("awaiting_commission", {}).items():
            ledger.awaiting_commission[e] = PendingFill(
                e, _inst_in(p["instrument"]), _dt_in(p["filled_at"]), float(p["quantity"]), float(p["price"])
            )
        ledger.outbox = [_fill_in(f) for f in data.get("outbox", [])]
        ledger.inflight = [_fill_in(f) for f in data.get("inflight", [])]
        ledger.batch = int(data.get("batch", 0))
        ledger.halted_reason = data.get("halted_reason")
        ledger.pending_flats = {k: _inst_in(i) for k, i in data.get("pending_flats", {}).items()}
        ledger.pending_partials = {
            k: (_inst_in(v["instrument"]), float(v["quantity"])) for k, v in data.get("pending_partials", {}).items()
        }
        ledger.stop_specs = {k: _stop_in(v) for k, v in data.get("stop_specs", {}).items()}
        ledger.splits = {k: _split_in(v) for k, v in data.get("splits", {}).items()}
        ledger.expected_splits = {k: _split_in(v) for k, v in data.get("expected_splits", {}).items()}
        ledger.audit = list(data.get("audit", []))
        return ledger

    def save(self, path: Path | None) -> None:
        """Escritura atómica (archivo temporal + reemplazo): un corte a mitad no deja el libro roto."""
        if path is not None:
            write_text(path, json.dumps(self.to_dict(), indent=1, sort_keys=True))

    @classmethod
    def load(cls, path: Path | None) -> Ledger:
        if path is None or not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{path} no es un libro válido")
        try:
            return cls.from_dict(data)
        except (KeyError, TypeError, AttributeError) as exc:  # que diga qué archivo es, en vez de un KeyError suelto
            raise ValueError(f"{path} no es un libro válido ({type(exc).__name__}: {exc})") from exc


def _dt_out(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _dt_in(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"fecha sin zona horaria en el libro: {value}")
    return parsed


def _dt_in_opt(value: str | None) -> datetime | None:
    return None if value is None else _dt_in(value)


def _split_out(s: SplitRecord) -> dict[str, Any]:
    return {
        "instrument": _inst_out(s.instrument),
        "ratio": s.ratio,
        "at": _dt_out(s.at),
        "quantity_ratio": s.quantity_ratio,
    }


def _split_in(data: dict[str, Any]) -> SplitRecord:
    return SplitRecord(
        _inst_in(data["instrument"]), float(data["ratio"]), _dt_in(data["at"]), float(data["quantity_ratio"])
    )


def _fill_out(f: Fill) -> dict[str, Any]:
    return {
        "instrument": _inst_out(f.instrument),
        "filled_at": _dt_out(f.filled_at),
        "quantity": f.quantity,
        "price": f.price,
        "costs": f.costs,
    }


def _fill_in(f: dict[str, Any]) -> Fill:
    return Fill(_inst_in(f["instrument"]), _dt_in(f["filled_at"]), f["quantity"], f["price"], f["costs"])


def _stop_out(s: StopSpec) -> dict[str, Any]:
    return {
        "distance": s.distance,
        "trailing": s.trailing,
        "breakeven": s.breakeven,
        "best_ratio": s.best_ratio,
        "tighten": None if s.tighten is None else s.tighten.to_dict(),
    }


def _stop_in(d: dict[str, Any]) -> StopSpec:
    best = d.get("best_ratio")
    return StopSpec(
        float(d["distance"]),
        bool(d.get("trailing", False)),
        bool(d.get("breakeven", False)),
        float(best) if best is not None else None,
        TrailTighten.from_dict(d.get("tighten")),
    )


def _inst_out(i: Instrument) -> dict[str, Any]:
    return {"symbol": i.symbol, "asset_class": i.asset_class.value, "currency": i.currency, "exchange": i.exchange}


def _inst_in(d: dict[str, Any]) -> Instrument:
    return Instrument(d["symbol"], AssetClass(d["asset_class"]), d["currency"], d.get("exchange"))


def _contract_out(c: ContractSpec) -> dict[str, Any]:
    return {"sec_type": c.sec_type.value, "symbol": c.symbol, "currency": c.currency, "exchange": c.exchange}


def _contract_in(d: dict[str, Any]) -> ContractSpec:
    return ContractSpec(SecType(d["sec_type"]), d["symbol"], d["currency"], d["exchange"])
