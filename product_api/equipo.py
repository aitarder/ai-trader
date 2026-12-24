"""Modo equipo (bloque S23): Carlos y Sebastián con la misma API, cada uno con su usuario.

La lógica está aquí y se prueba sin FastAPI; las rutas (``/equipo/...``) están en ``equipo_routes.py``.

- **Usuarios:** ``TEAM_USERS=carlos:<token>,sebas:<token>`` en ``.env``, o ``config/equipo.yaml`` (copia de
  ``config/equipo.example.yaml``; los tokens van en variables del ``.env``, nunca en el YAML). Sin usuarios definidos,
  la API funciona exactamente como antes (``API_TOKEN`` único o sin token).
- **Presencia:** cada app manda un latido cada ~30 s; "conectado" = latido en los últimos 90 s. Solo en memoria.
- **Actividad y notas:** archivos JSONL junto al diario (``equipo_actividad.jsonl`` y ``equipo_notas.jsonl``). Solo
  se añaden líneas; nada se borra (una nota "archivada" sigue en el archivo).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import re
import secrets
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.files import append_lines, read_lines, read_text, write_text

PRESENCE_SECONDS = 90
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
MIN_TOKEN_LENGTH = 16
NOTE_KINDS = ("decision", "backtest", "estrategia", "activo")
ACTIONS = ("modo", "capital", "kill_switch_on", "kill_switch_off", "backtest", "validacion", "chat", "nota")
LOCAL_USER = "local"  # sin modo equipo (o sin token): el único usuario
ADMIN_USER = "admin"  # entra con el API_TOKEN único estando el modo equipo activo
_SCREEN_RE = re.compile(r"^[A-Za-z0-9_ .áéíóúñÁÉÍÓÚÑ/-]{1,40}$")


class TeamProblemError(Exception):
    """Algo no válido en una petición del equipo (la ruta lo convierte en HTTP ``status``)."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


# --- usuarios --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TeamUser:
    name: str
    token: str = field(repr=False)


def _check_users(users: list[TeamUser]) -> tuple[TeamUser, ...]:
    names = [u.name for u in users]
    tokens = [u.token for u in users]
    if len(set(names)) != len(names):
        raise ValueError("hay un usuario repetido en el equipo")
    if len(set(tokens)) != len(tokens):
        raise ValueError("dos usuarios del equipo tienen el mismo token")
    return tuple(users)


def _make_user(name: str, token: str) -> TeamUser:
    name = name.strip().lower()
    token = token.strip()
    if not NAME_RE.match(name):
        raise ValueError(f"nombre de usuario no válido «{name}»: solo letras minúsculas, números, - y _")
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(f"el token de «{name}» es demasiado corto (mínimo {MIN_TOKEN_LENGTH} caracteres)")
    return TeamUser(name, token)


def parse_team_users(raw: str | None) -> tuple[TeamUser, ...]:
    """``"carlos:abc...,sebas:def..."`` → usuarios. Vacío o ``None`` = sin modo equipo. Lanza ``ValueError``."""
    if raw is None or not raw.strip():
        return ()
    users: list[TeamUser] = []
    for item in raw.split(","):
        if not item.strip():
            continue
        if ":" not in item:
            raise ValueError("TEAM_USERS debe tener la forma usuario:token,usuario:token")
        name, token = item.split(":", 1)
        users.append(_make_user(name, token))
    return _check_users(users)


def users_from_config(data: Mapping[str, Any], env: Mapping[str, str]) -> tuple[TeamUser, ...]:
    """Usuarios de ``config/equipo.yaml``: ``usuarios: [{nombre: carlos, token_env: TEAM_TOKEN_CARLOS}]``.

    El token se lee de la variable de ``env`` (el ``.env``); también se admite ``token:`` directo, pero el archivo
    de ejemplo del repo nunca lo lleva. Un usuario cuya variable no existe se ignora (el equipo se rellena poco a poco).
    """
    users: list[TeamUser] = []
    raw = data.get("usuarios") or []
    if not isinstance(raw, list):
        raise ValueError("config/equipo.yaml: «usuarios» debe ser una lista")
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("config/equipo.yaml: cada usuario debe tener nombre y token_env")
        name = str(item.get("nombre") or "")
        token = str(item.get("token") or "") or env.get(str(item.get("token_env") or ""), "")
        if not token:
            continue
        users.append(_make_user(name, token))
    return _check_users(users)


