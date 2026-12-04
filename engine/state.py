"""Estado del motor que debe sobrevivir a un reinicio (modo paper/live).

- Kill-switch (``KillSwitch.to_dict``): si estaba activo, sigue activo al arrancar.
- Capital asignado vigente.
- Stops de las posiciones abiertas (dirección y ``stop_distance`` de la propuesta que las abrió).
- Órdenes enviadas aún sin ejecutar (para no duplicarlas).
- Última vela evaluada de cada activo (para no volver a decidir sobre la misma vela tras reiniciar).
- Último ``now`` (el reloj nunca retrocede).

Se guarda en JSON con escritura atómica (archivo temporal + renombrado).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from core.contracts import Direction, Instrument
from engine.journal import instrument_from_dict, instrument_to_dict


@dataclass(frozen=True, slots=True)
class StopInfo:
    """Stop de una posición abierta: el nivel se calcula sobre el precio medio de la posición."""

    direction: Direction  # LONG o SHORT
    stop_distance: float  # fracción del precio (de la propuesta que abrió la posición)

    def level(self, avg_price: float) -> float:
        """Precio que dispara el stop."""
        if self.direction is Direction.LONG:
            return avg_price * (1 - self.stop_distance)
        return avg_price * (1 + self.stop_distance)

    def hit(self, avg_price: float, close: float) -> bool:
        """True si el cierre ha cruzado el stop."""
        level = self.level(avg_price)
        return close <= level if self.direction is Direction.LONG else close >= level


@dataclass(frozen=True, slots=True)
class PendingOrder:
    """Orden enviada al broker y aún sin ejecución."""

    submitted_at: datetime
    direction: Direction
    quantity: float  # sin signo, como ``RiskVerdict.approved_quantity``
    price: float  # último cierre al enviarla (para proyectar la exposición)
    stop_distance: float
    costs: float = 0.0  # costes estimados por risk/ (el estado proyectado los descuenta del cash)


@dataclass
class EngineState:
    """Estado persistente del motor."""

    allocated_capital: float
    kill_switch: dict[str, Any] = field(default_factory=lambda: {"active": False, "reason": "", "activated_at": None})
    stops: dict[Instrument, StopInfo] = field(default_factory=dict)
    pending: dict[Instrument, PendingOrder] = field(default_factory=dict)
    last_seen: dict[Instrument, datetime] = field(default_factory=dict)
    last_now: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "allocated_capital": self.allocated_capital,
            "kill_switch": self.kill_switch,
            "stops": [
                {"instrument": instrument_to_dict(i), "direction": s.direction.value, "stop_distance": s.stop_distance}
                for i, s in self.stops.items()
            ],
            "pending": [
                {
                    "instrument": instrument_to_dict(i),
                    "submitted_at": p.submitted_at.isoformat(),
                    "direction": p.direction.value,
                    "quantity": p.quantity,
                    "price": p.price,
                    "stop_distance": p.stop_distance,
                    "costs": p.costs,
                }
                for i, p in self.pending.items()
            ],
            "last_seen": [
                {"instrument": instrument_to_dict(i), "at": t.isoformat()} for i, t in self.last_seen.items()
            ],
            "last_now": self.last_now.isoformat() if self.last_now else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EngineState:
        if data.get("version") != 1:
            raise ValueError(f"versión de estado del motor no soportada: {data.get('version')!r}")
        return cls(
            allocated_capital=float(data["allocated_capital"]),
            kill_switch=dict(data["kill_switch"]),
            stops={
                instrument_from_dict(e["instrument"]): StopInfo(Direction(e["direction"]), float(e["stop_distance"]))
                for e in data["stops"]
            },
            pending={
                instrument_from_dict(e["instrument"]): PendingOrder(
                    submitted_at=datetime.fromisoformat(e["submitted_at"]),
                    direction=Direction(e["direction"]),
                    quantity=float(e["quantity"]),
                    price=float(e["price"]),
                    stop_distance=float(e["stop_distance"]),
                    costs=float(e.get("costs", 0.0)),
                )
                for e in data["pending"]
            },
            last_seen={
                instrument_from_dict(e["instrument"]): datetime.fromisoformat(e["at"]) for e in data["last_seen"]
            },
            last_now=datetime.fromisoformat(data["last_now"]) if data.get("last_now") else None,
        )


def save_state(state: EngineState, path: Path) -> None:
    """Escritura atómica: nunca queda un archivo a medias."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(state.to_dict(), fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def load_state(path: Path) -> EngineState | None:
    """Estado guardado, o ``None`` si no existe (primer arranque)."""
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: el estado del motor debe ser un objeto JSON")
    return EngineState.from_dict(data)
