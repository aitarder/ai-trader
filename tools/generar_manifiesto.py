"""Genera ``manifiesto_integridad.json`` (S27): el sha256 de los archivos de la app, para que al arrancar la API
compruebe que nadie los ha cambiado (``product_api/seguridad.py``). Se ejecuta en el build, después de reunir los
archivos y antes de empaquetar::

    python -m tools.generar_manifiesto [--raiz .] [--salida manifiesto_integridad.json] [--incluir PATRON ...]

Por defecto incluye todos los ``*.py`` de la raíz (menos tests, entornos virtuales y ``node_modules``) y los
``config/*.example.yaml``. No escribe nada fuera de ``--salida``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from product_api.seguridad import MANIFEST_NAME, sha256_file

DEFAULT_PATTERNS = ("**/*.py", "config/*.example.yaml")
EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "tests",
    "dist",
    "build",
    "target",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
}


def collect(root: Path, patterns: Sequence[str] = DEFAULT_PATTERNS) -> dict[str, str]:
    root = root.resolve()
    found: dict[str, str] = {}
    for pattern in patterns:
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root)
            if not path.is_file() or path.name == MANIFEST_NAME or EXCLUDED_DIRS & set(rel.parts[:-1]):
                continue
            found[rel.as_posix()] = sha256_file(path)
    return dict(sorted(found.items()))


def build(root: Path, patterns: Sequence[str] = DEFAULT_PATTERNS) -> dict[str, object]:
    files = collect(root, patterns)
    return {"version": 1, "generado": datetime.now(UTC).isoformat(), "algoritmo": "sha256", "archivos": files}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Genera el manifiesto de integridad de la app.")
    ap.add_argument("--raiz", type=Path, default=Path("."))
    ap.add_argument("--salida", type=Path, default=None, help=f"por defecto <raiz>/{MANIFEST_NAME}")
    ap.add_argument("--incluir", nargs="+", default=list(DEFAULT_PATTERNS), help="patrones glob relativos a la raíz")
    args = ap.parse_args(argv)
    root: Path = args.raiz.resolve()
    if not root.is_dir():
        print(f"No existe la carpeta {root}", file=sys.stderr)
        return 2
    manifest = build(root, args.incluir)
    out: Path = args.salida or root / MANIFEST_NAME
    out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Manifiesto con {len(manifest['archivos'])} archivos en {out}")  # type: ignore[arg-type]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
