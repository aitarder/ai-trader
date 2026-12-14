"""Rutas de seguridad (S27): ``/seguridad/pin*``, ``/seguridad/eventos``, ``/seguridad/integridad`` y las llaves del
equipo (``/equipo/llaves``). La lógica está en ``seguridad.py`` y ``equipo.py``; aquí, el cableado."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from product_api.equipo import LOCAL_USER, TeamProblemError, TeamService
from product_api.seguridad import SecurityError, SecurityService


class PinCreateIn(BaseModel):
    pin: str = Field(min_length=1, max_length=40)
    minutos_inactividad: int | None = None


class PinChangeIn(BaseModel):
    actual: str = Field(min_length=1, max_length=40)
    nuevo: str = Field(min_length=1, max_length=40)
    minutos_inactividad: int | None = None


class PinMinutesIn(BaseModel):
    actual: str = Field(min_length=1, max_length=40)
    minutos_inactividad: int


class PinIn(BaseModel):
    pin: str = Field(min_length=1, max_length=40)


def _who(request: Request) -> str:
    return str(getattr(request.state, "usuario", LOCAL_USER))


def add_routes(app: FastAPI, sec: SecurityService, team: TeamService, deps: Sequence[Any]) -> None:
    guard = list(deps)

    def wrap(fn: Any) -> Any:
        try:
            return fn()
        except SecurityError as e:
            body = {"detail": e.detail, **e.extra}
            headers = {"Retry-After": str(e.extra["espera_segundos"])} if e.extra.get("espera_segundos") else None
            raise HTTPException(e.status, body if e.extra else e.detail, headers=headers) from e
        except TeamProblemError as p:
            raise HTTPException(p.status, p.detail) from p

    # --- PIN ----------------------------------------------------------------------------------------------

    @app.get("/seguridad/pin", dependencies=guard)
    def pin_estado() -> dict[str, Any]:
        return sec.pin.status()

    @app.post("/seguridad/pin", dependencies=guard, status_code=201)
    def pin_crear(body: PinCreateIn, request: Request) -> dict[str, Any]:
        wrap(lambda: sec.pin.create(body.pin, body.minutos_inactividad))
        sec.log(_who(request), "pin_creado", {"minutos_inactividad": sec.pin.status()["minutos_inactividad"]})
        return sec.pin.status()

    def checked(request: Request, fn: Any) -> None:
        """Ejecuta ``fn`` (que comprueba el PIN actual) y apunta los fallos."""
        try:
            fn()
        except SecurityError as e:
            if e.status in (401, 429):
                ip = request.client.host if request.client else "desconocida"
                sec.log(_who(request), "pin_bloqueado" if e.status == 429 else "pin_fallido", {"ip": ip, **e.extra})
            raise

    @app.put("/seguridad/pin", dependencies=guard)
    def pin_cambiar(body: PinChangeIn, request: Request) -> dict[str, Any]:
        wrap(lambda: checked(request, lambda: sec.pin.change(body.actual, body.nuevo, body.minutos_inactividad)))
        sec.log(_who(request), "pin_cambiado")
        return sec.pin.status()

    @app.put("/seguridad/pin/inactividad", dependencies=guard)
    def pin_inactividad(body: PinMinutesIn, request: Request) -> dict[str, Any]:
        wrap(lambda: checked(request, lambda: sec.pin.set_minutes(body.actual, body.minutos_inactividad)))
        return sec.pin.status()

    @app.post("/seguridad/pin/quitar", dependencies=guard)
    def pin_quitar(body: PinIn, request: Request) -> dict[str, Any]:
        wrap(lambda: checked(request, lambda: sec.pin.remove(body.pin)))
        sec.log(_who(request), "pin_quitado")
        return sec.pin.status()

    @app.post("/seguridad/pin/verificar", dependencies=guard)
    def pin_verificar(body: PinIn, request: Request) -> dict[str, Any]:
        wrap(lambda: checked(request, lambda: sec.pin.verify(body.pin)))
        return {"ok": True, **sec.pin.status()}

    # --- eventos e integridad -------------------------------------------------------------------------------

    @app.get("/seguridad/eventos", dependencies=guard)
    def eventos(limite: int = 100) -> dict[str, Any]:
        return sec.events(limite)

    @app.get("/seguridad/integridad", dependencies=guard)
    def integridad(recalcular: bool = False) -> dict[str, Any]:
        return sec.integrity(recalcular)

    # --- llaves del equipo (extiende S23b) ----------------------------------------------------------------

    def store() -> Any:
        if team.store is None:
            raise HTTPException(503, "este servidor no guarda equipos creados desde la app")
        return team.store

    def member(request: Request) -> str:
        user = _who(request)
        if user == LOCAL_USER:
            raise HTTPException(409, "aún no hay equipo: créalo primero (POST /equipo/crear)")
        return user

    @app.get("/equipo/llaves", dependencies=guard)
    def llaves(request: Request) -> dict[str, Any]:
        rows = []
        for k in store().key_rows():
            seen = sec.last_seen(k["usuario"])
            rows.append({**k, "ultimo_uso": seen["visto"] if seen else None, "desde": seen["desde"] if seen else None})
        return {"yo": _who(request), "llaves": rows}

    @app.delete("/equipo/llaves/{usuario}", dependencies=guard)
    def revocar(usuario: str, request: Request) -> dict[str, Any]:
        actor = member(request)
        out = wrap(lambda: store().revoke_key(actor, usuario))
        sec.log(actor, "llave_revocada", {"usuario": usuario.strip().lower()})
        return out  # type: ignore[no-any-return]

    @app.post("/equipo/llaves/{usuario}/renovar", dependencies=guard)
    def renovar(usuario: str, request: Request) -> dict[str, Any]:
        actor = member(request)
        out = wrap(lambda: store().renew_key(actor, usuario))
        sec.log(actor, "llave_renovada", {"usuario": usuario.strip().lower()})
        return out  # type: ignore[no-any-return]
