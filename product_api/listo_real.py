"""«¿Listo para dinero real?» (bloque S44): endpoint de SOLO LECTURA sobre ``tools/listo_para_real.py``.

- ``GET /listo-para-real``: cada criterio con ✓/✗, valor, objetivo y qué falta (diario del paper de IBKR y del paper
  interno). Nunca abre ni cierra nada: la puerta de verdad es ``execution/real_mode.py`` (confirman los dos).
- ``POST /dinero-real/anular-listo`` ``{"motivo": "..."}``: UNO de los dos firma la anulación de «listo para real»
  (hace falta que firmen los dos, con motivo; queda en el historial). El nombre sale del token, no del cuerpo.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from execution.real_mode import RealMode, RealModeConfig, RealModeError
from tools.listo_para_real import evaluate_all, to_dict


class AnularIn(BaseModel):
    motivo: str = Field(min_length=10, max_length=300)


def add_routes(
    app: FastAPI,
    deps: Sequence[Any],
    who: Callable[[Request], str],
    *,
    report: Callable[[], dict[str, Any]] = lambda: to_dict(evaluate_all()),
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    guard = list(deps)

    @app.get("/listo-para-real", dependencies=guard)
    def listo() -> dict[str, Any]:
        try:
            return report()
        except (OSError, ValueError, FileNotFoundError) as exc:
            raise HTTPException(500, f"no se pudo evaluar: {exc}") from exc

    @app.post("/dinero-real/anular-listo", dependencies=guard)
    def anular(request: Request, body: AnularIn) -> dict[str, str]:
        try:
            RealMode(RealModeConfig.from_config()).override_ready(who(request), clock(), body.motivo)
        except RealModeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"estado": "anulación registrada; hace falta que firmen los dos"}
