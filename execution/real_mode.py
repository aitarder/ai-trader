"""Modo dinero real (bloque S33): la puerta, con confirmación de los dos. **Se entrega APAGADO.**

La cuenta real de IBKR sigue bloqueada (``execution/settings.py``) salvo que se cumplan TODAS estas condiciones a la
vez, comprobadas aquí de forma determinista (sin IA ni azar):

1. ``config/real.yaml`` existe (no se sube a git) con ``enabled: true``. El ejemplo del repo viene en ``false``.
2. Los **dos** usuarios de ``confirmers`` (p. ej. ``carlos`` y ``sebas``) han confirmado desde la app, cada uno con su
   propio token, en las últimas ``confirmation_hours`` horas. Uno solo no basta y nadie puede confirmar por el otro.
3. Nadie ha pulsado «Apagar dinero real» después. Cualquiera de los dos lo apaga al instante y sin pedir permiso.
4. La pérdida acumulada en real no ha llegado a ``max_loss``: si llega, el modo se apaga solo y hay que volver a
   confirmar los dos.

Con la puerta abierta el motor real (``python -m engine.live --bucle --real``) opera con:

- **capital asignado** = ``start_capital`` y, cada ``scale_every_days`` días con resultado neto positivo, sube un
  ``scale_step`` hasta ``capital_cap`` como mucho (nunca sube con pérdidas; escalado gradual);
- **solo las estrategias de** ``approved_strategies`` (las que aprobaron validación y paper); lista vacía = no opera;
- su propio estado, libro y diario en ``engine_state/real/``, separado del paper.

El kill-switch («parar todo») sigue igual de visible y funciona igual en real.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import load_config

STATE_FILE = "modo_real.json"


class RealModeError(ValueError):
    """Configuración del modo real inválida o paso no permitido."""


@dataclass(frozen=True, slots=True)
class RealModeConfig:
    enabled: bool = False
    confirmers: tuple[str, ...] = ("carlos", "sebas")
    confirmation_hours: float = 24.0
    start_capital: float = 1_000.0
    capital_cap: float = 5_000.0
    scale_step: float = 500.0
    scale_every_days: int = 14
    max_loss: float = 500.0  # pérdida neta acumulada en real que apaga el modo
    approved_strategies: tuple[str, ...] = ()
    account: str = ""  # cuenta real de IBKR (U...); vacío = no arranca
    require_ready: bool = True  # S44: no abre si tools.listo_para_real no da todo ✓ (salvo anulación de los dos)
    state_dir: Path = field(default=Path("engine_state/real"))

    def __post_init__(self) -> None:
        if len(set(self.confirmers)) < 2:
            raise RealModeError("real.confirmers: hacen falta dos personas distintas")
        for name, value in (
            ("start_capital", self.start_capital),
            ("capital_cap", self.capital_cap),
            ("max_loss", self.max_loss),
            ("confirmation_hours", self.confirmation_hours),
        ):
            if not value > 0:
                raise RealModeError(f"real.{name} debe ser positivo")
        if self.start_capital > self.capital_cap:
            raise RealModeError("real.start_capital no puede pasar de capital_cap")
        if self.scale_step < 0 or self.scale_every_days < 1:
            raise RealModeError("real.scale_step >= 0 y scale_every_days >= 1")
        if self.max_loss >= self.capital_cap:
            raise RealModeError("real.max_loss debe ser menor que capital_cap")
        if self.account and self.account.upper().startswith(("DU", "DF")):
            raise RealModeError("real.account es una cuenta paper (DU/DF): pon la cuenta real (U...)")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> RealModeConfig:
        data = data or {}
        enabled = data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise RealModeError(f"real.enabled debe ser true o false, recibido {enabled!r}")
        return cls(
            enabled=enabled,
            confirmers=tuple(str(c).strip().lower() for c in data.get("confirmers") or ("carlos", "sebas")),
            confirmation_hours=float(data.get("confirmation_hours", 24.0)),
            start_capital=float(data.get("start_capital", 1_000.0)),
            capital_cap=float(data.get("capital_cap", 5_000.0)),
            scale_step=float(data.get("scale_step", 500.0)),
            scale_every_days=int(data.get("scale_every_days", 14)),
            max_loss=float(data.get("max_loss", 500.0)),
            approved_strategies=tuple(str(s) for s in data.get("approved_strategies") or ()),
            account=str(data.get("account") or "").strip(),
            require_ready=bool(data.get("require_ready", True)),
            state_dir=Path(str(data.get("state_dir") or "engine_state/real")),
        )

    @classmethod
    def from_config(cls) -> RealModeConfig:
        return cls.from_dict(load_config("real"))


@dataclass(frozen=True, slots=True)
class Gate:
    """Foto de la puerta: abierta o no, y por qué."""

    open: bool
    reasons: tuple[str, ...]
    confirmations: Mapping[str, str]  # usuario → cuándo confirmó (ISO)
    capital: float
    switched_off: str | None = None


class RealMode:
    """Estado del modo real en ``<state_dir>/modo_real.json``. Todas las decisiones son deterministas."""

    def __init__(
        self,
        config: RealModeConfig,
        state_dir: Path | None = None,
        readiness: Callable[[], tuple[bool, str]] | None = None,
    ) -> None:
        self.config = config
        self._readiness = readiness  # S44: (¿todo ✓?, motivo); por defecto tools.listo_para_real.check_default
        self.path = (state_dir or config.state_dir) / STATE_FILE

    # --- estado en disco

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"confirmations": {}, "switched_off": None, "history": []}
        return data if isinstance(data, dict) else {"confirmations": {}, "switched_off": None, "history": []}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _log(self, data: dict[str, Any], now: datetime, who: str, what: str) -> None:
        history = list(data.get("history") or [])
        history.append({"at": now.isoformat(), "quien": who, "que": what})
        data["history"] = history[-200:]

    # --- acciones (cada una queda en el historial)

    def confirm(self, user: str, now: datetime) -> Gate:
        """``user`` confirma. Solo cuentan los dos de ``confirmers``; cada uno se confirma a sí mismo."""
        who = user.strip().lower()
        if who not in self.config.confirmers:
            raise RealModeError(
                f"{user!r} no está entre quienes pueden confirmar ({', '.join(self.config.confirmers)})"
            )
        if not self.config.enabled:
            raise RealModeError("el modo real está apagado en config/real.yaml (enabled: false)")
        data = self._load()
        confirmations = dict(data.get("confirmations") or {})
        confirmations[who] = now.isoformat()
        data["confirmations"] = confirmations
        data["switched_off"] = None
        self._log(data, now, who, "confirma dinero real")
        self._save(data)
        return self.gate(now)

    def override_ready(self, user: str, now: datetime, reason: str) -> None:
        """S44: anulación EXPLÍCITA de «listo para real». Cada uno de los dos la firma con un motivo; caduca igual que
        la confirmación y queda en el historial. Sin los dos no vale."""
        who = user.strip().lower()
        if who not in self.config.confirmers:
            raise RealModeError(f"{user!r} no puede anular (solo {', '.join(self.config.confirmers)})")
        if len(reason.strip()) < 10:
            raise RealModeError("explica el motivo de la anulación (mínimo 10 caracteres)")
        data = self._load()
        override = dict(data.get("override") or {})
        override[who] = now.isoformat()
        data["override"] = override
        self._log(data, now, who, f"ANULA «listo para real»: {reason.strip()}")
        self._save(data)

    def _ready_reason(self, data: dict[str, Any], now: datetime) -> str | None:
        """Motivo por el que «listo para real» bloquea, o ``None`` si no bloquea (todo ✓ o anulado por los dos)."""
        if not self.config.require_ready:
            return None
        window = timedelta(hours=self.config.confirmation_hours)
        stamps = {k: v for k, v in (data.get("override") or {}).items() if k in self.config.confirmers}
        if len(stamps) == len(self.config.confirmers) and all(
            now - datetime.fromisoformat(str(v)) <= window for v in stamps.values()
        ):
            return None
        try:
            if self._readiness is not None:
                ok, why = self._readiness()
            else:
                from tools.listo_para_real import check_default

                ok, why = check_default()
        except Exception as exc:  # noqa: BLE001 - ante dudas, cerrado
            return f"no se pudo comprobar listo_para_real: {exc}"
        return None if ok else why

    def switch_off(self, user: str, now: datetime, reason: str = "apagado a mano") -> Gate:
        """Cualquiera lo apaga, al instante: se borran las dos confirmaciones."""
        data = self._load()
        data["confirmations"] = {}
        data["override"] = {}
        data["switched_off"] = f"{reason} ({user}, {now.isoformat(timespec='minutes')})"
        self._log(data, now, user, f"apaga dinero real: {reason}")
        self._save(data)
        return self.gate(now)

    # --- consulta

    def gate(self, now: datetime, *, net_pnl: float = 0.0, days_positive: Sequence[bool] = ()) -> Gate:
        """¿Está abierta la puerta en ``now``? ``net_pnl``: resultado neto acumulado en real (para ``max_loss``)."""
        data = self._load()
        confirmations: dict[str, str] = {
            str(k): str(v) for k, v in (data.get("confirmations") or {}).items() if k in self.config.confirmers
        }
        reasons: list[str] = []
        if not self.config.enabled:
            reasons.append("apagado en la configuración (config/real.yaml, enabled: false)")
        if not self.config.account:
            reasons.append("falta la cuenta real (real.account)")
        if not self.config.approved_strategies:
            reasons.append("ninguna estrategia aprobada para real (real.approved_strategies)")
        window = timedelta(hours=self.config.confirmation_hours)
        for person in self.config.confirmers:
            at = confirmations.get(person)
            if at is None:
                reasons.append(f"falta la confirmación de {person}")
            elif now - datetime.fromisoformat(at) > window:
                reasons.append(f"la confirmación de {person} caducó (más de {self.config.confirmation_hours:g} h)")
        not_ready = self._ready_reason(data, now)
        if not_ready:
            reasons.append(not_ready)
        if net_pnl <= -self.config.max_loss:
            reasons.append(f"pérdida máxima en real alcanzada ({net_pnl:,.2f} ≤ -{self.config.max_loss:,.2f})")
        if data.get("switched_off"):
            reasons.append(f"apagado: {data['switched_off']}")
        return Gate(
            open=not reasons,
            reasons=tuple(dict.fromkeys(reasons)),
            confirmations=confirmations,
            capital=scaled_capital(self.config, days_positive),
            switched_off=data.get("switched_off"),
        )

    def history(self) -> list[dict[str, Any]]:
        return list(self._load().get("history") or [])


def scaled_capital(config: RealModeConfig, periods_positive: Sequence[bool]) -> float:
    """Escalado gradual: empieza en ``start_capital`` y sube ``scale_step`` por cada periodo de ``scale_every_days``
    con resultado neto positivo; un periodo negativo lo baja un escalón (nunca por debajo del inicio ni por encima del
    tope). ``periods_positive``: un bool por periodo cerrado, del más antiguo al más reciente."""
    capital = config.start_capital
    for good in periods_positive:
        capital = capital + config.scale_step if good else capital - config.scale_step
        capital = min(config.capital_cap, max(config.start_capital, capital))
    return capital


def periods_from_equity(points: Sequence[tuple[datetime, float]], every_days: int) -> list[bool]:
    """Un bool por periodo CERRADO de ``every_days`` días: ¿acabó con más equity que empezó?"""
    if not points:
        return []
    ordered = sorted(points)
    start = ordered[0][0]
    out: list[bool] = []
    first_value = ordered[0][1]
    boundary = start + timedelta(days=every_days)
    last_value = first_value
    for at, value in ordered:
        while at >= boundary:
            out.append(last_value > first_value)
            first_value = last_value
            boundary += timedelta(days=every_days)
        last_value = value
    return out


def now_utc() -> datetime:
    return datetime.now(UTC)
