"""El instalador de Windows (``app/src-tauri/windows/hooks.nsh``) cierra lo que está abierto antes de sustituirlo.

La app relanza su servidor si se cae: si el instalador cerrase solo el servidor, la app lo volvería a abrir a mitad de
la instalación y Windows no dejaría sustituir ``servidor-app.exe`` («Error opening file for writing»).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "app" / "src-tauri" / "windows" / "hooks.nsh"


@pytest.mark.parametrize("hook", ["NSIS_HOOK_PREINSTALL", "NSIS_HOOK_PREUNINSTALL"])
def test_cierra_primero_la_app_y_despues_su_servidor(hook: str) -> None:
    macros = dict(re.findall(r"!macro (\w+)\n(.*?)!macroend", HOOKS.read_text(encoding="utf-8"), re.DOTALL))
    body = re.sub(r"!insertmacro (\w+)", lambda call: macros[call[1]], macros[hook])
    # La app, sin /T: al actualizarse sola, el instalador es hijo suyo y se cerraría con ella.
    assert re.findall(r"'taskkill (.+)'", body) == ['/F /IM "${MAINBINARYNAME}.exe"', "/F /T /IM servidor-app.exe"]
