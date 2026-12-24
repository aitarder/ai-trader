"""IB Gateway desde la app (bloque S39): detectar, descargar IBC, configurarlo y arrancar/vigilar Gateway en paper.

Es lo que ``servidor/windows/preparar_windows.ps1`` hace a mano, pero desde la app y sin borrar nada:

1. Detecta si IB Gateway está instalado (``C:\\Jts\\ibgateway\\<versión>`` en Windows, ``~/Jts/ibgateway/<versión>``
   en Linux, ``~/Applications/IB Gateway <versión>`` en Mac). Si no, la app da el enlace oficial de IBKR y los pasos.
2. Descarga IBC (release oficial de GitHub ``IbcAlpha/IBC``) la primera vez y lo descomprime con comprobaciones.
   Si ya existe el IBC del preparador de la Surface (``%LOCALAPPDATA%\\IBC``), se reutiliza.
3. Escribe ``config-aitrader.ini`` con el usuario y la contraseña PAPER del llavero (S26), ``TradingMode=paper`` y el
   puerto 4002, y ajusta el script de arranque de IBC. El archivo queda solo para tu usuario del sistema.
4. Arranca/para/vigila Gateway con el :class:`~product_api.bot_local.Supervisor` (si se cae, lo relanza).

Nunca puertos reales: ``REAL_MONEY_PORTS`` se rechaza al configurar y al arrancar. Con 2FA (IBKR Mobile) hay que
aprobar el inicio de sesión en el móvil; IBC reintenta solo si caduca. La red y los procesos son inyectables.
"""

from __future__ import annotations

import io
import json
import re
import stat
import sys
import time
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import Any

from execution.settings import PAPER_ACCOUNT_PREFIXES, REAL_MONEY_PORTS
from product_api.bot_local import (
    Popen,
    Supervisor,
    SupervisorSpec,
    default_popen,
    tail_file,
    terminate_tree,
    utf8_env,
)
from product_api.instalar_app import Installer, InstallSpec

GATEWAY_PORT_PAPER = 4002
GATEWAY_DOWNLOAD_URL = "https://www.interactivebrokers.com/en/trading/ibgateway-stable.php"
IBC_RELEASE_API = "https://api.github.com/repos/IbcAlpha/IBC/releases/latest"
IBC_ASSET_PREFIX = "https://github.com/IbcAlpha/IBC/releases/download/"
MAX_ZIP_BYTES = 50_000_000
INI_NAME = "config-aitrader.ini"

STEPS = [
    "Pulsa «Abrir la descarga de IBKR» y baja «IB Gateway Stable» para tu sistema.",
    "Instálalo con las opciones por defecto (no hace falta abrirlo ni iniciar sesión).",
    "Vuelve aquí y pulsa «Comprobar otra vez».",
    "Guarda el usuario y la contraseña de tu cuenta PAPER de IBKR (se quedan en el llavero de este ordenador).",
    "Pulsa «Preparar IB Gateway»: la app descarga IBC y lo configura. Luego «Arrancar IB Gateway».",
]
TWO_FA_NOTICE = (
    "Si tu cuenta usa verificación en dos pasos (IBKR Mobile), mira el móvil la primera vez y aprueba el inicio "
    "de sesión. Si caduca, IBC lo reintenta solo; IBKR pide aprobarlo de nuevo cada semana."
)

GATEWAY_INSTALL_BASE = "https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/"
GATEWAY_INSTALL_FILES = {
    "win": "ibgateway-stable-standalone-windows-x64.exe",
    "mac": "ibgateway-stable-standalone-macos-x64.dmg",
    "linux": "ibgateway-stable-standalone-linux-x64.sh",
}
GATEWAY_INSTALL_HOSTS = frozenset({"download2.interactivebrokers.com"})
GATEWAY_MIN_BYTES = 50_000_000


