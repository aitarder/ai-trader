"""Guardar archivos sin que un corte de luz ni Windows los estropeen. Lo usan todos los módulos que guardan estado.

- :func:`write_text` / :func:`write_bytes`: archivo temporal + ``fsync`` + reemplazo. Si se corta la luz a mitad, queda
  entero el archivo anterior, nunca uno vacío o a medias (la Surface se ha quedado sin batería con el motor en marcha).
- :func:`replace_file` / :func:`remove_file`: ``os.replace`` y ``unlink`` con reintentos. En Windows fallan con «Acceso
  denegado» si otro proceso (la API leyendo, un antivirus, el indexador) tiene el archivo abierto en ese instante: el
  22-12 pasó de 17:35 a 17:50 y la app se quedó ~9 min sin foto nueva.
- :func:`read_lines`: líneas de un JSON Lines cortando solo por el salto de línea. ``str.splitlines`` corta también por
  U+2028, U+2029 o U+0085, que ``json.dumps(..., ensure_ascii=False)`` deja tal cual dentro de un texto (un titular, un
  mensaje de error): partía la línea en dos y dejaba el archivo ilegible.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

REPLACE_RETRIES = 5
REPLACE_WAIT_S = 0.2  # espera antes del reintento n: n veces esto (2 s en total, como mucho)


def _retrying(action: Callable[[], None], sleep: Callable[[float], None]) -> None:
    for attempt in range(1, REPLACE_RETRIES + 1):
        try:
            action()
            return
        except PermissionError:
            if attempt == REPLACE_RETRIES:
                raise
            sleep(REPLACE_WAIT_S * attempt)


def replace_file(src: Path, dst: Path, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """``os.replace(src, dst)`` con reintentos si otro programa tiene ``dst`` abierto. Si no hay manera, relanza."""
    _retrying(lambda: os.replace(src, dst), sleep)


def remove_file(path: Path, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Borra ``path`` si existe, con los mismos reintentos."""
    _retrying(lambda: path.unlink(missing_ok=True), sleep)


def temporary_for(path: Path) -> Path:
    """Nombre del archivo temporal de ``path``: en su carpeta y distinto por proceso e hilo (dos no se pisan)."""
    return path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")


def publish(tmp: Path, path: Path, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Pone ``tmp`` (ya escrito y cerrado) en el sitio de ``path``: lo lleva al disco y lo reemplaza."""
    try:
        with tmp.open("rb+") as fh:
            os.fsync(fh.fileno())
        if path.exists():
            with contextlib.suppress(OSError):  # p. ej. un .env que solo puede leer su dueño
                shutil.copymode(path, tmp)
        replace_file(tmp, path, sleep=sleep)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def write_bytes(path: Path, data: bytes, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Guarda ``data`` en ``path`` (crea la carpeta si falta) sin dejar nunca un archivo a medias."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = temporary_for(path)
    try:
        tmp.write_bytes(data)
    except BaseException:  # disco lleno: lo que se llegó a escribir no se queda ocupando sitio
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise
    publish(tmp, path, sleep=sleep)


def write_text(path: Path, text: str, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Como :func:`write_bytes`, con texto en UTF-8 y saltos de línea ``\\n``."""
    write_bytes(path, text.encode("utf-8"), sleep=sleep)


def read_lines(path: Path) -> list[str]:
    """Líneas de un archivo de texto UTF-8, sin el salto final. Los bytes que no son UTF-8 salen como «�»: una línea
    dañada no impide leer las demás."""
    text = path.read_bytes().decode("utf-8", errors="replace")
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    if lines and not lines[-1]:
        lines.pop()
    return lines
