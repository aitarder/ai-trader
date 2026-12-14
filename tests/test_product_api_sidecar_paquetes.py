"""El servidor empaquetado (PyInstaller) debe llevar dentro las librerías que el código importa con ``importlib``.

PyInstaller solo ve los ``import`` normales. Lo que se carga con ``importlib.import_module("x")`` hay que pedirlo
con ``--collect-submodules x`` en ``.github/workflows/app-instaladores.yml``; si falta, el instalador sale sin esa
librería y el fallo solo aparece en el ordenador del usuario (pasó con ``ib_async`` en la 0.3.2: el motor caía al
arrancar con «falta ib_async»).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "app-instaladores.yml"
OWN_PACKAGES = {p.name for p in ROOT.iterdir() if (p / "__init__.py").exists()}
DYNAMIC = re.compile(r"""import_module\(\s*["']([A-Za-z_][\w]*)""")


def _dynamic_third_party() -> set[str]:
    found: set[str] = set()
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).parts
        if rel[0] in {"tests", ".venv", "app", "build", "dist"} or "site-packages" in rel:
            continue
        found.update(m for m in DYNAMIC.findall(path.read_text(encoding="utf-8")) if m not in OWN_PACKAGES)
    return found


def test_hay_importaciones_dinamicas_que_vigilar() -> None:
    assert "ib_async" in _dynamic_third_party()


def test_el_instalador_lleva_las_librerias_importadas_con_importlib() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    windows, _, unix = text.partition("matrix.familia != 'windows'")
    for name in sorted(_dynamic_third_party()):
        assert f'"{name}"' in windows, f"falta --collect-submodules {name} en el paso de Windows"
        assert re.search(rf"\s{name}[\s;\\]", unix), f"falta --collect-submodules {name} en el paso de Mac/Linux"


def test_el_instalador_lleva_las_dependencias_de_ib_async() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    for name in ("eventkit", "nest_asyncio"):
        assert text.count(name) >= 2, f"falta {name} (dependencia de ib_async) en los dos pasos"