def gateway_install_spec(platform: str) -> InstallSpec:
    """Instalador OFICIAL de IB Gateway (estable) para este sistema y cómo se lanza."""
    family = "win" if platform.startswith("win") else "mac" if platform == "darwin" else "linux"
    name = GATEWAY_INSTALL_FILES[family]
    if family == "win":
        window = (
            "Va a salir una ventana de Windows que pregunta «¿Quieres permitir que esta aplicación haga cambios?»: "
            "pulsa «Sí». La instalación es silenciosa y tarda 1-2 minutos; no tienes que pulsar nada más."
        )

        def launch(path: Path) -> list[str] | None:
            return [str(path), "-q"]  # install4j: modo silencioso

    elif family == "mac":
        window = (
            "Se abrirá el instalador de IB Gateway (un disco .dmg): arrastra o pulsa «Siguiente» con las opciones "
            "por defecto y, si te pide la contraseña del Mac, escríbela."
        )

        def launch(path: Path) -> list[str] | None:
            return ["open", str(path)]

    else:
        window = "Se abrirá el instalador de IB Gateway en modo silencioso; tarda 1-2 minutos."

        def launch(path: Path) -> list[str] | None:
            return ["sh", str(path), "-q"]

    return InstallSpec(
        nombre="IB Gateway",
        url=GATEWAY_INSTALL_BASE + name,
        archivo=name,
        min_bytes=GATEWAY_MIN_BYTES,
        hosts=GATEWAY_INSTALL_HOSTS,
        lanzar=launch,
        ventana=window,
    )


FetchJson = Callable[[str], Any]
Download = Callable[[str], bytes]


class GatewayError(Exception):
    """Algo que el usuario puede arreglar (la ruta lo convierte en un 422 con este mensaje)."""


# --- detectar ------------------------------------------------------------------------------------------------------


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())


def jts_dir(platform: str, env: Mapping[str, str]) -> Path:
    return Path(r"C:\Jts") if platform.startswith("win") else _home(env) / "Jts"