def merge_users(*groups: tuple[TeamUser, ...]) -> tuple[TeamUser, ...]:
    """Une grupos de usuarios; si un nombre sale dos veces, gana el primero."""
    seen: dict[str, TeamUser] = {}
    for group in groups:
        for user in group:
            seen.setdefault(user.name, user)
    return _check_users(list(seen.values()))


def check_exposed_host(host: str, *, users: tuple[TeamUser, ...], api_token: str | None) -> str | None:
    """``None`` si se puede escuchar en ``host``; si no, el motivo (en castellano) por el que no se arranca.

    En 127.0.0.1 no hace falta nada. En cualquier otra dirección (p. ej. la IP de Tailscale) tiene que haber
    tokens: usuarios del equipo o, como mínimo, el ``API_TOKEN`` único.
    """
    if host.strip().lower() in LOCAL_HOSTS:
        return None
    if users or api_token:
        return None
    return (
        f"No arranco en {host}: sin tokens, cualquiera que llegue a esa dirección podría parar el motor o cambiar el "
        "capital. Define los usuarios del equipo en el .env (TEAM_USERS=carlos:<token>,sebas:<token>) y vuelve a "
        "intentarlo. Mira servidor/GUIA_EQUIPO.md, paso 4."
    )


def identify(header: str | None, *, users: tuple[TeamUser, ...], api_token: str | None) -> str | None:
    """Usuario al que corresponde la cabecera ``Authorization``; ``None`` si el token no vale (HTTP 401).

    - Con ``users``: vale el token de cada uno (→ su nombre) y, si existe, el ``API_TOKEN`` (→ ``admin``).
    - Sin ``users``: igual que antes del modo equipo: con ``API_TOKEN`` hay que enviarlo; sin él, todo abierto.
    """
    sent = ""
    if header and header.startswith("Bearer "):
        sent = header[len("Bearer ") :]
    if not users:
        if api_token and not _same(header or "", f"Bearer {api_token}"):
            return None
        return LOCAL_USER
    for user in users:
        if sent and _same(sent, user.token):
            return user.name
    if api_token and sent and _same(sent, api_token):
        return ADMIN_USER
    return None


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# --- servicio --------------------------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in read_lines(path):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue  # una línea rota no tumba el resto
        if isinstance(item, dict):
            rows.append(item)
    return rows


