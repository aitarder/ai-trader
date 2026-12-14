"""Rutas de ``/config-bot`` (S40). La lógica está en ``config_bot.py``; aquí, el cableado."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from product_api.conexiones import ConexionesService
from product_api.config_bot import ConfigBotError, ConfigBotService, ConfirmacionNecesariaError


class CambiosIn(BaseModel):
    cambios: dict[str, bool | int | float] = Field(default_factory=dict)
    confirmar_riesgo: bool = False


class EstrategiaIn(BaseModel):
    id: str = Field(max_length=60)
    activa: bool


class AvisosIn(BaseModel):
    recibir: dict[str, bool] = Field(default_factory=dict)


def add_routes(
    app: FastAPI,
    svc: ConfigBotService,
    conexiones: ConexionesService,
    deps: Sequence[Any],
    who: Callable[[Request], str],
    log: Callable[[Request, str, dict[str, Any]], None] | None = None,
) -> None:
    guard = list(deps)

    def wrap(fn: Callable[[], dict[str, Any]]) -> Any:
        try:
            return fn()
        except ConfirmacionNecesariaError as exc:
            return JSONResponse(
                status_code=409,
                content={"detail": str(exc), "necesita_confirmar": True, "cambios": exc.cambios},
            )
        except ConfigBotError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/config-bot", dependencies=guard)
    def leer() -> dict[str, Any]:
        data = svc.snapshot()
        secretos = conexiones.estado()["secretos"]
        data["claves"] = {n: bool(v) for n, v in secretos.items()}
        data["avisos"]["tema_puesto"] = bool(secretos.get("NTFY_TEMA"))
        return data

    @app.put("/config-bot", dependencies=guard)
    def guardar(body: CambiosIn, request: Request) -> Any:
        user = who(request)

        def go() -> dict[str, Any]:
            out = svc.guardar(body.cambios, user, confirmar_riesgo=body.confirmar_riesgo)
            if log and out["guardados"]:
                log(request, "config_bot", {"campos": [g["campo"] for g in out["guardados"]]})
            return out

        return wrap(go)

    @app.put("/config-bot/estrategias", dependencies=guard)
    def estrategia(body: EstrategiaIn, request: Request) -> Any:
        user = who(request)

        def go() -> dict[str, Any]:
            out = svc.set_estrategia(body.id, body.activa, user)
            if log:
                log(request, "config_estrategia", {"estrategia": body.id, "activa": body.activa})
            return out

        return wrap(go)

    @app.put("/config-bot/avisos", dependencies=guard)
    def avisos(body: AvisosIn, request: Request) -> Any:
        user = who(request)
        return wrap(lambda: {"recibir": svc.set_avisos(body.recibir, user)})

    @app.post("/config-bot/reiniciar", dependencies=guard)
    def reiniciar(request: Request) -> Any:
        return wrap(lambda: svc.reiniciar(who(request)))

    @app.get("/config-bot/historial", dependencies=guard)
    def historial(limite: int = 50) -> dict[str, Any]:
        return {"cambios": svc.historial(max(1, min(limite, 200)))}