def detect_gateway(platform: str | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    """``{"version", "ruta", "tws_path"}`` de la versión más nueva de IB Gateway instalada, o ``None``."""
    platform = sys.platform if platform is None else platform
    env = {} if env is None else env
    jts = jts_dir(platform, env)
    best: tuple[int, str, Path] | None = None
    root = jts / "ibgateway"
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir() and child.name.isdigit() and (best is None or int(child.name) > best[0]):
                best = (int(child.name), child.name, child)
    if best is not None:
        return {"version": best[1], "ruta": str(best[2]), "tws_path": str(jts)}
    if platform == "darwin":  # el instalador de Mac deja «IB Gateway 10.37» en ~/Applications
        apps = _home(env) / "Applications"
        if apps.is_dir():
            for child in sorted(apps.glob("IB Gateway *"), reverse=True):
                match = re.fullmatch(r"IB Gateway (\d+)\.(\d+)", child.name)
                if match:
                    return {"version": match.group(1) + match.group(2), "ruta": str(child), "tws_path": str(apps)}
    return None


def ibc_dirs(platform: str, env: Mapping[str, str], home: Path) -> list[Path]:
    """Dónde buscar IBC: primero el de la app y después el del preparador de la Surface."""
    own = (Path(env["LOCALAPPDATA"]) / "AI Trader" / "ibc") if env.get("LOCALAPPDATA") else home / "ibc"
    dirs = [own]
    if platform.startswith("win") and env.get("LOCALAPPDATA"):
        dirs.append(Path(env["LOCALAPPDATA"]) / "IBC")
    return dirs


def start_script_name(platform: str) -> str:
    return "StartGateway.bat" if platform.startswith("win") else "gatewaystart.sh"


# --- configurar ----------------------------------------------------------------------------------------------------


def _set_ini(lines: list[str], values: Mapping[str, str]) -> list[str]:
    done: set[str] = set()
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in values:
            out.append(f"{key}={values[key]}")
            done.add(key)
        else:
            out.append(line)
    out.extend(f"{k}={v}" for k, v in values.items() if k not in done)
    return out


def ini_values(user: str, password: str) -> dict[str, str]:
    """Los ajustes de IBC que fija la app (los mismos que el preparador de la Surface)."""
    return {
        "IbLoginId": user,
        "IbPassword": password,
        "TradingMode": "paper",  # FIJO: nunca la cuenta real
        "OverrideTwsApiPort": str(GATEWAY_PORT_PAPER),
        "ReadOnlyApi": "no",  # el motor manda órdenes (en paper)
        "AcceptIncomingConnectionAction": "accept",
        "ExistingSessionDetectedAction": "primary",
        "ReloginAfterSecondFactorAuthenticationTimeout": "yes",
        "AutoRestartTime": "06:15 AM",
        "AcceptNonBrokerageAccountWarning": "yes",
    }


def patch_start_script(text: str, *, version: str, ibc_dir: Path, tws_path: str, ini: Path) -> str:
    """Ajusta las variables de ``StartGateway.bat`` / ``gatewaystart.sh``. Lanza ``GatewayError`` si no encaja."""
    wanted = {
        "TWS_MAJOR_VRSN": version,
        "TRADING_MODE": "paper",
        "TWOFA_TIMEOUT_ACTION": "restart",
        "IBC_PATH": str(ibc_dir),
        "TWS_PATH": tws_path,
        "IBC_INI": str(ini),
        "CONFIG": str(ini),
    }
    out: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^(\s*(?:set\s+)?)([A-Z_]+)=(.*)$", line, re.IGNORECASE)
        if match and match.group(2) in wanted:
            out.append(f"{match.group(1)}{match.group(2)}={wanted[match.group(2)]}")
        else:
            out.append(line)
    result = "\n".join(out) + "\n"
    if str(ini) not in result or f"TWS_MAJOR_VRSN={version}" not in result.replace("set ", ""):
        raise GatewayError(
            "No he podido ajustar el script de arranque de IBC (la versión de IBC es distinta de la esperada). "
            "Usa el preparador de la Surface (servidor/windows) o avisa al equipo."
        )
    return result


def verify_paper_ini(path: Path) -> None:
    """Rechaza un ``config-aitrader.ini`` que no sea paper o use un puerto de dinero real."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line and not line.lstrip().startswith(("#", ";")):
            key, _, val = line.partition("=")
            values[key.strip()] = val.strip()
    if values.get("TradingMode", "").lower() != "paper":
        raise GatewayError("El inicio de sesión de IBC no está en modo paper: no se arranca.")
    port = values.get("OverrideTwsApiPort", "")
    if port.isdigit() and int(port) in REAL_MONEY_PORTS:
        raise GatewayError(f"El puerto {port} es de dinero real: no se arranca.")


def safe_extract(data: bytes, target: Path) -> list[str]:
    """Descomprime un zip sin salirse de ``target`` (zip-slip) y con tope de tamaño."""
    if len(data) > MAX_ZIP_BYTES:
        raise GatewayError("La descarga de IBC es demasiado grande: no la abro.")
    base = target.resolve()
    names: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 4 * MAX_ZIP_BYTES:
            raise GatewayError("La descarga de IBC no es válida (tamaño sospechoso).")
        for info in archive.infolist():
            dest = (base / info.filename).resolve()
            if dest != base and base not in dest.parents:
                raise GatewayError("La descarga de IBC trae rutas no seguras: no la abro.")
        archive.extractall(base)  # noqa: S202 - rutas comprobadas arriba
        names = archive.namelist()
    return names


def pick_asset(release: Mapping[str, Any], platform: str) -> tuple[str, str]:
    """(nombre, url) del zip de IBC de este sistema dentro de una release de GitHub."""
    prefix = "IBCWin" if platform.startswith("win") else "IBCMacos" if platform == "darwin" else "IBCLinux"
    for asset in release.get("assets") or []:
        name = str(asset.get("name", ""))
        url = str(asset.get("browser_download_url", ""))
        if name.startswith(prefix) and name.endswith(".zip"):
            if not url.startswith(IBC_ASSET_PREFIX):
                raise GatewayError("La descarga de IBC no viene del repositorio oficial: no la uso.")
            return name, url
    raise GatewayError("No encuentro la descarga de IBC para este sistema en GitHub. Inténtalo más tarde.")


def _fetch_json(url: str) -> Any:  # pragma: no cover - red real
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "ai-trader"})
    with urllib.request.urlopen(req, timeout=20) as res:  # noqa: S310 - URL fija de GitHub
        return json.loads(res.read(2_000_000))


def _download(url: str) -> bytes:  # pragma: no cover - red real
    req = urllib.request.Request(url, headers={"User-Agent": "ai-trader"})
    with urllib.request.urlopen(req, timeout=120) as res:  # noqa: S310 - URL comprobada en pick_asset
        return bytes(res.read(MAX_ZIP_BYTES + 1))


# --- el gestor -----------------------------------------------------------------------------------------------------

GetSecret = Callable[[str], str | None]
SetEnv = Callable[[str, str], None]
PortOpen = Callable[[str, int], bool]


def _default_port_open(host: str, port: int) -> bool:
    from tools.arrancar import port_open

    return port_open(host, port)


STUCK_BACKOFF_SECONDS = (60.0, 300.0, 900.0, 1800.0, 3600.0)
LOGIN_REJECTED_TEXT = "Unrecognized Username or Password"
IBC_START_TEXT = "Starting IBC version"


def ibc_login_rejected(log_dirs: list[Path], max_bytes: int = 300_000) -> bool:
    """Mira el diagnóstico más reciente de IBC: ``True`` si, desde su último arranque, IBKR mostró «Unrecognized
    Username or Password». Un «Authenticating...» que no acaba (IBKR frena los inicios de sesión) da ``False``."""
    logs = [f for d in log_dirs if d.is_dir() for f in d.glob("IBC-*.txt") if f.is_file()]
    if not logs:
        return False
    newest = max(logs, key=lambda f: f.stat().st_mtime)
    try:
        with newest.open("rb") as handle:
            handle.seek(max(0, newest.stat().st_size - max_bytes))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return False
    return LOGIN_REJECTED_TEXT in text.rsplit(IBC_START_TEXT, 1)[-1]


class GatewayManager:
    def __init__(
        self,
        home: Path,
        *,
        get_secret: GetSecret,
        set_env: SetEnv,
        platform: str | None = None,
        env: MutableMapping[str, str] | None = None,
        fetch_json: FetchJson = _fetch_json,
        download: Download = _download,
        popen: Popen = default_popen,
        terminate: Callable[[Any], None] = terminate_tree,
        port_open: PortOpen = _default_port_open,
        relaunch_after: float = 60.0,
        poll: float = 0.5,
        installer: Installer | None = None,
        stuck_after: float = 600.0,
        stuck_check_every: float = 60.0,
        stuck_backoff: tuple[float, ...] = STUCK_BACKOFF_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        import os

        self.home = home
        self.platform = sys.platform if platform is None else platform
        self.env: Mapping[str, str] = os.environ if env is None else env
        self._get_secret = get_secret
        self._set_env = set_env
        self._fetch_json = fetch_json
        self._download = download
        self._port_open = port_open
        self.log = home / "engine_state" / "gateway.log"
        self.installer = installer or Installer(
            gateway_install_spec(self.platform),
            folder=home / "descargas",
            detect=lambda: detect_gateway(self.platform, self.env) is not None,
        )
        self.supervisor = Supervisor(
            SupervisorSpec(
                name="IB Gateway",
                command=self._command,
                cwd=self.ibc_dir(),
                log=self.log,
                env=utf8_env,
                wait_for=self._ready_to_start,
                no_relaunch=frozenset(),
                relaunch_after=relaunch_after,
                poll=poll,
                # Vivo sin abrir el puerto paper 10 min (atascado en el inicio de sesión): se relanza, máx. 3 al día.
                serving=lambda: self._port_open("127.0.0.1", GATEWAY_PORT_PAPER),
                stuck_after=stuck_after,
                stuck_check_every=stuck_check_every,
                # 21-12: IBKR frenaba los inicios de sesión («Authenticating...»): esperas de 1, 5, 15, 30 y 60 min, sin
                # tope. Solo una contraseña rechazada cuenta para el tope de 3 cada 24 h (puede bloquear la cuenta).
                stuck_backoff=stuck_backoff,
                stuck_counts=self.login_rejected,
                adopt_running=True,  # el Gateway sigue abierto tras actualizar la app: no se lanza otro, se vigila
            ),
            popen=popen,
            terminate=terminate,
            clock=clock,
        )

    # --- rutas ----------------------------------------------------------------------------------------------------

    def ibc_dir(self) -> Path:
        """El IBC que ya tiene su script de arranque; si no hay ninguno, el de la app."""
        dirs = ibc_dirs(self.platform, self.env, self.home)
        for d in dirs:
            if (d / start_script_name(self.platform)).exists():
                return d
        return dirs[0]

    @property
    def ini(self) -> Path:
        return self.ibc_dir() / INI_NAME

    def _command(self) -> list[str]:
        script = self.ibc_dir() / start_script_name(self.platform)
        if self.platform.startswith("win"):
            return ["cmd.exe", "/c", str(script), "/INLINE"]
        return ["bash", str(script), "-inline"]

    def _ready_to_start(self) -> str | None:
        if not self.ini.exists():
            return "Falta preparar IB Gateway (usuario y contraseña paper)."
        try:
            verify_paper_ini(self.ini)
        except GatewayError as exc:
            return str(exc)
        return None

    def ibc_log_dirs(self) -> list[Path]:
        """Carpetas donde IBC deja su diagnóstico (``Logs`` dentro de cada IBC posible)."""
        return [d / name for d in ibc_dirs(self.platform, self.env, self.home) for name in ("Logs", "logs")]

    def login_rejected(self) -> bool:
        """¿IBKR rechazó el usuario o la contraseña en el último arranque de IBC? (Solo eso cuenta para el tope.)"""
        return ibc_login_rejected(self.ibc_log_dirs())

    # --- estado ---------------------------------------------------------------------------------------------------

    def estado(self) -> dict[str, Any]:
        gateway = detect_gateway(self.platform, self.env)
        ibc_ready = (self.ibc_dir() / start_script_name(self.platform)).exists()
        configured = self.ini.exists()
        proc = self.supervisor.status()
        open_port = self._port_open("127.0.0.1", GATEWAY_PORT_PAPER)
        step = ("conectado" if open_port else "iniciando") if proc["estado"] == "en_marcha" else proc["estado"]
        if open_port and proc["estado"] != "en_marcha":
            step = "conectado"  # abierto fuera de este servidor (p. ej. sigue vivo tras actualizar la app)
        return {
            "instalado": gateway is not None,
            "version": gateway["version"] if gateway else None,
            "ibc_listo": ibc_ready,
            "configurado": configured,
            "usuario_guardado": bool(self._get_secret("IBKR_USUARIO")),
            "password_guardada": bool(self._get_secret("IBKR_PASSWORD")),
            "puerto": GATEWAY_PORT_PAPER,
            "puerto_abierto": open_port,
            "estado": step,
            "proceso": proc,
            "url_descarga": GATEWAY_DOWNLOAD_URL,
            "pasos": STEPS,
            "aviso_2fa": TWO_FA_NOTICE,
            "registro": str(self.log),
        }

    def log_lines(self, lines: int = 200) -> list[str]:
        return tail_file(self.log, max(1, min(lines, 1000)))

    # --- preparar -------------------------------------------------------------------------------------------------

    def install_ibc(self) -> dict[str, Any]:
        """Descarga IBC si no está (nunca pisa uno existente)."""
        target = self.ibc_dir()
        if (target / start_script_name(self.platform)).exists():
            return {"descargado": False, "ruta": str(target)}
        release = self._fetch_json(IBC_RELEASE_API)
        name, url = pick_asset(release if isinstance(release, dict) else {}, self.platform)
        data = self._download(url)
        target.mkdir(parents=True, exist_ok=True)
        safe_extract(data, target)
        if not self.platform.startswith("win"):
            for script in list(target.glob("*.sh")) + list((target / "scripts").glob("*.sh")):
                script.chmod(script.stat().st_mode | stat.S_IXUSR)
        if not (target / start_script_name(self.platform)).exists():
            raise GatewayError(f"He descargado {name}, pero no trae {start_script_name(self.platform)}.")
        return {"descargado": True, "ruta": str(target), "version": str(release.get("tag_name", ""))}

    def configure(
        self, user: str | None = None, password: str | None = None, account: str | None = None
    ) -> dict[str, Any]:
        """Escribe ``config-aitrader.ini`` y ajusta el script de arranque (datos dados o del llavero)."""
        gateway = detect_gateway(self.platform, self.env)
        if gateway is None:
            raise GatewayError("IB Gateway no está instalado: sigue los pasos de descarga primero.")
        user = (user or self._get_secret("IBKR_USUARIO") or "").strip()
        password = password or self._get_secret("IBKR_PASSWORD") or ""
        if not user or not password:
            raise GatewayError("Faltan el usuario y la contraseña de tu cuenta PAPER de IBKR.")
        if any(c in user + password for c in "\r\n"):
            raise GatewayError("El usuario o la contraseña no son válidos.")
        account = (account or "").strip().upper()
        if account and not account.startswith(tuple(PAPER_ACCOUNT_PREFIXES)):
            raise GatewayError("La cuenta debe ser una cuenta paper de IBKR (empieza por DU o DF).")
        self.install_ibc()
        target = self.ibc_dir()
        base = target / "config.ini"
        source = base if base.exists() else self.ini
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines() if source.exists() else []
        self.ini.write_text("\n".join(_set_ini(lines, ini_values(user, password))) + "\n", encoding="utf-8")
        _restrict(self.ini, self.platform)
        script = target / start_script_name(self.platform)
        script.write_text(
            patch_start_script(
                script.read_text(encoding="utf-8", errors="replace"),
                version=gateway["version"],
                ibc_dir=target,
                tws_path=gateway["tws_path"],
                ini=self.ini,
            ),
            encoding="ascii",
            errors="replace",
        )
        self._set_env("IBKR_HOST", "127.0.0.1")
        self._set_env("IBKR_PORT", str(GATEWAY_PORT_PAPER))
        if account:
            self._set_env("IBKR_ACCOUNT", account)
        return {"configurado": True, "ruta": str(self.ini), "aviso_2fa": TWO_FA_NOTICE}

    # --- arrancar / parar -----------------------------------------------------------------------------------------

    def start(self) -> dict[str, Any]:
        """Arranca Gateway con IBC. Si el puerto paper ya responde (Gateway abierto antes, p. ej. al reiniciar la app
        tras una actualización), no lanza otro: el segundo no podría entrar y se relanzaría sin fin («relanzando»).
        Se vigila ese y, si se cierra, se lanza el nuestro (``adopt_running``)."""
        problem = self._ready_to_start()
        if problem:
            raise GatewayError(problem)
        self.supervisor.spec.cwd = self.ibc_dir()
        self.supervisor.start()
        return self.estado()

    def stop(self) -> dict[str, Any]:
        self.supervisor.stop()
        return self.estado()

    def restart(self) -> dict[str, Any]:
        self.supervisor.stop()
        return self.start()


def _restrict(path: Path, platform: str) -> None:
    """Solo tu usuario puede leer el archivo con la contraseña."""
    import contextlib
    import os
    import subprocess

    if platform.startswith("win"):  # pragma: no cover - solo Windows
        user = os.environ.get("USERNAME", "")
        if user:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(  # noqa: S603,S607 - programa del sistema
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=15,
                    check=False,
                )
        return
    with contextlib.suppress(OSError):
        path.chmod(0o600)