class TeamService:
    """Presencia (memoria), actividad y notas (JSONL en ``directory``). Seguro entre hilos."""

    def __init__(
        self,
        directory: Path,
        *,
        enabled: bool,
        users: tuple[TeamUser, ...] = (),
        store: TeamStore | None = None,
    ) -> None:
        self.directory = directory
        self._enabled = enabled
        self.users = users
        self.store = store  # S23b: usuarios creados desde la app (se suman a ``users``)
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[datetime, str | None]] = {}

    @property
    def enabled(self) -> bool:
        """Modo equipo activo: configurado en el .env/YAML o con usuarios creados desde la app."""
        return self._enabled or (self.store is not None and self.store.has_stored_users())

    @property
    def names(self) -> list[str]:
        """Todos los miembros: los de configuración y los creados desde la app."""
        if self.store is None:
            return [u.name for u in self.users]
        return [m["usuario"] for m in self.store.members()]

    @property
    def activity_path(self) -> Path:
        return self.directory / "equipo_actividad.jsonl"

    @property
    def notes_path(self) -> Path:
        return self.directory / "equipo_notas.jsonl"

    def _append(self, path: Path, row: Mapping[str, Any]) -> None:
        with self._lock:
            append_lines(path, [json.dumps(dict(row), ensure_ascii=False)])

    # presencia

    def heartbeat(self, user: str, screen: str | None, now: datetime | None = None) -> None:
        shown = screen.strip() if screen and _SCREEN_RE.match(screen.strip()) else None
        with self._lock:
            self._seen[user] = (now or _now(), shown)

    def connected(self, now: datetime | None = None) -> list[dict[str, Any]]:
        at = now or _now()
        limit = timedelta(seconds=PRESENCE_SECONDS)
        with self._lock:
            rows = [(u, seen, screen) for u, (seen, screen) in self._seen.items() if at - seen <= limit]
        rows.sort(key=lambda r: r[0])
        return [
            {
                "usuario": u,
                "pantalla": screen,
                "visto": seen.isoformat(),
                "hace_segundos": max(0, int((at - seen).total_seconds())),
            }
            for u, seen, screen in rows
        ]

    # actividad

    def log(self, user: str, action: str, detail: Mapping[str, Any] | None = None, now: datetime | None = None) -> None:
        """Apunta quién hizo qué. Nunca falla: si no se puede escribir, la acción original sigue adelante."""
        row = {
            "id": uuid.uuid4().hex[:12],
            "at": (now or _now()).isoformat(),
            "usuario": user,
            "accion": action,
            "detalle": dict(detail or {}),
        }
        with contextlib.suppress(OSError, TeamProblemError):
            if self.enabled:
                self._append(self.activity_path, row)

    def activity(
        self, *, user: str | None = None, action: str | None = None, since: str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        """Lo más reciente primero. ``since`` = fecha ISO (``2026-12-01``): solo desde ese día."""
        rows = [
            r
            for r in _read_jsonl(self.activity_path)
            if (user is None or r.get("usuario") == user)
            and (action is None or r.get("accion") == action)
            and (since is None or str(r.get("at", ""))[: len(since)] >= since)
        ]
        rows.sort(key=lambda r: str(r.get("at", "")), reverse=True)
        n = max(1, min(limit, 1000))
        return {"total": len(rows), "actividad": rows[:n]}

    # notas

    def _fold_notes(self) -> dict[str, dict[str, Any]]:
        notes: dict[str, dict[str, Any]] = {}
        for ev in _read_jsonl(self.notes_path):
            nid = str(ev.get("id", ""))
            op = ev.get("op")
            if op == "crear":
                notes[nid] = {
                    "id": nid,
                    "autor": ev.get("autor"),
                    "creada": ev.get("at"),
                    "editada": None,
                    "texto": ev.get("texto", ""),
                    "tipo": ev.get("tipo"),
                    "ref": ev.get("ref"),
                    "archivada": False,
                }
            elif nid in notes and op == "editar":
                notes[nid]["texto"] = ev.get("texto", notes[nid]["texto"])
                notes[nid]["editada"] = ev.get("at")
            elif nid in notes and op == "archivar":
                notes[nid]["archivada"] = bool(ev.get("archivada", True))
        return notes

    def notes(
        self, *, kind: str | None = None, ref: str | None = None, archived: bool = False, limit: int = 200
    ) -> dict[str, Any]:
        """Notas, la más reciente primero. Por defecto sin las archivadas."""
        rows = [
            n
            for n in self._fold_notes().values()
            if (archived or not n["archivada"])
            and (kind is None or n["tipo"] == kind)
            and (ref is None or n["ref"] == ref)
        ]
        rows.sort(key=lambda n: str(n["creada"]), reverse=True)
        return {"total": len(rows), "notas": rows[: max(1, min(limit, 1000))]}

    def note_counts(self, kind: str) -> dict[str, int]:
        """Cuántas notas (sin archivar) tiene cada elemento de un tipo: para el botón «Nota (2)»."""
        counts: dict[str, int] = {}
        for n in self._fold_notes().values():
            if n["tipo"] == kind and not n["archivada"] and n["ref"]:
                counts[str(n["ref"])] = counts.get(str(n["ref"]), 0) + 1
        return counts

    def add_note(
        self, user: str, text: str, kind: str | None, ref: str | None, now: datetime | None = None
    ) -> dict[str, Any]:
        text = text.strip()
        if not text:
            raise TeamProblemError(422, "la nota está vacía")
        if len(text) > 4000:
            raise TeamProblemError(422, "la nota es demasiado larga (máximo 4000 caracteres)")
        if (kind is None) != (ref is None):
            raise TeamProblemError(422, "una nota ligada necesita tipo y referencia a la vez")
        if kind is not None and kind not in NOTE_KINDS:
            raise TeamProblemError(422, f"tipo debe ser uno de {list(NOTE_KINDS)}")
        if ref is not None and not 0 < len(ref.strip()) <= 200:
            raise TeamProblemError(422, "la referencia no es válida")
        at = (now or _now()).isoformat()
        nid = uuid.uuid4().hex[:12]
        self._append(
            self.notes_path,
            {
                "op": "crear",
                "id": nid,
                "at": at,
                "autor": user,
                "texto": text,
                "tipo": kind,
                "ref": ref.strip() if ref else None,
            },
        )
        self.log(user, "nota", {"id": nid, "tipo": kind, "ref": ref, "texto": text[:120]}, now)
        return self._fold_notes()[nid]

    def _own_note(self, user: str, nid: str) -> dict[str, Any]:
        note = self._fold_notes().get(nid)
        if note is None:
            raise TeamProblemError(404, "no existe esa nota")
        if note["autor"] != user:
            raise TeamProblemError(403, f"esa nota es de {note['autor']}: solo su autor puede cambiarla")
        return note

    def edit_note(self, user: str, nid: str, text: str, now: datetime | None = None) -> dict[str, Any]:
        self._own_note(user, nid)
        text = text.strip()
        if not text or len(text) > 4000:
            raise TeamProblemError(422, "el texto de la nota debe tener entre 1 y 4000 caracteres")
        self._append(self.notes_path, {"op": "editar", "id": nid, "at": (now or _now()).isoformat(), "texto": text})
        return self._fold_notes()[nid]

    def archive_note(self, user: str, nid: str, archived: bool = True, now: datetime | None = None) -> dict[str, Any]:
        self._own_note(user, nid)
        self._append(
            self.notes_path, {"op": "archivar", "id": nid, "at": (now or _now()).isoformat(), "archivada": archived}
        )
        return self._fold_notes()[nid]


# --- equipo creado desde la app (S23b) -------------------------------------------------------------------------
#
# Todo lo de arriba sigue igual (TEAM_USERS, config/equipo.yaml, API_TOKEN). Esto SE SUMA: usuarios guardados en
# ``<AI_TRADER_HOME>/equipo/usuarios.json`` (el token solo como hash sha256 + sal) e invitaciones de un solo uso en
# ``<AI_TRADER_HOME>/equipo/invitaciones.json``.

INVITE_HOURS = 48
INVITE_CODE_LENGTH = 8
INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sin 0/O/1/I/L: se lee y se dicta sin confusiones
MAX_FAILED_JOINS = 5
JOIN_WINDOW_MINUTES = 15
TEAM_NAME_MAX = 60


def _hash_token(token: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{token}".encode()).hexdigest()


def normalize_code(code: str) -> str:
    """``" k7mq-4xpd "`` → ``"K7MQ4XPD"`` (se admiten espacios y guiones al escribirlo)."""
    return re.sub(r"[\s-]", "", code).upper()


def _read_json(path: Path) -> dict[str, Any]:
    """Lo guardado, o ``{}`` si el archivo todavía no existe.

    Si existe y no se puede leer, 503. Antes se tomaba por vacío: la API dejaba entrar a cualquiera sin token y el
    siguiente cambio guardaba el archivo sin los demás usuarios.
    """
    try:
        data = json.loads(read_text(path))
        if not isinstance(data, dict):
            raise ValueError("no es un objeto JSON")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise TeamProblemError(
            503,
            f"no se puede leer equipo/{path.name} (dañado u ocupado por otro programa), así que no se puede comprobar "
            "quién entra. Si sigue igual, quítalo de la carpeta de datos y crea el equipo otra vez.",
        ) from exc
    return data


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    write_text(path, json.dumps(dict(data), ensure_ascii=False, indent=2))


class TeamStore:
    """Usuarios e invitaciones guardados en disco (``directory`` = ``<AI_TRADER_HOME>/equipo``). Seguro entre hilos."""

    def __init__(self, directory: Path, *, static_users: tuple[TeamUser, ...] = ()) -> None:
        self.directory = directory
        self.static_users = static_users  # los de TEAM_USERS / config: cuentan para «ya hay equipo»
        self._lock = threading.RLock()
        self._failed: dict[str, list[datetime]] = {}

    @property
    def users_path(self) -> Path:
        return self.directory / "usuarios.json"

    @property
    def invites_path(self) -> Path:
        return self.directory / "invitaciones.json"

    # lectura

    def _users(self) -> list[dict[str, Any]]:
        raw = _read_json(self.users_path).get("usuarios")
        return [u for u in raw if isinstance(u, dict)] if isinstance(raw, list) else []

    def team_name(self) -> str | None:
        name = _read_json(self.users_path).get("nombre_equipo")
        return str(name) if name else None

    def stored_names(self) -> list[str]:
        return [str(u.get("nombre")) for u in self._users()]

    def has_stored_users(self) -> bool:
        return bool(self._users())

    def has_team(self) -> bool:
        return bool(self.static_users) or self.has_stored_users()

    def members(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = [
            {"usuario": u.name, "origen": "configuracion", "desde": None} for u in self.static_users
        ]
        known = {r["usuario"] for r in rows}
        rows += [
            {"usuario": str(u.get("nombre")), "origen": "app", "desde": u.get("creado")}
            for u in self._users()
            if str(u.get("nombre")) not in known
        ]
        return rows

    def identify(self, token: str) -> str | None:
        """Nombre del usuario guardado cuyo token es ``token``; ``None`` si ninguno."""
        if not token:
            return None
        found: str | None = None
        for u in self._users():  # sin cortar al primero: el tiempo no delata nada
            if u.get("revocada"):  # S27: llave revocada desde la app (el miembro sigue, su token ya no vale)
                continue
            if _same(_hash_token(token, str(u.get("sal", ""))), str(u.get("hash", ""))):
                found = str(u.get("nombre"))
        return found

    # escritura de usuarios

    def _add_user(self, name: str, now: datetime) -> str:
        """Añade ``name`` con un token nuevo (se devuelve una sola vez). Llamar con el candado tomado."""
        data = _read_json(self.users_path)
        users = [u for u in data.get("usuarios", []) if isinstance(u, dict)]
        token = secrets.token_urlsafe(24)
        salt = secrets.token_hex(8)
        users.append({"nombre": name, "sal": salt, "hash": _hash_token(token, salt), "creado": now.isoformat()})
        data["usuarios"] = users
        _write_json(self.users_path, data)
        return token

    def _valid_name(self, name: str) -> str:
        name = name.strip().lower()
        if not NAME_RE.match(name):
            raise TeamProblemError(422, "el usuario solo puede tener letras minúsculas, números, - y _ (máximo 32)")
        if name in {m["usuario"] for m in self.members()} or name in (ADMIN_USER, LOCAL_USER):
            raise TeamProblemError(409, f"el usuario «{name}» ya existe: elige otro nombre")
        return name

    def create_team(self, team_name: str, user: str, now: datetime | None = None) -> dict[str, str]:
        """Primer usuario (administrador). Solo si todavía no hay ningún usuario, ni de configuración ni guardado."""
        team_name = team_name.strip()
        if not 0 < len(team_name) <= TEAM_NAME_MAX:
            raise TeamProblemError(422, f"el nombre del equipo debe tener entre 1 y {TEAM_NAME_MAX} caracteres")
        with self._lock:
            if self.has_team():
                raise TeamProblemError(409, "ya hay un equipo creado: pide un código de invitación para unirte")
            name = self._valid_name(user)
            data = _read_json(self.users_path)
            data["nombre_equipo"] = team_name
            _write_json(self.users_path, data)
            token = self._add_user(name, now or _now())
        return {"token": token, "usuario": name}

    # invitaciones

    def _invites(self) -> list[dict[str, Any]]:
        raw = _read_json(self.invites_path).get("invitaciones")
        return [i for i in raw if isinstance(i, dict)] if isinstance(raw, list) else []

    def _save_invites(self, rows: list[dict[str, Any]]) -> None:
        _write_json(self.invites_path, {"invitaciones": rows})

    @staticmethod
    def _state(inv: Mapping[str, Any], now: datetime) -> str:
        if inv.get("usada_por"):
            return "usada"
        if inv.get("revocada"):
            return "revocada"
        if str(inv.get("caduca", "")) <= now.isoformat():
            return "caducada"
        return "activa"

    def create_invite(self, by: str, now: datetime | None = None) -> dict[str, Any]:
        at = now or _now()
        with self._lock:
            rows = self._invites()
            taken = {str(i.get("codigo")) for i in rows}
            code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))
            while code in taken:
                code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))
            inv = {
                "codigo": code,
                "creada_por": by,
                "creada": at.isoformat(),
                "caduca": (at + timedelta(hours=INVITE_HOURS)).isoformat(),
                "usada_por": None,
                "revocada": False,
            }
            self._save_invites([*rows, inv])
        return {**inv, "estado": "activa"}

    def list_invites(self, now: datetime | None = None) -> list[dict[str, Any]]:
        at = now or _now()
        with self._lock:
            rows = [{**i, "estado": self._state(i, at)} for i in self._invites()]
        rows.sort(key=lambda r: str(r.get("creada", "")), reverse=True)
        return rows

    def revoke_invite(self, code: str, now: datetime | None = None) -> dict[str, Any]:
        at = now or _now()
        code = normalize_code(code)
        with self._lock:
            rows = self._invites()
            for inv in rows:
                if inv.get("codigo") == code:
                    if self._state(inv, at) == "usada":
                        raise TeamProblemError(400, "ese código ya se usó: no hay nada que revocar")
                    inv["revocada"] = True
                    self._save_invites(rows)
                    return {**inv, "estado": "revocada"}
        raise TeamProblemError(404, "no existe esa invitación")

    # unirse (sin autenticación): con límite de intentos fallidos por IP

    def _blocked(self, ip: str, now: datetime) -> bool:
        limit = now - timedelta(minutes=JOIN_WINDOW_MINUTES)
        recent = [t for t in self._failed.get(ip, []) if t > limit]
        self._failed[ip] = recent
        return len(recent) >= MAX_FAILED_JOINS

    def join(self, code: str, user: str, ip: str, now: datetime | None = None) -> dict[str, str]:
        at = now or _now()
        with self._lock:
            if self._blocked(ip, at):
                raise TeamProblemError(
                    429, f"demasiados intentos fallidos: espera {JOIN_WINDOW_MINUTES} minutos antes de probar otra vez"
                )
            try:
                return self._join(normalize_code(code), user, at)
            except TeamProblemError as p:
                if p.status == 400:  # solo cuenta el código malo, no un nombre repetido
                    self._failed.setdefault(ip, []).append(at)
                raise

    def _join(self, code: str, user: str, at: datetime) -> dict[str, str]:
        rows = self._invites()
        inv = next((i for i in rows if _same(str(i.get("codigo", "")), code)), None)
        if inv is None:
            raise TeamProblemError(400, "ese código no existe: revisa que lo has copiado entero")
        state = self._state(inv, at)
        if state == "usada":
            raise TeamProblemError(400, "ese código ya se ha usado: pide uno nuevo")
        if state == "caducada":
            raise TeamProblemError(400, f"ese código ha caducado (valen {INVITE_HOURS} horas): pide uno nuevo")
        if state == "revocada":
            raise TeamProblemError(400, "ese código se ha cancelado: pide uno nuevo")
        name = self._valid_name(user)
        token = self._add_user(name, at)
        inv["usada_por"] = name
        inv["usada"] = at.isoformat()
        self._save_invites(rows)
        return {"token": token, "usuario": name}

    # miembros

    # S27: llaves (tokens) por usuario: ver, revocar y renovar sin quitar al miembro

    def key_rows(self) -> list[dict[str, Any]]:
        """Una fila por miembro con el estado de su llave (nunca el token ni su hash)."""
        rows: list[dict[str, Any]] = [
            {"usuario": u.name, "origen": "configuracion", "creada": None, "estado": "activa", "gestionable": False}
            for u in self.static_users
        ]
        known = {r["usuario"] for r in rows}
        rows += [
            {
                "usuario": str(u.get("nombre")),
                "origen": "app",
                "creada": u.get("creado"),
                "estado": "revocada" if u.get("revocada") else "activa",
                "revocada": u.get("revocada"),
                "gestionable": True,
            }
            for u in self._users()
            if str(u.get("nombre")) not in known
        ]
        return rows

    def _edit_user(self, actor: str, name: str, edit: Callable[[dict[str, Any]], None]) -> None:
        name = name.strip().lower()
        if name == actor:
            raise TeamProblemError(400, "no puedes cambiar tu propia llave desde aquí: otro miembro debe hacerlo")
        with self._lock:
            if name in {u.name for u in self.static_users}:
                raise TeamProblemError(400, f"«{name}» está definido en el .env o en config/equipo.yaml: cámbialo allí")
            data = _read_json(self.users_path)
            users = [u for u in data.get("usuarios", []) if isinstance(u, dict)]
            target = next((u for u in users if u.get("nombre") == name), None)
            if target is None:
                raise TeamProblemError(404, f"no existe el miembro «{name}»")
            edit(target)
            data["usuarios"] = users
            _write_json(self.users_path, data)

    def revoke_key(self, actor: str, name: str, now: datetime | None = None) -> dict[str, Any]:
        """Invalida el token de ``name`` (efecto inmediato). El miembro y su historial se conservan."""
        at = (now or _now()).isoformat()

        def edit(u: dict[str, Any]) -> None:
            u["revocada"] = at

        self._edit_user(actor, name, edit)
        return {"ok": True, "revocada": name.strip().lower()}

    def renew_key(self, actor: str, name: str, now: datetime | None = None) -> dict[str, str]:
        """Token nuevo para ``name`` (se devuelve una sola vez); el viejo deja de valer. Reactiva una llave revocada."""
        token = secrets.token_urlsafe(24)
        salt = secrets.token_hex(8)
        at = (now or _now()).isoformat()

        def edit(u: dict[str, Any]) -> None:
            u["sal"] = salt
            u["hash"] = _hash_token(token, salt)
            u["renovada"] = at
            u.pop("revocada", None)

        self._edit_user(actor, name, edit)
        return {"token": token, "usuario": name.strip().lower()}

    def remove_member(self, actor: str, name: str) -> dict[str, Any]:
        name = name.strip().lower()
        if name == actor:
            raise TeamProblemError(400, "no puedes quitarte a ti mismo")
        with self._lock:
            if name in {u.name for u in self.static_users}:
                raise TeamProblemError(400, f"«{name}» está definido en el .env o en config/equipo.yaml: quítalo allí")
            data = _read_json(self.users_path)
            users = [u for u in data.get("usuarios", []) if isinstance(u, dict)]
            kept = [u for u in users if u.get("nombre") != name]
            if len(kept) == len(users):
                raise TeamProblemError(404, f"no existe el miembro «{name}»")
            data["usuarios"] = kept
            _write_json(self.users_path, data)
        return {"ok": True, "quitado": name}


def identify_with_store(
    header: str | None, *, users: tuple[TeamUser, ...], store: TeamStore | None, api_token: str | None
) -> str | None:
    """Como ``identify`` pero sumando los usuarios guardados desde la app. Sin ninguno guardado, es ``identify``."""
    if store is None or not store.has_stored_users():
        return identify(header, users=users, api_token=api_token)
    sent = header[len("Bearer ") :] if header and header.startswith("Bearer ") else ""
    for user in users:
        if sent and _same(sent, user.token):
            return user.name
    stored = store.identify(sent)
    if stored is not None:
        return stored
    if api_token and sent and _same(sent, api_token):
        return ADMIN_USER
    return None
