"""Kill-switch: botón de parada. Mientras esté activo no se abre ninguna posición nueva (cerrar sí se puede).

Decisión #28: al saltar, el motor además **cierra todas las posiciones abiertas** (``closes_positions``), salvo
si saltó por **estado inválido** (``invalid_state``: equity NaN, datos corruptos): con datos en los que no se
puede confiar solo se bloquea y se avisa, no se cierra nada.

Se activa a mano (app/API) o solo, al llegar al drawdown máximo, y **solo una persona** lo desactiva. Con
``kill_switch_auto: false`` en ``config/risk_limits`` (decisión #36) solo se activa a mano.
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
        self._invalid_state = False

    @property
    def invalid_state(self) -> bool:
        """True si saltó por estado inválido (datos no fiables): bloquea entradas pero NO se cierra nada."""
        return self._active and self._invalid_state

    @property
    def closes_positions(self) -> bool:
        """True si el motor debe cerrar todas las posiciones (activo y no por estado inválido)."""
        return self._active and not self._invalid_state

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

    def activate(self, reason: str, now: datetime, *, invalid_state: bool = False) -> None:
        """Activa el kill-switch. Si ya estaba activo no cambia nada (ni el motivo ni si cierra o no).

        ``invalid_state=True``: salta porque el estado de la cuenta no es fiable; solo bloquea, no cierra."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now debe llevar zona horaria (UTC)")
        if not reason.strip():
            raise ValueError("el kill-switch siempre explica por qué se activa")
        if self._active:
            return
        self._active = True
        self._reason = reason
        self._activated_at = now
        self._invalid_state = invalid_state

    def deactivate(self) -> None:
        """Desactiva el kill-switch. Solo debe llamarse por orden de una persona."""
        self._active = False
        self._reason = ""
        self._activated_at = None
        self._invalid_state = False

    def to_dict(self) -> dict[str, Any]:
        """Estado serializable (JSON) para guardarlo entre reinicios."""
        return {
            "active": self._active,
            "reason": self._reason,
            "activated_at": self._activated_at.isoformat() if self._activated_at else None,
            "invalid_state": self._invalid_state,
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
            invalid = data.get("invalid_state", False)
            if not isinstance(invalid, bool):
                raise ValueError(f"'invalid_state' debe ser true o false, recibido {invalid!r}")
            switch.activate(str(data.get("reason") or "restaurado"), datetime.fromisoformat(raw), invalid_state=invalid)
        return switch
