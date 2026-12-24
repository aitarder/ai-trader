"""Instalar programas oficiales desde la app (bloque S42): descarga con progreso, comprobaciones y lanzamiento.

Lo usan ``gateway_local`` (IB Gateway) y ``tailscale_app`` (Tailscale). Qué hace, siempre igual:

1. Descarga el instalador OFICIAL a la carpeta de datos (``<datos>/descargas``) en un hilo, con progreso.
2. Comprueba que la dirección es ``https`` del dominio oficial (también tras cada redirección: si salta a otro
   dominio, se aborta) y que el archivo tiene un tamaño mínimo razonable (no una página de error).
3. Lanza el instalador (en Windows pide permiso de administrador: lo pide Windows, no la app).
4. Espera a que el programa aparezca (o a que el instalador se cierre) y vuelve a detectarlo.

La red, el lanzamiento y la detección son inyectables para probar sin descargar nada.
"""

from __future__ import annotations

import contextlib
import http.client
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

CHUNK = 1 << 20
MAX_BYTES = 1_500_000_000
WAIT_AFTER_EXIT = 8.0  # segundos que se sigue buscando el programa tras cerrarse el instalador


class InstallError(Exception):
    """Algo que el usuario puede entender (se enseña tal cual)."""


@dataclass(frozen=True)
class InstallSpec:
    """Qué se instala en este sistema. ``url=None`` = no se descarga (solo se enseña ``comando_manual``)."""

    nombre: str
    url: str | None
    archivo: str
    min_bytes: int
    hosts: frozenset[str]
    lanzar: Callable[[Path], list[str] | None] | None = None  # ruta -> comando; ``None`` = nada que ejecutar
    abrir_url: str | None = None  # Mac: abrir la descarga oficial en el navegador
    ventana: str = ""  # texto llano: qué ventana va a salir y qué pulsar
    comando_manual: str | None = None
    ayuda_manual: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def check_url(url: str, hosts: frozenset[str]) -> None:
    parts = urlparse(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() not in hosts:
        raise InstallError("La descarga no viene del servidor oficial: la he parado por seguridad.")


class _OfficialRedirects(urllib.request.HTTPRedirectHandler):  # pragma: no cover - red real
    def __init__(self, hosts: frozenset[str]) -> None:
        self.hosts = hosts

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        check_url(newurl, self.hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, hosts: frozenset[str]) -> Any:  # pragma: no cover - red real
    opener = urllib.request.build_opener(_OfficialRedirects(hosts))
    return opener.open(urllib.request.Request(url, headers={"User-Agent": "ai-trader"}), timeout=60)


def _launch(cmd: list[str]) -> Any:  # pragma: no cover - procesos reales
    """Lanza el instalador. Si Windows exige administrador (error 740), lo pide con «runas» (devuelve ``None``)."""
    try:
        return subprocess.Popen(cmd)  # noqa: S603 - instalador oficial ya comprobado
    except OSError as exc:
        if sys.platform.startswith("win") and getattr(exc, "winerror", 0) == 740:
            import ctypes

            args = subprocess.list2cmdline(cmd[1:])
            shell = ctypes.windll.shell32  # type: ignore[attr-defined,unused-ignore]
            if shell.ShellExecuteW(None, "runas", cmd[0], args or None, None, 1) <= 32:
                raise InstallError("Windows no ha dado permiso para instalar. Vuelve a pulsar y elige «Sí».") from exc
            return None
        raise InstallError(f"No he podido abrir el instalador: {exc}") from exc


def _open_browser(url: str) -> None:  # pragma: no cover - navegador real
    import webbrowser

    webbrowser.open(url)


class Installer:
    """Un trabajo de instalación a la vez, en un hilo, con progreso consultable."""

    def __init__(
        self,
        spec: InstallSpec,
        *,
        folder: Path,
        detect: Callable[[], bool],
        opener: Callable[[str, frozenset[str]], Any] = _open,
        launch: Callable[[list[str]], Any] = _launch,
        open_url: Callable[[str], None] = _open_browser,
        poll: float = 1.0,
        timeout: float = 1800.0,
        wait_after_exit: float = WAIT_AFTER_EXIT,
    ) -> None:
        self.spec, self.folder, self._detect = spec, folder, detect
        self._opener, self._launch, self._open_url = opener, launch, open_url
        self.poll, self.timeout, self.wait_after_exit = poll, timeout, wait_after_exit
        self._lock = threading.Lock()
        self._starting = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = self._blank()

    def _blank(self) -> dict[str, Any]:
        return {
            "fase": "inactivo",  # inactivo | descargando | instalando | listo | manual | error
            "progreso": 0,
            "bytes": 0,
            "total": 0,
            "mensaje": "",
            "ventana": self.spec.ventana,
            "error": None,
            "comando_manual": self.spec.comando_manual,
            "instalado": False,
        }

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._state.update(kw)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def estado(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def wait(self, timeout: float = 30.0) -> None:
        """Para los tests: espera a que acabe el hilo."""
        if self._thread is not None:
            self._thread.join(timeout)

    # --- arrancar -------------------------------------------------------------------------------------------------

    def start(self) -> dict[str, Any]:
        with self._starting:  # dos pulsaciones seguidas: una sola descarga
            if not self.running:
                self._begin()
        return self.estado()

    def _begin(self) -> None:
        self._set(**self._blank())
        spec = self.spec
        if self._detect():
            self._set(fase="listo", progreso=100, instalado=True, mensaje=f"{spec.nombre} ya está instalado.")
        elif spec.url is None:  # Linux (Tailscale): solo se enseña el comando
            self._set(
                fase="manual",
                mensaje=spec.ayuda_manual or f"Instala {spec.nombre} con el comando oficial de abajo.",
            )
        elif spec.lanzar is None:  # Mac: se abre la descarga oficial en el navegador
            try:
                check_url(spec.abrir_url or spec.url, spec.hosts | {"tailscale.com"})
                self._open_url(spec.abrir_url or spec.url)
            except InstallError as exc:
                self._set(fase="error", error=str(exc), mensaje=str(exc))
            else:
                self._set(
                    fase="manual",
                    mensaje=spec.ayuda_manual or f"He abierto la descarga oficial de {spec.nombre} en tu navegador.",
                )
        else:
            self._set(fase="descargando", mensaje=f"Descargando {spec.nombre}…")
            self._thread = threading.Thread(target=self._run, name=f"instalar-{spec.nombre}", daemon=True)
            self._thread.start()

    # --- el hilo --------------------------------------------------------------------------------------------------

    def _run(self) -> None:
        spec = self.spec
        try:
            path = self._download()
            assert spec.lanzar is not None  # noqa: S101 - start() ya lo comprobó
            cmd = spec.lanzar(path)
            self._set(fase="instalando", progreso=100, mensaje=spec.ventana or f"Instalando {spec.nombre}…")
            proc = self._launch(cmd) if cmd else None
            self._wait_installed(proc)
        except InstallError as exc:
            self._set(fase="error", error=str(exc), mensaje=str(exc))
        except (OSError, http.client.HTTPException) as exc:
            msg = f"No he podido descargar o abrir el instalador: {exc}"
            self._set(fase="error", error=msg, mensaje=msg)

    def _download(self) -> Path:
        spec = self.spec
        assert spec.url is not None  # noqa: S101
        check_url(spec.url, spec.hosts)
        self.folder.mkdir(parents=True, exist_ok=True)
        final, part = self.folder / spec.archivo, self.folder / (spec.archivo + ".part")
        res = self._opener(spec.url, spec.hosts)
        try:
            with contextlib.suppress(AttributeError):
                check_url(str(res.geturl()), spec.hosts)  # tras redirecciones, sigue siendo el dominio oficial
            total = 0
            with contextlib.suppress(AttributeError, TypeError, ValueError):
                total = int(res.headers.get("Content-Length") or 0)
            self._set(total=total)
            done = 0
            with part.open("wb") as out:
                while True:
                    chunk = res.read(CHUNK)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > MAX_BYTES:
                        raise InstallError("La descarga es mucho más grande de lo esperado: la he parado.")
                    out.write(chunk)
                    pct = min(99, int(done * 100 / total)) if total else 0
                    self._set(bytes=done, progreso=pct)
            if done < total:  # el servidor cierra sin dar error: el instalador a medias se abría igual
                raise InstallError("La descarga se ha cortado a mitad. Comprueba tu conexión y vuelve a probar.")
        except (InstallError, OSError, http.client.HTTPException):
            part.unlink(missing_ok=True)
            raise
        finally:
            with contextlib.suppress(AttributeError, OSError):
                res.close()
        if done < spec.min_bytes:
            part.unlink(missing_ok=True)
            raise InstallError(
                f"Lo descargado pesa solo {done // 1000} KB y debería pesar más de {spec.min_bytes // 1_000_000} MB: "
                "no es el instalador. Comprueba tu conexión y vuelve a probar."
            )
        part.replace(final)
        if not sys.platform.startswith("win"):
            with contextlib.suppress(OSError):
                final.chmod(final.stat().st_mode | 0o100)
        self._set(bytes=done, progreso=100)
        return final

    def _wait_installed(self, proc: Any) -> None:
        spec = self.spec
        start = time.monotonic()
        exited_at: float | None = None
        while time.monotonic() - start < self.timeout:
            if self._detect():
                self._set(fase="listo", instalado=True, mensaje=f"{spec.nombre} instalado.")
                return
            if proc is not None and proc.poll() is not None:
                exited_at = exited_at or time.monotonic()
                if time.monotonic() - exited_at >= self.wait_after_exit:
                    break
            time.sleep(self.poll)
        self._set(
            fase="error",
            error="No encuentro el programa instalado.",
            mensaje=(
                f"El instalador de {spec.nombre} se ha cerrado y no encuentro el programa. Si lo cancelaste o "
                "Windows no dio permiso, vuelve a pulsar el botón."
            ),
        )
