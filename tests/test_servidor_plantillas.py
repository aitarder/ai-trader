"""Servidor en la nube (``servidor/``): las plantillas no llevan secretos y fijan el modo paper.

No arranca Docker (la CI no lo tiene): lee los archivos y comprueba las guardas que protegen la cuenta real.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from execution.settings import REAL_MONEY_PORTS, IbkrSettings, read_dotenv

ROOT = Path(__file__).resolve().parents[1]
SERVIDOR = ROOT / "servidor"
# En Windows también suele haber un «sh» (el de Git), pero no entiende el PATH de estos tests: en vez del «sleep» falso
# usaba el de verdad, con «infinity», y el test no acababa nunca.
linux_only = pytest.mark.skipif(sys.platform == "win32", reason="estos scripts corren en el servidor, que es Linux")


def _compose() -> dict[str, Any]:
    data = yaml.safe_load((SERVIDOR / "docker-compose.yml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_gateway_fijado_en_paper_y_sin_contrasena_en_variables() -> None:
    gateway = _compose()["services"]["ib-gateway"]
    env = gateway["environment"]
    assert env["TRADING_MODE"] == "paper"  # fijo, no sale de servidor/.env
    assert "TWS_PASSWORD" not in env  # la contraseña va en un archivo secreto, nunca en variables
    assert env["TWS_PASSWORD_FILE"] == "/run/secrets/ib_password"
    assert gateway["secrets"] == ["ib_password"]


def test_nada_abierto_a_internet() -> None:
    for name, service in _compose()["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publica {port} fuera del propio servidor"


def test_motor_usa_puerto_paper_valido() -> None:
    env = _compose()["services"]["motor"]["environment"]
    port = int(env["IBKR_PORT"])
    assert port not in REAL_MONEY_PORTS
    IbkrSettings(host=str(env["IBKR_HOST"]), port=port)  # las guardas de execution/settings.py lo aceptan


def test_plantilla_sin_secretos_y_cuenta_paper() -> None:
    values = read_dotenv(SERVIDOR / "plantilla.env")
    assert values["IB_USUARIO"] == ""
    assert "IB_PASSWORD" not in values
    assert values["IB_CUENTA"].startswith(("DU", "DF"))
    assert values["IB_IGNORAR"] == "NVDA"  # posiciones previas de la paper: no se tocan ni se cuentan
    assert values["ADOPTAR_POSICIONES"] == "no"


def test_secretos_del_servidor_fuera_de_git_y_de_la_imagen() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for secret in ("servidor/.env", "servidor/ib_password.txt"):
        assert secret in gitignore
    assert "servidor/ib_password.txt" in dockerignore
    assert "**/.env" in dockerignore


@pytest.mark.parametrize("script", ["instalar.sh", "bot.sh", "arrancar_motor.sh"])
def test_scripts_sin_errores_de_sintaxis(script: str) -> None:
    shell = shutil.which("bash")
    if shell is None:
        pytest.skip("sin bash")
    subprocess.run([shell, "-n", str(SERVIDOR / script)], check=True)


def _run_entrypoint(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Ejecuta ``arrancar_motor.sh`` con un ``python`` falso que imprime sus argumentos (sin motor real)."""
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("sin sh")
    fake = tmp_path / "python"
    fake.write_text(
        '#!/bin/sh\nif [ "$3" = "--help" ]; then echo "--bucle --ignorar --adoptar-posiciones"; exit 0; fi\n'
        'echo "ARGS: $*"\nexit 0\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    full_env = {"PATH": f"{tmp_path}:/usr/bin:/bin", **env}
    return subprocess.run(
        [shell, str(SERVIDOR / "arrancar_motor.sh")], env=full_env, capture_output=True, text=True, timeout=10
    )


@linux_only
def test_arranque_monta_las_opciones(tmp_path: Path) -> None:
    result = _run_entrypoint(tmp_path, {"IBKR_ACCOUNT": "DUR933797", "IB_IGNORAR": "NVDA", "BOT_OPCIONES": "--x 1"})
    assert result.returncode == 0, result.stderr
    assert "ARGS: -m engine.live --bucle --ignorar NVDA --x 1" in result.stdout
    assert "--adoptar-posiciones" not in result.stdout


@linux_only
def test_arranque_rechaza_cuenta_real(tmp_path: Path) -> None:
    script = (SERVIDOR / "arrancar_motor.sh").read_text(encoding="utf-8")
    assert "exec sleep infinity" in script  # no se relanza en bucle: espera a una persona
    # Con "sleep" falso para no quedarse esperando en el test.
    (tmp_path / "sleep").write_text("#!/bin/sh\necho DORMIDO\n", encoding="utf-8")
    (tmp_path / "sleep").chmod(0o755)
    result = _run_entrypoint(tmp_path, {"IBKR_ACCOUNT": "U1234567"})
    assert "no es una cuenta paper" in result.stderr
    assert "DORMIDO" in result.stdout
    assert "ARGS:" not in result.stdout


@linux_only
def test_reiniciar_aplica_lo_cambiado_en_el_env(tmp_path: Path) -> None:
    """``bot reiniciar`` es lo que piden la guía y los avisos tras cambiar servidor/.env (IB_IGNORAR, la cuenta...).

    «docker compose restart» vuelve a arrancar los mismos contenedores, con las variables con las que se crearon: el
    motor seguía parado por el mismo descuadre aunque se hubiera corregido el archivo.
    """
    shell = shutil.which("bash")
    if shell is None:
        pytest.skip("sin bash")
    for name, body in {"docker": 'echo "DOCKER: $*"', "id": "echo 0", "sudo": "exit 9"}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    result = subprocess.run(
        [shell, str(SERVIDOR / "bot.sh"), "reiniciar"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "DOCKER: compose up -d" in result.stdout
    assert "--force-recreate" in result.stdout


WINDOWS = SERVIDOR / "windows"


@pytest.mark.parametrize("name", ["motor.bat", "Preparar_servidor_Windows.bat", "Ver_panel.bat"])
def test_bat_de_windows_en_ascii_y_crlf(name: str) -> None:
    raw = (WINDOWS / name).read_bytes()
    raw.decode("ascii")  # cmd.exe no lee bien UTF-8: nada de tildes en los .bat
    assert b"\n" not in raw.replace(b"\r\n", b""), "los .bat deben ir con saltos CRLF"


def test_preparador_windows_fija_paper_y_puerto_4002() -> None:
    raw = (WINDOWS / "preparar_windows.ps1").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "Windows PowerShell 5.1 necesita BOM para leer las tildes"
    text = raw.decode("utf-8-sig")
    assert "'TradingMode' = 'paper'" in text
    assert "set TRADING_MODE=paper" in text
    assert "'OverrideTwsApiPort' = '4002'" in text
    assert "Fijar-Clave $EnvFile 'IBKR_PORT' '4002'" in text
    assert "^(DU|DF)" in text  # solo cuentas paper
    assert "'IBKR_IGNORAR' 'NVDA'" in text
    IbkrSettings(port=4002)  # puerto paper aceptado por las guardas


def test_motor_windows_no_se_relanza_con_codigo_2_o_4() -> None:
    text = (WINDOWS / "motor.bat").read_text(encoding="ascii")
    assert "-m engine.live --bucle" in text
    assert '"%CODIGO%"=="2" goto parado' in text
    assert '"%CODIGO%"=="4" goto parado' in text
