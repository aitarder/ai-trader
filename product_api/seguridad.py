"""Seguridad de la app (bloque S27): PIN de bloqueo, registro de eventos e integridad de archivos.

Todo es nuevo y apagable: sin PIN guardado no se bloquea nada; sin manifiesto de integridad solo se avisa.

- **PIN** (``<carpeta>/seguridad/pin.json``): solo se guarda un hash scrypt con sal, nunca el PIN. Tras 5 fallos
  seguidos hay que esperar 30 s, y la espera se duplica con cada fallo más (máximo 1 hora). El bloqueo de la pantalla
  lo hace la app; este archivo solo guarda y comprueba el PIN. El PIN **no sustituye al token** de la API: es el
  candado de la pantalla si alguien coge tu ordenador abierto.
- **Eventos** (``seguridad_eventos.jsonl``): PIN fallido, llaves revocadas, integridad... También se copian a la
  actividad del equipo (``/equipo/actividad``) cuando el modo equipo está activo.
- **Integridad**: ``tools/generar_manifiesto.py`` crea en el build un ``manifiesto_integridad.json`` con el sha256 de
  los archivos de la app. Al arrancar se recalculan y se comparan. Si falta el manifiesto, se avisa (no se bloquea).
  Aviso honesto: protege contra cambios accidentales o parciales; quien pueda cambiar los archivos también podría
  cambiar el manifiesto. Contra eso sirve la firma del instalador (opcional, documentada).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.paths import REPO_DIR

PIN_MIN, PIN_MAX = 4, 12
MAX_FREE_FAILS = 5  # a partir del 5.º fallo seguido empieza la espera
BASE_WAIT_SECONDS = 30
MAX_WAIT_SECONDS = 3600
IDLE_MINUTES_DEFAULT = 5
IDLE_MINUTES_RANGE = (1, 240)
MANIFEST_NAME = "manifiesto_integridad.json"
MANIFEST_ENV = "AI_TRADER_MANIFIESTO"

EVENT_ACTIONS = (
    "pin_creado",
    "pin_cambiado",
    "pin_quitado",
    "pin_fallido",
    "pin_bloqueado",
    "pin_correcto",
    "llave_revocada",
    "llave_renovada",
    "integridad_ok",
    "integridad_modificada",
    "integridad_sin_manifiesto",
)


class SecurityError(Exception):
    def __init__(self, status: int, detail: str, extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.extra = dict(extra or {})


def _now() -> datetime:
    return datetime.now(UTC)


def _scrypt(pin: str, salt: str) -> str:
    return hashlib.scrypt(pin.encode(), salt=salt.encode(), n=2**14, r=8, p=1, dklen=32).hex()


def wait_seconds(fails: int) -> int:
    """Espera tras ``fails`` fallos seguidos: 0 hasta el 4.º; 30 s en el 5.º y el doble con cada uno más."""
    if fails < MAX_FREE_FAILS:
        return 0
    return int(min(BASE_WAIT_SECONDS * 2 ** min(fails - MAX_FREE_FAILS, 20), MAX_WAIT_SECONDS))


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(data), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    with contextlib.suppress(OSError):
        path.chmod(0o600)


class PinStore:
    """PIN de la app guardado como hash, con espera creciente tras fallos. Seguro entre hilos."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "pin.json"
        self._lock = threading.RLock()

    def _data(self) -> dict[str, Any]:
        return _read_json(self.path)

    def enabled(self) -> bool:
        return bool(self._data().get("hash"))

    @staticmethod
    def _check_format(pin: str) -> str:
        pin = pin.strip()
        if not (pin.isascii() and pin.isdigit() and PIN_MIN <= len(pin) <= PIN_MAX):
            raise SecurityError(422, f"el PIN son entre {PIN_MIN} y {PIN_MAX} números")
        return pin

    @staticmethod
    def _check_minutes(minutes: int | None) -> int:
        value = IDLE_MINUTES_DEFAULT if minutes is None else minutes
        if not IDLE_MINUTES_RANGE[0] <= value <= IDLE_MINUTES_RANGE[1]:
            raise SecurityError(
                422, f"el bloqueo por inactividad va de {IDLE_MINUTES_RANGE[0]} a {IDLE_MINUTES_RANGE[1]} minutos"
            )
        return value

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        at = now or _now()
        d = self._data()
        left = self._remaining(d, at)
        return {
            "activo": bool(d.get("hash")),
            "minutos_inactividad": int(d.get("minutos", IDLE_MINUTES_DEFAULT)) if d.get("hash") else None,
            "espera_segundos": left,
            "fallos": int(d.get("fallos", 0)),
            "longitud": {"min": PIN_MIN, "max": PIN_MAX},
        }

    @staticmethod
    def _remaining(d: Mapping[str, Any], at: datetime) -> int:
        until = d.get("hasta")
        if not until:
            return 0
        try:
            left = (datetime.fromisoformat(str(until)) - at).total_seconds()
        except ValueError:
            return 0
        return max(0, int(left + 0.999))

    def _set(self, pin: str, minutes: int) -> None:
        salt = secrets.token_hex(8)
        _write_json(
            self.path, {"sal": salt, "hash": _scrypt(pin, salt), "minutos": minutes, "fallos": 0, "hasta": None}
        )

    def create(self, pin: str, minutes: int | None = None) -> None:
        pin = self._check_format(pin)
        mins = self._check_minutes(minutes)
        with self._lock:
            if self.enabled():
                raise SecurityError(409, "ya hay un PIN: usa «cambiar» o quítalo primero")
            self._set(pin, mins)

    def verify(self, pin: str, now: datetime | None = None) -> dict[str, Any]:
        """Comprueba el PIN. Lanza 401 si falla (con ``fallos`` y espera) y 429 si hay que esperar."""
        at = now or _now()
        with self._lock:
            d = self._data()
            if not d.get("hash"):
                return {"ok": True, "activo": False}
            left = self._remaining(d, at)
            if left:
                raise SecurityError(
                    429, f"demasiados fallos: espera {left} s", {"espera_segundos": left, "bloqueado": True}
                )
            if hmac.compare_digest(_scrypt(pin.strip(), str(d.get("sal", ""))), str(d["hash"])):
                if d.get("fallos") or d.get("hasta"):
                    d["fallos"], d["hasta"] = 0, None
                    _write_json(self.path, d)
                return {"ok": True, "activo": True}
            fails = int(d.get("fallos", 0)) + 1
            wait = wait_seconds(fails)
            d["fallos"] = fails
            d["hasta"] = (at + timedelta(seconds=wait)).isoformat() if wait else None
            _write_json(self.path, d)
            raise SecurityError(
                401,
                "PIN incorrecto"
                + (f": espera {wait} s" if wait else f" ({MAX_FREE_FAILS - fails} intentos antes de esperar)"),
                {"fallos": fails, "espera_segundos": wait, "bloqueado": bool(wait)},
            )

    def change(self, current: str, new: str, minutes: int | None = None, now: datetime | None = None) -> None:
        new = self._check_format(new)
        with self._lock:
            if not self.enabled():
                raise SecurityError(409, "no hay PIN: créalo primero")
            self.verify(current, now)
            old_minutes = int(self._data().get("minutos", IDLE_MINUTES_DEFAULT))
            self._set(new, self._check_minutes(minutes if minutes is not None else old_minutes))

    def set_minutes(self, current: str, minutes: int, now: datetime | None = None) -> None:
        mins = self._check_minutes(minutes)
        with self._lock:
            if not self.enabled():
                raise SecurityError(409, "no hay PIN: créalo primero")
            self.verify(current, now)
            d = self._data()
            d["minutos"] = mins
            _write_json(self.path, d)

    def remove(self, current: str, now: datetime | None = None) -> None:
        with self._lock:
            if not self.enabled():
                raise SecurityError(409, "no hay PIN que quitar")
            self.verify(current, now)
            self.path.unlink(missing_ok=True)


