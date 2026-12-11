"""Rutas de ``/conexiones`` (S26). La lógica está en ``conexiones.py``; aquí, el cableado."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from product_api.conexiones import ConexionError, ConexionesService


class ConexionesIn(BaseModel):
    ibkr_host: str | None = Field(default=None, max_length=200)
    ibkr_puerto: int | None = None
    ibkr_cuenta: str | None = Field(default=None, max_length=40)
    ia: str | None = None
    ollama_url: str | None = Field(default=None, max_length=300)
    bot_donde: str | None = None


class SecretoIn(BaseModel):
    nombre: str = Field(max_length=60)
    valor: str = Field(max_length=500)


def add_routes(
    app: FastAPI,
    svc: ConexionesService,
    deps: Sequence[Any],
    log: Callable[[Request, str, dict[str, Any]], None] | None = None,
) -> None:
    guard = list(deps)

    def wrap(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return fn()
        except ConexionError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/conexiones", dependencies=guard)
    def leer() -> dict[str, Any]:
        return svc.get()

    @app.put("/conexiones", dependencies=guard)
    def guardar(body: ConexionesIn, request: Request) -> dict[str, Any]:
        data = wrap(lambda: svc.put(body.model_dump(exclude_none=True)))
        if log:
            log(request, "conexiones", {"campos": sorted(body.model_dump(exclude_none=True))})
        return data

    @app.put("/conexiones/secretos", dependencies=guard)
    def secreto(body: SecretoIn, request: Request) -> dict[str, Any]:
        out = wrap(lambda: svc.set_secret(body.nombre, body.valor))
        if log:  # nunca el valor
            log(request, "conexiones_secreto", {"nombre": body.nombre, "donde": out["donde"]})
        return out

    @app.get("/conexiones/estado", dependencies=guard)
    def estado() -> dict[str, Any]:
        return svc.estado()

    @app.post("/conexiones/probar/{que}", dependencies=guard)
    def probar(que: str) -> dict[str, Any]:
        return wrap(lambda: svc.probar(que))
