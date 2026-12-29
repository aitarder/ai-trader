"""Estado del motor que debe sobrevivir a un reinicio (modo paper/live).

- Kill-switch (``KillSwitch.to_dict``): si estaba activo, sigue activo al arrancar.
- Capital asignado vigente.
- Stops de las posiciones abiertas (dirección, tipo y ``stop_distance`` de la propuesta que las abrió).
- Órdenes enviadas aún sin ejecutar (para no duplicarlas) y entradas soltadas sin ejecución (canceladas o
  anuladas por el kill-switch: si su ejecución llega tarde, recupera su stop aunque el motor se haya reiniciado).
- Número del último lote de ejecuciones apuntado en el diario (para que el broker no lo repita tras un reinicio).
- Última vela evaluada de cada activo (para no volver a decidir sobre la misma vela tras reiniciar).
- Último ``now`` (el reloj nunca retrocede).
- S36: libro de operaciones cerradas (presupuesto diario del director) y contador del techo diario de ``risk/``.

Se guarda en JSON con escritura atómica (archivo temporal + renombrado).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from core.contracts import Direction, Instrument, StopKind
from core.files import write_text
from core.stops import TrailTighten
from engine.journal import instrument_from_dict, instrument_to_dict, parse_dt


@dataclass(frozen=True, slots=True)
class StopInfo:
    """Stop de una posición abierta (respaldo del que vive en el broker, decisión #29).

    Fijo: el nivel sale del precio medio de la posición. Trailing: sale del mejor cierre visto desde la entrada,
    guardado como ``best_ratio`` = mejor cierre / precio medio (el máximo en largos, el mínimo en cortos; ``None`` =
    aún ninguno). Es una razón y no un precio para que un split no lo descuadre: el broker reajusta el precio medio
    y el cociente sigue valiendo.
    """

    direction: Direction  # LONG o SHORT
    stop_distance: float  # fracción del precio (de la propuesta que abrió la posición)
    kind: StopKind = StopKind.FIXED
    best_ratio: float | None = None
    breakeven: bool = False  # tras la primera salida parcial el stop no queda peor que el precio medio (como el broker)
    tighten: TrailTighten | None = None  # decisión #60: tras la parcial, el trailing se acerca al ir ganando

    @property
    def distance(self) -> float:
        """Distancia de ahora al mejor precio: la inicial, o menos si el trailing se va cerrando."""
        if self.tighten is None or self.kind is not StopKind.TRAILING:
            return self.stop_distance
        return self.tighten.distance(self.stop_distance, self.best_ratio, long=self.direction is Direction.LONG)

    def level(self, avg_price: float) -> float:
        """Precio que dispara el stop."""
        base = avg_price
        if self.kind is StopKind.TRAILING and self.best_ratio is not None:
            ratio = max(1.0, self.best_ratio) if self.direction is Direction.LONG else min(1.0, self.best_ratio)
            base = avg_price * ratio
        if self.direction is Direction.LONG:
            level = base * (1 - self.distance)
            return max(level, avg_price) if self.breakeven else level
        level = base * (1 + self.distance)
        return min(level, avg_price) if self.breakeven else level

    def hit(self, avg_price: float, close: float) -> bool:
        """True si el cierre ha cruzado el stop."""
        level = self.level(avg_price)
        return close <= level if self.direction is Direction.LONG else close >= level

    def advanced(self, avg_price: float, close: float) -> StopInfo:
        """Stop trailing con el mejor cierre actualizado (un stop fijo no cambia)."""
        if self.kind is not StopKind.TRAILING:
            return self
        ratio = close / avg_price
        best = ratio if self.best_ratio is None else self.best_ratio
        best = max(best, ratio) if self.direction is Direction.LONG else min(best, ratio)
        return self if best == self.best_ratio else replace(self, best_ratio=best)


@dataclass(frozen=True, slots=True)
class PendingOrder:
    """Orden enviada al broker y aún sin ejecución."""

    submitted_at: datetime
    direction: Direction
    quantity: float  # sin signo, como ``RiskVerdict.approved_quantity``
    price: float  # último cierre al enviarla (para proyectar la exposición)
    stop_distance: float
    stop_kind: StopKind = StopKind.FIXED
    costs: float = 0.0  # costes estimados por risk/ (el estado proyectado los descuenta del cash)
    # Posición (con signo) que había al enviarla: lo que ya se haya ejecutado (posición − base) no se vuelve a
    # proyectar. None = desconocida (estado guardado por una versión anterior): se proyecta la orden entera.
    base_quantity: float | None = None
    partial: bool = False  # S38: salida parcial (FLAT de solo una parte): no quita el stop del resto
    # S38: niveles de salida parcial del plan del director para esta entrada (``PartialState.to_dict``), guardados
    # con la orden: si el motor se reinicia antes de ver la ejecución, el plan del director (en memoria) ya no está.
    partials: dict[str, Any] | None = None
    # Lo ya ejecutado (sin signo). IBKR reparte una orden en varias ejecuciones: así la segunda se reconoce como de la
    # misma orden y no como un stop del broker o una orden manual.
    filled: float = 0.0

    def takes(self, fill_quantity: float) -> bool:
        """True si una ejecución con signo puede ser de esta orden: mismo sentido y, en una salida parcial, sin pasar
        de lo que le falta (una venta mayor es el stop del broker, que saltó antes de poder cancelarlo)."""
        if self.direction is Direction.FLAT:
            if self.base_quantity and (fill_quantity > 0) == (self.base_quantity > 0):
                return False
            left = self.quantity - self.filled
            return not self.partial or abs(fill_quantity) <= left + 1e-9 * max(1.0, self.quantity)
        return (fill_quantity > 0) == (self.direction is Direction.LONG)

    def remaining(self, current_quantity: float) -> float:
        """Cantidad aún por ejecutar de una entrada, vista la posición actual (ejecuciones parciales)."""
        if self.base_quantity is None or self.direction is Direction.FLAT:
            return self.quantity
        sign = 1.0 if self.direction is Direction.LONG else -1.0
        done = max(0.0, (current_quantity - self.base_quantity) * sign)
        return max(0.0, self.quantity - done)


@dataclass
class EngineState:
    """Estado persistente del motor."""

    allocated_capital: float
    kill_switch: dict[str, Any] = field(default_factory=lambda: {"active": False, "reason": "", "activated_at": None})
    stops: dict[Instrument, StopInfo] = field(default_factory=dict)
    pending: dict[Instrument, PendingOrder] = field(default_factory=dict)
    released: dict[Instrument, PendingOrder] = field(default_factory=dict)
    last_batch: int | None = None
    last_seen: dict[Instrument, datetime] = field(default_factory=dict)
    last_now: datetime | None = None
    director: dict[str, Any] = field(default_factory=dict)  # memoria del director (salida por tiempo, S9)
    # S17 (decisión #31): hasta cuándo se han mirado las acciones corporativas, posición (cantidad, precio medio)
    # vista en el paso anterior (para cuadrar un split con el broker) y activos sin operar hoy porque no cuadró.
    actions_checked_at: datetime | None = None
    known_positions: dict[Instrument, tuple[float, float]] = field(default_factory=dict)
    action_blocked: dict[Instrument, str] = field(default_factory=dict)  # activo → día UTC (AAAA-MM-DD)
    # Splits con broker real: el último de cada activo que ya se apuntó, y los que se conocen por los datos pero el
    # broker aún no ha aplicado a la posición (activo → desde cuándo se espera).
    broker_splits: dict[Instrument, datetime] = field(default_factory=dict)
    split_waiting: dict[Instrument, datetime] = field(default_factory=dict)
    delisted: dict[Instrument, datetime] = field(default_factory=dict)  # deslistados ya liquidados (S13)
    # S36: operaciones cerradas netas de costes (para el presupuesto diario del director) y contador del techo diario de
    # entradas de risk/ (``DailyEntryLimit.to_dict``). Vacíos = estado guardado por una versión anterior.
    ledger: dict[str, Any] = field(default_factory=dict)
    entry_limit: dict[str, Any] = field(default_factory=dict)
    # S38: salidas parciales por activo (``engine.partial_exits.PartialState.to_dict``).
    partials: dict[Instrument, dict[str, Any]] = field(default_factory=dict)
    # Pausa tras un stop: activo → (cuándo saltó, lado de la posición cerrada). Lo usa ``reentry_cooldown_hours``.
    stopped_out: dict[Instrument, tuple[datetime, Direction]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "allocated_capital": self.allocated_capital,
            "kill_switch": self.kill_switch,
            "stops": [
                {
                    "instrument": instrument_to_dict(i),
                    "direction": s.direction.value,
                    "stop_distance": s.stop_distance,
                    "kind": s.kind.value,
                    "best_ratio": s.best_ratio,
                    "breakeven": s.breakeven,
                    "tighten": None if s.tighten is None else s.tighten.to_dict(),
                }
                for i, s in self.stops.items()
            ],
            "pending": [_pending_out(i, p) for i, p in self.pending.items()],
            "released": [_pending_out(i, p) for i, p in self.released.items()],
            "last_batch": self.last_batch,
            "last_seen": [
                {"instrument": instrument_to_dict(i), "at": t.isoformat()} for i, t in self.last_seen.items()
            ],
            "last_now": self.last_now.isoformat() if self.last_now else None,
            "director": self.director,
            "actions_checked_at": self.actions_checked_at.isoformat() if self.actions_checked_at else None,
            "known_positions": [
                {"instrument": instrument_to_dict(i), "quantity": q, "avg_price": a}
                for i, (q, a) in self.known_positions.items()
            ],
            "action_blocked": [{"instrument": instrument_to_dict(i), "day": d} for i, d in self.action_blocked.items()],
            "broker_splits": _times_out(self.broker_splits),
            "split_waiting": _times_out(self.split_waiting),
            "delisted": _times_out(self.delisted),
            "ledger": self.ledger,
            "entry_limit": self.entry_limit,
            "partials": [{"instrument": instrument_to_dict(i), **v} for i, v in self.partials.items()],
            "stopped_out": [
                {"instrument": instrument_to_dict(i), "at": t.isoformat(), "direction": d.value}
                for i, (t, d) in self.stopped_out.items()
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EngineState:
        if data.get("version") != 1:
            raise ValueError(f"versión de estado del motor no soportada: {data.get('version')!r}")
        return cls(
            allocated_capital=float(data["allocated_capital"]),
            kill_switch=dict(data["kill_switch"]),
            stops={
                instrument_from_dict(e["instrument"]): StopInfo(
                    Direction(e["direction"]),
                    float(e["stop_distance"]),
                    StopKind(e.get("kind", StopKind.FIXED.value)),
                    None if e.get("best_ratio") is None else float(e["best_ratio"]),
                    bool(e.get("breakeven", False)),
                    TrailTighten.from_dict(e.get("tighten")),
                )
                for e in data["stops"]
            },
            pending=dict(_pending_in(e) for e in data["pending"]),
            released=dict(_pending_in(e) for e in data.get("released", [])),
            last_batch=None if data.get("last_batch") is None else int(data["last_batch"]),
            last_seen={instrument_from_dict(e["instrument"]): parse_dt(e["at"]) for e in data["last_seen"]},
            last_now=parse_dt(data["last_now"]) if data.get("last_now") else None,
            director=dict(data.get("director") or {}),
            actions_checked_at=parse_dt(data["actions_checked_at"]) if data.get("actions_checked_at") else None,
            known_positions={
                instrument_from_dict(e["instrument"]): (float(e["quantity"]), float(e["avg_price"]))
                for e in data.get("known_positions", [])
            },
            action_blocked={
                instrument_from_dict(e["instrument"]): str(e["day"]) for e in data.get("action_blocked", [])
            },
            delisted={instrument_from_dict(e["instrument"]): parse_dt(e["at"]) for e in data.get("delisted", [])},
            ledger=dict(data.get("ledger") or {}),
            entry_limit=dict(data.get("entry_limit") or {}),
            partials={
                instrument_from_dict(e["instrument"]): {k: v for k, v in e.items() if k != "instrument"}
                for e in data.get("partials", [])
            },
            broker_splits=_times_in(data.get("broker_splits", [])),
            split_waiting=_times_in(data.get("split_waiting", [])),
            stopped_out={
                instrument_from_dict(e["instrument"]): (parse_dt(e["at"]), Direction(e["direction"]))
                for e in data.get("stopped_out", [])
            },
        )


def _pending_out(instrument: Instrument, p: PendingOrder) -> dict[str, Any]:
    return {
        "instrument": instrument_to_dict(instrument),
        "submitted_at": p.submitted_at.isoformat(),
        "direction": p.direction.value,
        "quantity": p.quantity,
        "price": p.price,
        "stop_distance": p.stop_distance,
        "stop_kind": p.stop_kind.value,
        "costs": p.costs,
        "base_quantity": p.base_quantity,
        "partial": p.partial,
        "partials": p.partials,
        "filled": p.filled,
    }


def _times_out(times: Mapping[Instrument, datetime]) -> list[dict[str, Any]]:
    return [{"instrument": instrument_to_dict(i), "at": t.isoformat()} for i, t in times.items()]


def _times_in(raw: Iterable[dict[str, Any]]) -> dict[Instrument, datetime]:
    return {instrument_from_dict(e["instrument"]): parse_dt(e["at"]) for e in raw}


def _pending_in(e: dict[str, Any]) -> tuple[Instrument, PendingOrder]:
    base = e.get("base_quantity")
    return instrument_from_dict(e["instrument"]), PendingOrder(
        submitted_at=parse_dt(e["submitted_at"]),
        direction=Direction(e["direction"]),
        quantity=float(e["quantity"]),
        price=float(e["price"]),
        stop_distance=float(e["stop_distance"]),
        stop_kind=StopKind(e.get("stop_kind", StopKind.FIXED.value)),
        costs=float(e.get("costs", 0.0)),
        base_quantity=None if base is None else float(base),
        partial=bool(e.get("partial", False)),
        partials=e.get("partials") if isinstance(e.get("partials"), dict) else None,
        filled=float(e.get("filled", 0.0)),
    )


def save_state(state: EngineState, path: Path) -> None:
    """Escritura atómica: nunca queda un archivo a medias."""
    write_text(path, json.dumps(state.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))


def load_state(path: Path) -> EngineState | None:
    """Estado guardado, o ``None`` si no existe (primer arranque)."""
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: el estado del motor debe ser un objeto JSON")
    return EngineState.from_dict(data)