# --- integridad -----------------------------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def app_root() -> Path:
    """Carpeta de la app: la del paquete PyInstaller si está empaquetada; si no, el repositorio."""
    frozen = getattr(sys, "_MEIPASS", None)
    return Path(frozen) if frozen else REPO_DIR


def find_manifest(root: Path, env: Mapping[str, str] | None = None) -> Path | None:
    given = (os.environ if env is None else env).get(MANIFEST_ENV, "").strip()
    for candidate in ([Path(given)] if given else []) + [root / MANIFEST_NAME]:
        if candidate.is_file():
            return candidate
    return None


def check_integrity(root: Path, manifest: Path | None, now: datetime | None = None) -> dict[str, Any]:
    """Compara los archivos de ``root`` con el manifiesto. Nunca lanza: devuelve el estado.

    ``estado``: ``ok`` | ``modificado`` | ``sin_manifiesto`` | ``manifiesto_invalido``.
    """
    base: dict[str, Any] = {"comprobado": (now or _now()).isoformat(), "modificados": [], "faltan": [], "total": 0}
    if manifest is None:
        return {
            **base,
            "estado": "sin_manifiesto",
            "texto": "No hay manifiesto de integridad: no se pueden comprobar los archivos.",
        }
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        files = data["archivos"]
        if not isinstance(files, dict):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        return {**base, "estado": "manifiesto_invalido", "texto": "El manifiesto de integridad no se puede leer."}
    modified: list[str] = []
    missing: list[str] = []
    for rel, expected in sorted(files.items()):
        target = (root / str(rel)).resolve()
        if root.resolve() not in target.parents:  # un manifiesto nunca nos manda fuera de la carpeta
            modified.append(str(rel))
            continue
        if not target.is_file():
            missing.append(str(rel))
            continue
        try:
            if not hmac.compare_digest(sha256_file(target), str(expected)):
                modified.append(str(rel))
        except OSError:
            missing.append(str(rel))
    total = len(files)
    if modified or missing:
        n = len(modified) + len(missing)
        return {
            **base,
            "estado": "modificado",
            "modificados": modified[:50],
            "faltan": missing[:50],
            "total": total,
            "texto": f"{n} archivo(s) de la app no coinciden con el original. Reinstala si no los cambiaste tú.",
        }
    return {
        **base,
        "estado": "ok",
        "total": total,
        "texto": f"Los {total} archivos de la app coinciden con el instalador.",
    }


