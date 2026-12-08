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

import hmac
import json
import re
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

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


def identify(
    header: str | None, *, users: tuple[TeamUser, ...], api_token: str | None
) -> str | None:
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
    for line in path.read_text(encoding="utf-8").splitlines():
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

    def __init__(self, directory: Path, *, enabled: bool, users: tuple[TeamUser, ...] = ()) -> None:
        self.directory = directory
        self.enabled = enabled  # modo equipo configurado: solo entonces se apunta la actividad
        self.users = users
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[datetime, str | None]] = {}

    @property
    def activity_path(self) -> Path:
        return self.directory / "equipo_actividad.jsonl"

    @property
    def notes_path(self) -> Path:
        return self.directory / "equipo_notas.jsonl"

    def _append(self, path: Path, row: Mapping[str, Any]) -> None:
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(dict(row), ensure_ascii=False) + "\n")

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
        if not self.enabled:
            return
        row = {
            "id": uuid.uuid4().hex[:12],
            "at": (now or _now()).isoformat(),
            "usuario": user,
            "accion": action,
            "detalle": dict(detail or {}),
        }
        try:
            self._append(self.activity_path, row)
        except OSError:
            return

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
