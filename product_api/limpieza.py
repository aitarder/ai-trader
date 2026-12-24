"""Limpieza de lo que la propia app deja en la carpeta temporal de Windows.

``servidor-app.exe`` es un ejecutable de PyInstaller de un solo archivo: cada vez que arranca (la API, el motor, una
validación) se descomprime en ``%TEMP%\\_MEI<número>``, cientos de MB, y borra esa carpeta al terminar. Pero si lo matan
(al cerrar la app, al actualizarla, al relanzar un motor colgado) no llega a borrarla y ahí se queda. Con varias
versiones por semana, en la Surface eso son gigas.

Solo se borran carpetas que cumplen TODO esto: se llaman ``_MEI*``, llevan dentro los archivos de AI Trader
(:data:`MARKERS`; otros programas también usan PyInstaller), no son la del proceso actual, tienen más de una hora y
ningún proceso las usa. Para lo último: Windows no deja escribir ni borrar una DLL cargada, y todo ``servidor-app`` vivo
tiene cargada la de Python de su carpeta (:func:`in_use`). Se empieza por ella y, si no se puede, no se toca nada más.
"""

from __future__ import annotations

import shutil
import sys
import threading
import time
from pathlib import Path

MARKERS = ("manifiesto_integridad.json", "config/live.example.yaml")
MIN_AGE_S = 3_600.0  # una más nueva puede estar descomprimiéndose ahora mismo
FIRST_PASS_S = 180.0  # al abrir la app hay cosas más urgentes (IB Gateway, el motor)
EVERY_S = 86_400.0


def stale_folders(own: Path, now: float) -> list[Path]:
    """Carpetas de otros ``servidor-app`` junto a ``own`` (la de este proceso) con más de :data:`MIN_AGE_S`."""
    out = []
    for folder in sorted(own.parent.glob("_MEI*")):
        try:
            if (
                folder != own
                and folder.is_dir()
                and not folder.is_symlink()
                and now - folder.stat().st_mtime >= MIN_AGE_S
                and all((folder / name).is_file() for name in MARKERS)
            ):
                out.append(folder)
        except OSError:  # la está borrando su dueño
            continue
    return out


def _size(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def _python_dlls(folder: Path) -> list[Path]:
    """``python312.dll`` y similares: la que carga siempre el programa (``python3.dll``, solo algunas veces)."""
    return sorted(folder.glob("python3[0-9]*.dll"))


def in_use(folder: Path) -> bool:
    """¿Tiene algún proceso cargada la DLL de Python de ``folder``? (Se intenta abrir para escribir, sin cambiarla.)"""
    for dll in _python_dlls(folder):
        try:
            with dll.open("r+b"):
                pass
        except OSError:
            return True
    return False


def remove_if_unused(folder: Path) -> int:
    """Borra ``folder`` si ningún proceso la usa. Devuelve los bytes liberados (0 = en uso o no se pudo)."""
    if in_use(folder):
        return 0
    try:
        size = _size(folder)
        for dll in _python_dlls(folder):
            dll.unlink()
        # Las marcas, al final: si algo falla a medias, la próxima vuelta la reconoce y termina.
        last = {name.split("/")[0] for name in MARKERS}
        for child in folder.iterdir():
            if child.name in last:
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.rmtree(folder)
        return size
    except OSError:
        return 0


def clean(own: Path, now: float | None = None) -> tuple[int, int]:
    """Una pasada: ``(carpetas borradas, bytes liberados)``."""
    freed = [remove_if_unused(folder) for folder in stale_folders(own, time.time() if now is None else now)]
    return sum(1 for size in freed if size), sum(freed)


def start(
    own: str | None = None, platform: str | None = None, *, stop: threading.Event | None = None
) -> threading.Thread | None:
    """Limpia a los :data:`FIRST_PASS_S` segundos y luego una vez al día, en un hilo aparte. Solo en la app de Windows
    (en Mac y Linux no hay forma segura de saber si una carpeta está en uso, y el sistema vacía la temporal solo)."""
    own = getattr(sys, "_MEIPASS", None) if own is None else own
    if not own or (platform or sys.platform) != "win32":
        return None
    folder, halt = Path(own), stop or threading.Event()

    def loop() -> None:
        wait = FIRST_PASS_S
        while not halt.wait(wait):
            wait = EVERY_S
            try:
                count, freed = clean(folder)
            except Exception as exc:  # limpiar nunca debe estorbar a la app
                print(f"Limpieza: {type(exc).__name__}: {exc}", flush=True)
                continue
            if count:
                print(f"Limpieza: {count} carpetas temporales viejas de la app ({freed / 1e9:.1f} GB)", flush=True)

    thread = threading.Thread(target=loop, name="limpieza", daemon=True)
    thread.start()
    return thread