# --- servicio -------------------------------------------------------------------------------------------------


class SecurityService:
    """Reúne PIN, registro de eventos e integridad. ``team_log`` copia los eventos a la actividad del equipo."""

    def __init__(
        self,
        directory: Path,
        *,
        team_log: Callable[[str, str, Mapping[str, Any] | None], None] | None = None,
        root: Path | None = None,
        manifest: Path | None = None,
    ) -> None:
        self.directory = directory
        self.pin = PinStore(directory)
        self._team_log = team_log
        self._root = root if root is not None else app_root()
        self._manifest = manifest
        self._lock = threading.Lock()
        self._integrity: dict[str, Any] | None = None
        self._last_seen: dict[str, tuple[str, str]] = {}

    @property
    def events_path(self) -> Path:
        return self.directory / "seguridad_eventos.jsonl"

    def log(self, user: str, action: str, detail: Mapping[str, Any] | None = None, now: datetime | None = None) -> None:
        """Apunta un evento; nunca falla ni guarda el PIN."""
        row = {
            "id": uuid.uuid4().hex[:12],
            "at": (now or _now()).isoformat(),
            "usuario": user,
            "accion": action,
            "detalle": dict(detail or {}),
        }
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with self._lock, self.events_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass
        # «sin manifiesto» es lo normal al programar: queda en el registro de seguridad y en Salud, no en la actividad
        if self._team_log is not None and action != "integridad_sin_manifiesto":
            with contextlib.suppress(Exception):  # registrar nunca debe romper la acción original
                self._team_log(user, action, detail)

    def events(self, limit: int = 100) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        try:
            for line in self.events_path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    rows.append(item)
        except OSError:
            pass
        rows.sort(key=lambda r: str(r.get("at", "")), reverse=True)
        return {"total": len(rows), "eventos": rows[: max(1, min(limit, 500))]}

    # uso de llaves (solo en memoria: quién usó su llave por última vez y desde dónde)

    def touch(self, user: str, ip: str, now: datetime | None = None) -> None:
        self._last_seen[user] = ((now or _now()).isoformat(), ip)

    def last_seen(self, user: str) -> dict[str, str] | None:
        seen = self._last_seen.get(user)
        return {"visto": seen[0], "desde": seen[1]} if seen else None

    # integridad

    def integrity(self, recalc: bool = False) -> dict[str, Any]:
        if self._integrity is None or recalc:
            manifest = self._manifest or find_manifest(self._root)
            self._integrity = check_integrity(self._root, manifest)
            state = self._integrity["estado"]
            if state != "ok" or recalc:
                self.log(
                    "sistema",
                    {"ok": "integridad_ok", "modificado": "integridad_modificada"}.get(
                        state, "integridad_sin_manifiesto"
                    ),
                    {
                        "estado": state,
                        "modificados": self._integrity["modificados"][:10],
                        "faltan": self._integrity["faltan"][:10],
                    },
                )
        return self._integrity
