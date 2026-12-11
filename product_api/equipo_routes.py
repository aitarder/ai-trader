"""Rutas del modo equipo (S23): ``/equipo/yo``, ``/equipo/conectados``, ``/equipo/latido``, ``/equipo/actividad``,
``/equipo/notas``. La lógica está en ``equipo.py`` (se prueba sin FastAPI); aquí, el cableado."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from product_api.equipo import LOCAL_USER, NOTE_KINDS, TeamProblemError, TeamService, _same


class HeartbeatIn(BaseModel):
    pantalla: str | None = Field(default=None, max_length=40)


class NoteIn(BaseModel):
    texto: str = Field(min_length=1, max_length=4000)
    tipo: str | None = None
    ref: str | None = Field(default=None, max_length=200)


class NoteEditIn(BaseModel):
    texto: str = Field(min_length=1, max_length=4000)


class CreateTeamIn(BaseModel):
    nombre_equipo: str = Field(min_length=1, max_length=60)
    usuario: str = Field(min_length=1, max_length=32)


class JoinIn(BaseModel):
    codigo: str = Field(min_length=1, max_length=40)
    usuario: str = Field(min_length=1, max_length=32)


def who(request: Request) -> str:
    """Usuario identificado por la dependencia de autenticación."""
    return str(getattr(request.state, "usuario", "local"))


def add_routes(app: FastAPI, team: TeamService, deps: Sequence[Any], api_token: str | None = None) -> None:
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
            "equipo": team.names,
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

    # --- S23b: crear el equipo e invitar desde la app ---------------------------------------------------------

    def store() -> Any:
        if team.store is None:
            raise HTTPException(503, "este servidor no guarda equipos creados desde la app")
        return team.store

    def member(request: Request) -> str:
        """Usuario real del equipo (no el «local» sin equipo: ahí aún hay que crearlo)."""
        user = who(request)
        if user == LOCAL_USER:
            raise HTTPException(409, "aún no hay equipo: créalo primero (POST /equipo/crear)")
        return user

    @app.get("/equipo/estado")  # sin autenticación: la pantalla de acceso lo pregunta antes de tener token
    def estado_equipo() -> dict[str, Any]:
        if team.store is None:
            return {"hay_equipo": bool(team.users), "nombre_equipo": None}
        return {"hay_equipo": team.store.has_team(), "nombre_equipo": team.store.team_name()}

    @app.post("/equipo/crear", status_code=201)
    def crear_equipo(body: CreateTeamIn, request: Request) -> dict[str, Any]:
        s = store()
        sent = request.headers.get("authorization", "")
        if api_token and not s.has_team() and not _same(sent, f"Bearer {api_token}"):
            # con un API_TOKEN único, nadie sin él puede quedarse con el equipo vacío
            raise HTTPException(401, "este servidor pide su token (API_TOKEN) para crear el equipo")
        return wrap(lambda: s.create_team(body.nombre_equipo, body.usuario))  # type: ignore[no-any-return]

    @app.post("/equipo/invitaciones", dependencies=guard, status_code=201)
    def crear_invitacion(request: Request) -> dict[str, Any]:
        return store().create_invite(member(request))  # type: ignore[no-any-return]

    @app.get("/equipo/invitaciones", dependencies=guard)
    def listar_invitaciones(request: Request) -> dict[str, Any]:
        member(request)
        return {"invitaciones": store().list_invites()}

    @app.delete("/equipo/invitaciones/{codigo}", dependencies=guard)
    def revocar_invitacion(codigo: str, request: Request) -> dict[str, Any]:
        member(request)
        return wrap(lambda: store().revoke_invite(codigo))  # type: ignore[no-any-return]

    @app.post("/equipo/unirse")  # sin autenticación: el código es la llave (5 fallos por IP cada 15 min)
    def unirse(body: JoinIn, request: Request) -> dict[str, Any]:
        ip = request.client.host if request.client else "desconocida"
        return wrap(lambda: store().join(body.codigo, body.usuario, ip))  # type: ignore[no-any-return]

    @app.get("/equipo/miembros", dependencies=guard)
    def miembros(request: Request) -> dict[str, Any]:
        s = store()
        return {"nombre_equipo": s.team_name(), "yo": who(request), "miembros": s.members()}

    @app.delete("/equipo/miembros/{usuario}", dependencies=guard)
    def quitar_miembro(usuario: str, request: Request) -> dict[str, Any]:
        user = member(request)
        result = wrap(lambda: store().remove_member(user, usuario))
        team.log(user, "miembro_quitado", {"usuario": usuario})
        return result  # type: ignore[no-any-return]
