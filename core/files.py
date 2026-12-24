"""Guardar archivos sin que un corte de luz ni Windows los estropeen. Lo usan todos los módulos que guardan estado.

- :func:`write_text` / :func:`write_bytes`: archivo temporal + ``fsync`` + reemplazo. Si se corta la luz a mitad, queda
  entero el archivo anterior, nunca uno vacío o a medias (la Surface se ha quedado sin batería con el motor en marcha).
- :func:`replace_file` / :func:`remove_file`: ``os.replace`` y ``unlink`` con reintentos. En Windows fallan con «Acceso
  denegado» si otro proceso (la API leyendo, un antivirus, el indexador) tiene el archivo abierto en ese instante: el
  22-12 pasó de 17:35 a 17:50 y la app se quedó ~9 min sin foto nueva.
- :func:`read_text`: leer con esos mismos reintentos (quien lee suele tomar «no se puede» por «no hay nada guardado»).
- :func:`append_lines`: añadir a un JSON Lines y llevarlo al disco, sin pegarse a una última línea que un corte dejó a
  medias (pegada a ella, la nueva tampoco se podría leer: podía ser una orden de la app).
- :func:`read_lines`: líneas de un JSON Lines cortando solo por el salto de línea. ``str.splitlines`` corta también por
  U+2028, U+2029 o U+0085, que ``json.dumps(..., ensure_ascii=False)`` deja tal cual dentro de un texto (un titular, un
  mensaje de error): partía la línea en dos y dejaba el archivo ilegible.
- :func:`utf8_output`: que lo que imprime un programa salga en UTF-8 aunque Windows proponga otra codificación.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

REPLACE_RETRIES = 5
REPLACE_WAIT_S = 0.2  # espera antes del reintento n: n veces esto (2 s en total, como mucho)


def _retrying[T](action: Callable[[], T], sleep: Callable[[float], None]) -> T:
    for attempt in range(1, REPLACE_RETRIES):
        try:
            return action()
        except PermissionError:
            sleep(REPLACE_WAIT_S * attempt)
    return action()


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


def read_text(path: Path, *, sleep: Callable[[float], None] = time.sleep) -> str:
    """Texto UTF-8 de ``path``, con reintentos si Windows no deja abrirlo mientras otro programa lo reemplaza."""
    return _retrying(lambda: path.read_text(encoding="utf-8"), sleep)


def append_lines(path: Path, lines: Iterable[str], *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Añade ``lines`` (sin su salto) al final de ``path`` y las lleva al disco. Crea el archivo y su carpeta si faltan.

    Si la última línea se quedó sin su salto (corte de luz mientras se escribía), se pone antes.
    """
    data = "".join(f"{line}\n" for line in lines).encode("utf-8")
    if not data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with _retrying(lambda: path.open("ab+"), sleep) as fh:
        if fh.seek(0, os.SEEK_END):
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                data = b"\n" + data
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def read_lines(path: Path) -> list[str]:
    """Líneas de un archivo de texto UTF-8, sin el salto final. Los bytes que no son UTF-8 salen como «�»: una línea
    dañada no impide leer las demás."""
    text = path.read_bytes().decode("utf-8", errors="replace")
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    if lines and not lines[-1]:
        lines.pop()
    return lines


def utf8_output() -> None:
    """La salida del programa, en UTF-8 y línea a línea.

    Hacia un archivo o hacia la app, Windows escribe en cp1252: un «→» o un «≥» tumba el programa al imprimir el
    resultado, y las tildes llegan rotas a quien lo lee como UTF-8. Además se retiene lo escrito hasta juntar 8 KB: una
    validación de horas no enseñaba ningún progreso. Empaquetado, PyInstaller no atiende a ``PYTHONUTF8`` ni a
    ``PYTHONUNBUFFERED``, así que hay que pedirlo desde dentro.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace", line_buffering=True)
