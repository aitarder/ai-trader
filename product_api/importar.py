"""Traer mi bot (bloque S39): copia estado, diario, configs locales y ``.env`` de una instalación antigua.

Caso típico: la Surface con ``C:\\AITrader\\ai-trader`` montado a mano. El botón de la app copia lo que importa a la
carpeta de datos de la app (``AI_TRADER_HOME``). **No borra ni modifica nada del origen.** En el destino, lo que ya
existe no se pisa (sale en «omitidos») salvo que se pida ``sobrescribir``; antes de cambiar un ``.env`` existente se
guarda ``.env.antes-de-importar``.

Se copia: ``engine_state/`` (diario, estado, avisos, registros; sin candados), ``config/*.yaml`` que NO sean
``*.example.yaml`` (los ajustes propios), ``.env`` y, si se pide, ``data_store/`` (velas descargadas).
"""

from __future__ import annotations

import fnmatch
import json
import shutil
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.files import write_text

SKIP_PATTERNS = ("*.lock", "*.pid", "*.tmp", "__pycache__")
MARKERS = ("engine_state", ".env", "engine", "config")


MARK = ".importado.json"  # en el destino: de dónde y cuándo se trajo el bot (la guía lo da por hecho al reabrir)


def imported(dest: Path) -> dict[str, Any] | None:
    """Origen y fecha del último «Traer mi bot» a ``dest``, o ``None`` si nunca se trajo."""
    try:
        data = json.loads((dest / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def candidates(platform: str | None = None, env: Mapping[str, str] | None = None) -> list[Path]:
    """Carpetas donde suele estar el bot montado a mano."""
    platform = sys.platform if platform is None else platform
    env = {} if env is None else env
    home = Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())
    if platform.startswith("win"):
        raw = [Path(r"C:\AITrader\ai-trader"), Path(r"C:\AITrader"), home / "AITrader" / "ai-trader"]
    else:
        raw = [home / "AITrader" / "ai-trader", home / "ai-trader", home / "AITrader"]
    return raw


def looks_like_bot(folder: Path) -> bool:
    return folder.is_dir() and ((folder / "engine_state").is_dir() or (folder / ".env").is_file())


def detect(
    extra: list[Path] | None = None, platform: str | None = None, env: Mapping[str, str] | None = None
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for folder in [*(extra or []), *candidates(platform, env)]:
        try:
            if looks_like_bot(folder):
                found.append({"ruta": str(folder), **summary(folder)})
        except OSError:
            continue
    return found


def summary(folder: Path) -> dict[str, Any]:
    state = folder / "engine_state"
    return {
        "tiene_diario": (state / "journal.jsonl").exists(),
        "tiene_env": (folder / ".env").is_file(),
        "configs": sorted(p.name for p in _local_configs(folder)),
        "tiene_datos": (folder / "data_store").is_dir(),
    }


def _local_configs(folder: Path) -> list[Path]:
    config = folder / "config"
    if not config.is_dir():
        return []
    return [p for p in config.glob("*.yaml") if not p.name.endswith(".example.yaml")]


def _skip(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in SKIP_PATTERNS)


def _copy_file(src: Path, dst: Path, overwrite: bool, report: dict[str, list[str]], label: str) -> None:
    if dst.exists() and not overwrite:
        report["omitidos"].append(label)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    report["copiados"].append(label)


def _copy_tree(src: Path, dst: Path, root: Path, overwrite: bool, report: dict[str, list[str]]) -> None:
    for path in sorted(src.rglob("*")):
        if not path.is_file() or any(_skip(part) for part in path.relative_to(src).parts):
            continue
        _copy_file(path, dst / path.relative_to(src), overwrite, report, str(path.relative_to(root)).replace("\\", "/"))


def _ignored_symbols(text: str) -> list[str]:
    """Símbolos de ``IBKR_IGNORAR`` de un ``.env`` (sin comentarios, en mayúsculas, sin repetir)."""
    out: list[str] = []
    for line in text.splitlines():
        key, _, val = line.partition("=")
        if key.strip() == "IBKR_IGNORAR" and not line.lstrip().startswith("#"):
            for symbol in val.split("#")[0].split(","):
                symbol = symbol.strip().strip("\"'").upper()
                if symbol and symbol not in out:
                    out.append(symbol)
    return out


def _merge_ignored(env_src: Path, env_dst: Path) -> bool:
    """Lleva ``IBKR_IGNORAR`` del bot antiguo al ``.env`` que ya existe sin pisar nada más.

    Sin esto, el motor de la app se para al arrancar (código 4) por las posiciones ajenas que el bot antiguo ignoraba
    (p. ej. las 1000 NVDA previas de la cuenta paper). ``True`` si ha cambiado algo.
    """
    old = _ignored_symbols(env_src.read_text(encoding="utf-8", errors="replace"))
    text = env_dst.read_text(encoding="utf-8", errors="replace")
    current = _ignored_symbols(text)
    missing = [s for s in old if s not in current]
    if not missing:
        return False
    lines = [
        line
        for line in text.splitlines()
        if not (line.partition("=")[0].strip() == "IBKR_IGNORAR" and not line.lstrip().startswith("#"))
    ]
    lines.append(f"IBKR_IGNORAR={','.join(current + missing)}")
    write_text(env_dst, "\n".join(lines) + "\n")
    return True


def import_bot(
    source: Path,
    dest: Path,
    *,
    overwrite: bool = False,
    with_data: bool = False,
    notify: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Copia de ``source`` a ``dest``. Lanza ``ValueError`` (en castellano) si las carpetas no sirven."""
    source, dest = source.expanduser().resolve(), dest.expanduser().resolve()
    if not source.is_dir():
        raise ValueError(f"No existe la carpeta {source}.")
    if source == dest or source in dest.parents or dest in source.parents:
        raise ValueError("El origen y el destino no pueden ser la misma carpeta ni estar uno dentro del otro.")
    if not looks_like_bot(source):
        raise ValueError("Esa carpeta no parece un AI Trader (no tiene engine_state ni .env).")
    report: dict[str, list[str]] = {"copiados": [], "omitidos": []}
    dest.mkdir(parents=True, exist_ok=True)

    env_src = source / ".env"
    if env_src.is_file():
        env_dst = dest / ".env"
        if env_dst.exists() and overwrite and env_dst.read_bytes() != env_src.read_bytes():
            shutil.copy2(env_dst, dest / ".env.antes-de-importar")
        _copy_file(env_src, env_dst, overwrite, report, ".env")
        if ".env" in report["omitidos"] and _merge_ignored(env_src, env_dst):
            report["copiados"].append(".env: IBKR_IGNORAR")
    for cfg in _local_configs(source):
        _copy_file(cfg, dest / "config" / cfg.name, overwrite, report, f"config/{cfg.name}")
    if (source / "engine_state").is_dir():
        _copy_tree(source / "engine_state", dest / "engine_state", source, overwrite, report)
    if with_data and (source / "data_store").is_dir():
        _copy_tree(source / "data_store", dest / "data_store", source, overwrite, report)
    warnings: list[str] = []
    env_text = (dest / ".env").read_text(encoding="utf-8", errors="replace") if (dest / ".env").exists() else ""
    for line in env_text.splitlines():
        key, _, val = line.partition("=")
        if key.strip() == "IBKR_PORT" and val.split("#")[0].strip() in ("7496", "4001"):
            warnings.append(
                "Tu .env apunta a un puerto de dinero real (7496/4001): el motor de la app no arrancará así."
            )
    (dest / MARK).write_text(
        json.dumps({"origen": str(source), "fecha": datetime.now(UTC).isoformat(timespec="seconds")}),
        encoding="utf-8",
    )
    if notify:
        notify(f"Importado desde {source}: {len(report['copiados'])} archivos")
    return {
        "origen": str(source),
        "destino": str(dest),
        "copiados": report["copiados"],
        "omitidos": report["omitidos"],
        "avisos": warnings,
        "origen_intacto": True,
    }
