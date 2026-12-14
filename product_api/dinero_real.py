"""Rutas del modo dinero real (bloque S33). La lógica y las reglas están en ``execution/real_mode.py``.

- ``GET /dinero-real``: ¿puerta abierta?, por qué no, quién ha confirmado, capital de hoy, tope y pérdida máxima.
- ``POST /dinero-real/confirmar``: confirma el usuario que hace la petición (su token del modo equipo). Nadie puede
  confirmar por otro: el nombre sale del token, no del cuerpo.
- ``POST /dinero-real/apagar`` ``{"motivo": "..."}``: cualquiera de los dos lo apaga al instante.

Confirmar no arranca nada: el motor real se arranca aparte (``python -m engine.live --bucle --real``) y comprueba la
puerta en cada paso.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from execution.real_mode import Gate, RealMode, RealModeConfig, RealModeError


class OffIn(BaseModel):
    motivo: str = Field(default="apagado desde la app", max_length=200)


def _view(real: RealMode, gate: Gate) -> dict[str, Any]:
    cfg = real.config
    return {
        "abierto": gate.open,
        "motivos": list(gate.reasons),
        "configurado": cfg.enabled,
        "confirman": list(cfg.confirmers),
        "confirmaciones": dict(gate.confirmations),
        "horas_validez": cfg.confirmation_hours,
        "capital_hoy": gate.capital,
        "capital_tope": cfg.capital_cap,
        "perdida_maxima": cfg.max_loss,
        "estrategias": list(cfg.approved_strategies),
        "apagado": gate.switched_off,
        "historial": real.history()[-20:],
    }


def add_routes(
    app: FastAPI,
    deps: Sequence[Any],
    who: Callable[[Request], str],
    *,
    real: Callable[[], RealMode] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    guard = list(deps)

    def load() -> RealMode:
        if real is not None:
            return real()
        try:
            return RealMode(RealModeConfig.from_config())
        except RealModeError as exc:
            raise HTTPException(500, f"config/real no es válida: {exc}") from exc

    @app.get("/dinero-real", dependencies=guard)
    def estado() -> dict[str, Any]:
        r = load()
        return _view(r, r.gate(clock()))

    @app.post("/dinero-real/confirmar", dependencies=guard)
    def confirmar(request: Request) -> dict[str, Any]:
        r = load()
        try:
            gate = r.confirm(who(request), clock())
        except RealModeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return _view(r, gate)

    @app.post("/dinero-real/apagar", dependencies=guard)
    def apagar(request: Request, body: OffIn | None = None) -> dict[str, Any]:
        r = load()
        gate = r.switch_off(who(request), clock(), (body or OffIn()).motivo)
        return _view(r, gate)
