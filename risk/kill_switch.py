"""Kill-switch: botón de parada. Mientras esté activo no se abre ninguna posición nueva (cerrar sí se puede).

Se activa a mano (app/API) o solo, al llegar al drawdown máximo, y **solo una persona** lo desactiva.
``to_dict``/``from_dict`` permiten al motor (S5) guardarlo entre reinicios.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any


class KillSwitch:
    """Estado del botón de parada. Activarlo otra vez conserva el primer motivo y la primera fecha."""

    def __init__(self) -> None:
        self._active = False
        self._reason = ""
        self._activated_at: datetime | None = None

    @property
    def active(self) -> bool:
        """True si está activo."""
        return self._active

    @property
    def reason(self) -> str:
        """Motivo de la activación ("" si está inactivo)."""
        return self._reason

    @property
    def activated_at(self) -> datetime | None:
        """Cuándo se activó (None si está inactivo)."""
        return self._activated_at

    def activate(self, reason: str, now: datetime) -> None:
        """Activa el kill-switch. Si ya estaba activo no cambia nada."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now debe llevar zona horaria (UTC)")
        if not reason.strip():
            raise ValueError("el kill-switch siempre explica por qué se activa")
        if self._active:
            return
        self._active = True
        self._reason = reason
        self._activated_at = now

    def deactivate(self) -> None:
        """Desactiva el kill-switch. Solo debe llamarse por orden de una persona."""
        self._active = False
        self._reason = ""
        self._activated_at = None

    def to_dict(self) -> dict[str, Any]:
        """Estado serializable (JSON) para guardarlo entre reinicios."""
        return {
            "active": self._active,
            "reason": self._reason,
            "activated_at": self._activated_at.isoformat() if self._activated_at else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> KillSwitch:
        """Reconstruye el estado guardado con ``to_dict``."""
        switch = cls()
        active = data.get("active", False)
        if not isinstance(active, bool):
            raise ValueError(f"'active' debe ser true o false, recibido {active!r}")
        if active:
            raw = data.get("activated_at")
            if not isinstance(raw, str):
                raise ValueError("un kill-switch activo necesita 'activated_at'")
            switch.activate(str(data.get("reason") or "restaurado"), datetime.fromisoformat(raw))
        return switch
