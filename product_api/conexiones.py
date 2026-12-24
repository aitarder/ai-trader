"""Conexiones y claves desde la app (S26): asistente de primer arranque.

Todo es NUEVO y aditivo: el ``.env`` y Ajustes de siempre siguen funcionando igual.

- Datos no secretos (IBKR host/puerto/cuenta paper, IA elegida, URL de Ollama, dónde corre el bot) en
  ``<AI_TRADER_HOME>/conexiones.json``. Los puertos de dinero real (``REAL_MONEY_PORTS``) se rechazan.
- Secretos (``ANTHROPIC_API_KEY``, ``FINNHUB_API_KEY``, ``ALPHAVANTAGE_API_KEY``, ``IBKR_PASSWORD``): en el llavero del
  sistema con ``keyring`` si se puede importar; si no, en ``<AI_TRADER_HOME>/.env`` con permisos 600 y avisando.
  Nunca se devuelve el valor guardado.
- Al arrancar, los secretos guardados se cargan en el entorno sin pisar variables ya definidas.
- «Probar conexión» con timeout corto; la red es inyectable para los tests.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import Any

from core.files import read_text, write_text
from execution.settings import PAPER_ACCOUNT_PREFIXES, REAL_MONEY_PORTS, dotenv_line, dotenv_text, read_dotenv

KEYRING_SERVICE = "AI Trader"
SECRET_NAMES: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "FINNHUB_API_KEY",
    "ALPHAVANTAGE_API_KEY",
    "IBKR_PASSWORD",
    # S40: lo que antes solo se podía poner en el .env, ahora también desde la app (IBKR_USUARIO también lo usa S39)
    "IBKR_USUARIO",
    "NTFY_TEMA",
    "API_TOKEN",
)
PROBES: tuple[str, ...] = ("ibkr", "claude", "ollama", "finnhub", "alphavantage")
TIMEOUT_S = 6.0
DEFAULTS: dict[str, Any] = {
    "ibkr_host": "127.0.0.1",
    "ibkr_puerto": 7497,
    "ibkr_cuenta": "",
    "ia": "claude",
    "ollama_url": "http://localhost:11434",
    "bot_donde": "",  # "" = sin elegir; "local" | "equipo"
}
# Dato guardado aquí -> variable que leen el motor y quien vigila el Gateway.
IBKR_ENV: tuple[tuple[str, str], ...] = (
    ("ibkr_host", "IBKR_HOST"),
    ("ibkr_puerto", "IBKR_PORT"),
    ("ibkr_cuenta", "IBKR_ACCOUNT"),
)

# (url, cabeceras, timeout) -> (código HTTP, texto). Lanza OSError si no hay red.
HttpGet = Callable[[str, dict[str, str], float], tuple[int, str]]
Connect = Callable[[str, int, float], None]


class ConexionError(Exception):
    """Dato no válido (la ruta lo convierte en un 422 con este mensaje en español)."""


def _clean(key: str, value: Any) -> Any:
    """El dato tal como se guarda. Lanza ``ConexionError`` si no vale (dinero real incluido)."""
    if key == "ibkr_puerto":
        try:
            port = int(value)
        except (TypeError, ValueError) as exc:
            raise ConexionError("El puerto de IBKR debe ser un número.") from exc
        if port in REAL_MONEY_PORTS:
            raise ConexionError(
                f"El puerto {port} es de dinero real y el sistema solo opera en paper. "
                "Usa 7497 (TWS paper) o 4002 (IB Gateway paper)."
            )
        if not 1 <= port <= 65535:
            raise ConexionError("El puerto de IBKR debe estar entre 1 y 65535.")
        return port
    text = str(value).strip()
    if key == "ibkr_host" and (not text or len(text) > 200 or any(c.isspace() for c in text)):
        raise ConexionError("La dirección de IBKR no es válida.")
    if key == "ibkr_cuenta":
        text = text.upper()
        if text and not text.startswith(tuple(PAPER_ACCOUNT_PREFIXES)):
            raise ConexionError("La cuenta debe ser una cuenta paper de IBKR (empieza por DU o DF).")
    if key == "ia" and text not in ("claude", "ollama"):
        raise ConexionError("La IA debe ser «claude» u «ollama».")
    if key == "ollama_url":
        if not text.startswith(("http://", "https://")) or len(text) > 300:
            raise ConexionError("La URL de Ollama debe empezar por http:// o https://.")
        text = text.rstrip("/")
    if key == "bot_donde" and text not in ("", "local", "equipo"):
        raise ConexionError("«Dónde corre el bot» debe ser «local» o «equipo».")
    return text


def _http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:  # pragma: no cover - red real
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - URLs fijas o elegidas por el usuario
            return int(resp.status), resp.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read(2000).decode("utf-8", "replace")


def _connect(host: str, port: int, timeout: float) -> None:  # pragma: no cover - red real
    with socket.create_connection((host, port), timeout=timeout):
        pass


def _import_keyring() -> Any | None:
    try:
        import keyring  # type: ignore[import-not-found,unused-ignore]
    except Exception:  # librería ausente o sin servicio de llavero utilizable
        return None
    return keyring


class ConexionesService:
    def __init__(
        self,
        home: Path,
        *,
        keyring_module: Any | None = None,
        use_keyring: bool = True,
        http_get: HttpGet | None = None,
        connect: Connect | None = None,
        env: MutableMapping[str, str] | None = None,
    ) -> None:
        self.home = home
        self.keyring = (keyring_module if keyring_module is not None else _import_keyring()) if use_keyring else None
        self._http = http_get or _http_get
        self._connect = connect or _connect
        self.env: MutableMapping[str, str] = os.environ if env is None else env

    # --- datos no secretos -------------------------------------------------------------------------------------

    @property
    def path(self) -> Path:
        return self.home / "conexiones.json"

    def get(self) -> dict[str, Any]:
        data = {**DEFAULTS, **self._ibkr_in_use()}
        if self.path.exists():
            try:
                raw = json.loads(read_text(self.path))
                if isinstance(raw, dict):
                    data.update({k: v for k, v in raw.items() if k in DEFAULTS})
            except (OSError, ValueError):
                pass
        return data

    def _ibkr_in_use(self) -> dict[str, Any]:
        """Lo que ya usa el motor aunque aquí no se haya guardado nada («Traer mi bot», «Preparar IBC», un ``.env`` a
        mano). Sin esto, guardar cualquier otro dato escribía el puerto de fábrica y el motor dejaba el suyo."""
        file_env = read_dotenv(self.env_path)
        found: dict[str, Any] = {}
        for key, var in IBKR_ENV:
            value = self.env.get(var) or file_env.get(var)
            if value:
                with contextlib.suppress(ConexionError):  # dinero real o dato roto: vale el de fábrica
                    found[key] = _clean(key, value)
        return found

    def put(self, patch: dict[str, Any]) -> dict[str, Any]:
        data = self.get()
        data.update({k: v for k, v in patch.items() if k in DEFAULTS and v is not None})
        data = {k: _clean(k, v) for k, v in data.items()}
        write_text(self.path, json.dumps(data, ensure_ascii=False, indent=2))
        self._apply_ibkr_env(data)
        if not data["ibkr_cuenta"] and patch.get("ibkr_cuenta") is not None:
            self.env.pop("IBKR_ACCOUNT", None)  # la ha borrado: que el motor no siga con la de antes
        return data

    def _apply_ibkr_env(self, data: Mapping[str, Any]) -> None:
        """Lo guardado aquí manda ya, sin reiniciar la app: el gestor del motor lee el puerto del entorno en cada
        intento y el motor lo hereda al arrancar (antes se quedaba el valor leído al abrir la app)."""
        for key, var in IBKR_ENV:
            if data.get(key) not in ("", None):
                self.env[var] = str(data[key])

    # --- secretos ----------------------------------------------------------------------------------------------

    @property
    def env_path(self) -> Path:
        return self.home / ".env"

    def _keyring_get(self, name: str) -> str | None:
        if self.keyring is None:
            return None
        try:
            value = self.keyring.get_password(KEYRING_SERVICE, name)
        except Exception:
            return None
        return str(value) if value else None

    def set_secret(self, name: str, value: str) -> dict[str, Any]:
        if name not in SECRET_NAMES:
            raise ConexionError(f"Nombre no permitido. Usa uno de: {', '.join(SECRET_NAMES)}.")
        value = value.strip()
        if not value or len(value) > 500 or any(c in value for c in "\r\n"):
            raise ConexionError("El valor no es válido.")
        if name == "NTFY_TEMA" and (len(value) < 12 or not all(c.isalnum() or c in "-_" for c in value)):
            raise ConexionError(
                "El tema de avisos necesita al menos 12 letras, números, - o _ (que no se pueda adivinar)."
            )
        if name == "API_TOKEN" and (len(value) < 16 or any(c.isspace() or c == "," for c in value)):
            raise ConexionError("El token debe tener al menos 16 caracteres, sin espacios ni comas.")
        if self.keyring is not None:
            try:
                self.keyring.set_password(KEYRING_SERVICE, name, value)
                self.env[name] = value
                return {"guardado": True, "donde": "llavero"}
            except Exception:
                pass  # llavero sin servicio (p. ej. Linux sin sesión): se usa el .env
        self._write_env(name, value)
        self.env[name] = value
        return {
            "guardado": True,
            "donde": "env",
            "aviso": "No hay llavero del sistema disponible: la clave se ha guardado en el archivo .env "
            "de tu carpeta de datos (solo lectura para tu usuario).",
        }

    def _write_env(self, name: str, value: str) -> None:
        try:
            new = dotenv_line(name, value)
        except ValueError as exc:
            raise ConexionError("El valor no es válido.") from exc
        old = dotenv_text(self.env_path).splitlines() if self.env_path.exists() else []
        own = [i for i, line in enumerate(old) if line.split("=", 1)[0].strip() == name]
        # Si está repetida vale la última: se quitan todas y queda una, en el sitio de la primera.
        lines = [line for i, line in enumerate(old) if i not in own]
        lines.insert(own[0] if own else len(lines), new)
        write_text(self.env_path, "\n".join(lines) + "\n")
        with contextlib.suppress(OSError):
            os.chmod(self.env_path, 0o600)

    def stored(self, name: str) -> str | None:
        """Valor guardado en el llavero (S40: lo usa ``ApiSettings.load`` para ``API_TOKEN`` y ``NTFY_TEMA``)."""
        return self._keyring_get(name)

    def get_secret(self, name: str) -> str | None:
        """Valor guardado (S39: solo para configurar IBC en este ordenador; las rutas nunca lo devuelven)."""
        if name not in SECRET_NAMES:
            return None
        return self.env.get(name) or self._keyring_get(name) or read_dotenv(self.env_path).get(name) or None

    def set_env_value(self, name: str, value: str) -> None:
        """Fija ``NOMBRE=valor`` en el .env de la carpeta de datos (S39: IBKR_HOST, IBKR_PORT, IBKR_ACCOUNT)."""
        if any(c in value for c in "\r\n"):
            raise ConexionError("El valor no es válido.")
        self._write_env(name, value)
        self.env[name] = value
        for key, var in IBKR_ENV:  # al abrir la app manda conexiones.json: sin esto volvía el puerto de antes
            if var == name:
                self.put({key: value})

    def has_secret(self, name: str) -> bool:
        return bool(self.env.get(name) or self._keyring_get(name) or read_dotenv(self.env_path).get(name))

    def load_into_env(self) -> list[str]:
        """Carga en el entorno los secretos guardados y los datos de IBKR, sin pisar nada ya definido."""
        loaded: list[str] = []
        file_env = read_dotenv(self.env_path)
        for name in SECRET_NAMES:
            if self.env.get(name):
                continue
            value = self._keyring_get(name) or file_env.get(name)
            if value:
                self.env[name] = value
                loaded.append(name)
        if self.path.exists():
            data = self.get()
            for key, var in IBKR_ENV:
                if data[key] not in ("", None) and not self.env.get(var):
                    self.env[var] = str(data[key])
        return loaded

    # --- estado ------------------------------------------------------------------------------------------------

    def estado(self) -> dict[str, Any]:
        data = self.get()
        faltan: list[str] = []
        if data["bot_donde"] == "":
            faltan.append("bot")
        elif data["bot_donde"] == "local":
            if not self.path.exists():
                faltan.append("ibkr")
            if data["ia"] == "claude" and not self.has_secret("ANTHROPIC_API_KEY"):
                faltan.append("ia")
        return {
            "completo": not faltan,
            "faltan": faltan,
            "secretos": {n: self.has_secret(n) for n in SECRET_NAMES},
        }

    # --- probar ------------------------------------------------------------------------------------------------

    def probar(self, que: str) -> dict[str, Any]:
        if que not in PROBES:
            raise ConexionError(f"No sé probar «{que}». Opciones: {', '.join(PROBES)}.")
        try:
            ok, msg = getattr(self, f"_probe_{que}")()
        except (OSError, ValueError, http.client.HTTPException) as exc:
            ok, msg = False, f"No se pudo conectar: {exc}"
        return {"ok": ok, "mensaje": msg}

    def _probe_ibkr(self) -> tuple[bool, str]:
        data = self.get()
        host, port = str(data["ibkr_host"]), int(data["ibkr_puerto"])
        if port in REAL_MONEY_PORTS:
            return False, f"El puerto {port} es de dinero real: no se prueba. Usa 7497 o 4002 (paper)."
        try:
            self._connect(host, port, 3.0)
        except OSError:
            return False, (
                f"Nada responde en {host}:{port}. Abre TWS o IB Gateway en modo paper y activa la API "
                "(Configuración > API > Activar clientes de socket)."
            )
        return True, f"TWS / IB Gateway responde en {host}:{port}."

    def _need_key(self, name: str, etiqueta: str) -> str | None:
        return self.env.get(name) or self._keyring_get(name) or read_dotenv(self.env_path).get(name) or None

    def _check(self, status: int, text: str, ok_msg: str) -> tuple[bool, str]:
        if 200 <= status < 300:
            return True, ok_msg
        if status in (401, 403):
            return False, "La clave no es válida o no tiene permiso."
        if status == 429:
            return True, "La clave responde, pero has llegado al límite de uso por ahora."
        return False, f"El servicio respondió con error {status}."

    def _probe_claude(self) -> tuple[bool, str]:
        key = self._need_key("ANTHROPIC_API_KEY", "Claude")
        if not key:
            return False, "Falta la clave de Anthropic: pégala y guárdala primero."
        status, text = self._http(
            "https://api.anthropic.com/v1/models", {"x-api-key": key, "anthropic-version": "2023-06-01"}, TIMEOUT_S
        )
        return self._check(status, text, "Claude responde: la clave funciona.")

    def _probe_ollama(self) -> tuple[bool, str]:
        base = str(self.get()["ollama_url"]).rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        try:
            status, text = self._http(base + "/api/tags", {}, TIMEOUT_S)
        except OSError:
            return False, f"Ollama no responde en {base}. ¿Está abierto? Descárgalo en ollama.com."
        if not 200 <= status < 300:
            return False, f"Ollama respondió con error {status}."
        try:
            n = len(json.loads(text).get("models", []))
        except (ValueError, AttributeError, TypeError):
            n = 0
        if n == 0:
            return True, "Ollama responde, pero no tiene ningún modelo descargado (ollama pull llama3.1)."
        return True, f"Ollama responde con {n} modelo(s) disponibles."

    def _probe_finnhub(self) -> tuple[bool, str]:
        key = self._need_key("FINNHUB_API_KEY", "Finnhub")
        if not key:
            return False, "Falta la clave de Finnhub (es gratis en finnhub.io)."
        url = "https://finnhub.io/api/v1/quote?" + urllib.parse.urlencode({"symbol": "AAPL", "token": key})
        status, text = self._http(url, {}, TIMEOUT_S)
        return self._check(status, text, "Finnhub responde: la clave funciona.")

    def _probe_alphavantage(self) -> tuple[bool, str]:
        key = self._need_key("ALPHAVANTAGE_API_KEY", "Alpha Vantage")
        if not key:
            return False, "Falta la clave de Alpha Vantage (es gratis en alphavantage.co)."
        url = "https://www.alphavantage.co/query?" + urllib.parse.urlencode(
            {"function": "GLOBAL_QUOTE", "symbol": "IBM", "apikey": key}
        )
        status, text = self._http(url, {}, TIMEOUT_S)
        if 200 <= status < 300 and "Error Message" in text:
            return False, "Alpha Vantage no reconoce la clave."
        if 200 <= status < 300 and "rate limit" in text.lower():
            return True, "Alpha Vantage responde, pero has llegado al límite diario del plan gratis."
        return self._check(status, text, "Alpha Vantage responde: la clave funciona.")
