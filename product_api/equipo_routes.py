"""Rutas del modo equipo (S23): ``/equipo/yo``, ``/equipo/conectados``, ``/equipo/latido``, ``/equipo/actividad``,
``/equipo/notas``. La lógica está en ``equipo.py`` (se prueba sin FastAPI); aquí, el cableado."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from product_api.equipo import NOTE_KINDS, TeamProblemError, TeamService


class HeartbeatIn(BaseModel):
    pantalla: str | None = Field(default=None, max_length=40)


class NoteIn(BaseModel):
    texto: str = Field(min_length=1, max_length=4000)
    tipo: str | None = None
    ref: str | None = Field(default=None, max_length=200)


class NoteEditIn(BaseModel):
    texto: str = Field(min_length=1, max_length=4000)


def who(request: Request) -> str:
    """Usuario identificado por la dependencia de autenticación."""
    return str(getattr(request.state, "usuario", "local"))


def add_routes(app: FastAPI, team: TeamService, deps: Sequence[Any]) -> None:
    guard = list(deps)

    def wrap(fn: Any) -> Any:
        try:
            return fn()
        except TeamProblemError as p:
            raise HTTPException(p.status, p.detail) from p

    @app.get("/equipo/yo", dependencies=guard)
    def yo(request: Request) -> dict[str, Any]:
        return {
            "usuario": who(request),
            "modo_equipo": team.enabled,
            "equipo": [u.name for u in team.users],
            "tipos_nota": list(NOTE_KINDS),
        }

    @app.post("/equipo/latido", dependencies=guard)
    def latido(body: HeartbeatIn, request: Request) -> dict[str, Any]:
        user = who(request)
        team.heartbeat(user, body.pantalla)
        return {"ok": True, "usuario": user}

    @app.get("/equipo/conectados", dependencies=guard)
    def conectados() -> dict[str, Any]:
        return {"conectados": team.connected()}

    @app.get("/equipo/actividad", dependencies=guard)
    def actividad(
        usuario: str | None = None, accion: str | None = None, desde: str | None = None, limite: int = 100
    ) -> dict[str, Any]:
        return team.activity(user=usuario, action=accion, since=desde, limit=limite)

    @app.get("/equipo/notas", dependencies=guard)
    def notas(
        tipo: str | None = None, ref: str | None = None, archivadas: bool = False, limite: int = 200
    ) -> dict[str, Any]:
        return team.notes(kind=tipo, ref=ref, archived=archivadas, limit=limite)

    @app.get("/equipo/notas/conteo", dependencies=guard)
    def conteo(tipo: str) -> dict[str, Any]:
        if tipo not in NOTE_KINDS:
            raise HTTPException(422, f"tipo debe ser uno de {list(NOTE_KINDS)}")
        return {"tipo": tipo, "conteos": team.note_counts(tipo)}

    @app.post("/equipo/notas", dependencies=guard, status_code=201)
    def crear_nota(body: NoteIn, request: Request) -> dict[str, Any]:
        return wrap(lambda: team.add_note(who(request), body.texto, body.tipo, body.ref))  # type: ignore[no-any-return]

    @app.put("/equipo/notas/{nota_id}", dependencies=guard)
    def editar_nota(nota_id: str, body: NoteEditIn, request: Request) -> dict[str, Any]:
        return wrap(lambda: team.edit_note(who(request), nota_id, body.texto))  # type: ignore[no-any-return]

    @app.post("/equipo/notas/{nota_id}/archivar", dependencies=guard)
    def archivar_nota(nota_id: str, request: Request, restaurar: bool = False) -> dict[str, Any]:
        return wrap(lambda: team.archive_note(who(request), nota_id, not restaurar))  # type: ignore[no-any-return]
