"""Tests del servidor de la app instalada (S22, ``product_api/sidecar.py``). Sin red."""

from __future__ import annotations

import http.client
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from core.paths import HOME_ENV, REPO_DIR, project_root
from product_api import sidecar
from tools.probar_servidor_empaquetado import ROUTES


def test_project_root_por_defecto_es_el_repo() -> None:
    assert project_root({}) == REPO_DIR
    assert project_root({HOME_ENV: "  "}) == REPO_DIR


def test_project_root_con_variable(tmp_path: Path) -> None:
    assert project_root({HOME_ENV: str(tmp_path)}) == tmp_path.resolve()


def test_lo_que_escribe_un_modulo_llega_linea_a_linea(tmp_path: Path) -> None:
    """Una validación de horas lanzada desde la app no enseñaba ningún progreso hasta terminar."""
    slow = "import sys\nprint('Validando trend_v1...')\nsys.stdin.readline()\n"
    (tmp_path / "modulo_largo.py").write_text(slow, encoding="utf-8")
    code = "from product_api.sidecar import run_module; raise SystemExit(run_module(['-m', 'modulo_largo']))"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), str(REPO_DIR)])
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env
    )
    assert proc.stdin is not None and proc.stdout is not None
    first: list[str] = []
    reading = threading.Thread(target=lambda out=proc.stdout: first.append(out.readline()), daemon=True)
    reading.start()
    reading.join(timeout=15)
    seen, running = list(first), proc.poll() is None
    proc.communicate("\n", timeout=20)
    assert seen == ["Validando trend_v1...\n"] and running


def like_packaged_windows(code: str, folder: Path) -> subprocess.CompletedProcess[bytes]:
    """Lanza ``code`` con la salida en cp1252, como el servidor empaquetado en Windows (no atiende a PYTHONUTF8)."""
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONPATH": os.pathsep.join([str(folder), str(REPO_DIR)])}
    return subprocess.run([sys.executable, "-c", code], capture_output=True, env=env, timeout=60, check=False)


def test_un_backtest_lanzado_desde_la_app_en_windows_no_acaba_en_error(tmp_path: Path) -> None:
    """Su resumen lleva «→»: el programa terminaba el cálculo, se caía al imprimirlo y la app decía «error»."""
    (tmp_path / "resumen.py").write_text("print('Backtest 2024 → 2025: caída máxima 3 %')\n", encoding="utf-8")
    code = "from product_api.sidecar import run_module; raise SystemExit(run_module(['-m', 'resumen']))"
    done = like_packaged_windows(code, tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode("utf-8").strip() == "Backtest 2024 → 2025: caída máxima 3 %"


def test_el_servidor_arranca_con_un_usuario_de_windows_con_cualquier_letra(tmp_path: Path) -> None:
    code = "from product_api.sidecar import _ensure_streams; _ensure_streams(); print('C:/Users/Łukasz/AI Trader')"
    done = like_packaged_windows(code, tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode("utf-8").strip() == "C:/Users/Łukasz/AI Trader"


def test_carpeta_de_usuario_por_sistema() -> None:
    win = sidecar.user_data_dir({"APPDATA": r"C:\Users\ana\AppData\Roaming"}, "win32")
    assert str(win).endswith("AI Trader") and "Roaming" in str(win)
    mac = sidecar.user_data_dir({"HOME": "/Users/ana"}, "darwin")
    assert mac == Path("/Users/ana/Library/Application Support/AI Trader")
    linux = sidecar.user_data_dir({"HOME": "/home/ana"}, "linux")
    assert linux == Path("/home/ana/.local/share/AI Trader")


def test_resolve_home_prioridades(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    assert sidecar.resolve_home(a, {HOME_ENV: str(b)}) == a.resolve()
    assert sidecar.resolve_home(None, {HOME_ENV: str(b)}) == b.resolve()
    assert sidecar.resolve_home(None, {"HOME": str(tmp_path)}) == sidecar.user_data_dir({"HOME": str(tmp_path)})


def _bundle(tmp_path: Path) -> Path:
    bundle = tmp_path / "bundle"
    (bundle / "config").mkdir(parents=True)
    (bundle / ".env.example").write_text("API_TOKEN=\n", encoding="utf-8")
    (bundle / "config" / "risk_limits.example.yaml").write_text("a: 1\n", encoding="utf-8")
    return bundle


def test_prepare_home_crea_y_no_pisa_lo_del_usuario(tmp_path: Path) -> None:
    bundle, home = _bundle(tmp_path), tmp_path / "home"
    created = sidecar.prepare_home(home, bundle)
    assert ".env" in created and "config/risk_limits.example.yaml" in created
    assert (home / ".env").read_text(encoding="utf-8") == "API_TOKEN=\n"
    # El usuario edita .env y su propio yaml; una versión nueva cambia el ejemplo.
    (home / ".env").write_text("API_TOKEN=secreto\n", encoding="utf-8")
    (home / "config" / "risk_limits.yaml").write_text("a: 9\n", encoding="utf-8")
    (bundle / "config" / "risk_limits.example.yaml").write_text("a: 2\n", encoding="utf-8")
    again = sidecar.prepare_home(home, bundle)
    assert again == ["config/risk_limits.example.yaml"]
    assert (home / ".env").read_text(encoding="utf-8") == "API_TOKEN=secreto\n"
    assert (home / "config" / "risk_limits.yaml").read_text(encoding="utf-8") == "a: 9\n"
    assert (home / "config" / "risk_limits.example.yaml").read_text(encoding="utf-8") == "a: 2\n"
    assert sidecar.prepare_home(home, bundle) == []


def test_prepare_home_en_el_repo_no_copia_nada() -> None:
    assert sidecar.prepare_home(REPO_DIR, REPO_DIR) == []


def test_el_paquete_trae_los_ejemplos() -> None:
    assert (sidecar.bundle_dir() / ".env.example").exists()
    assert list((sidecar.bundle_dir() / "config").glob("*.example.yaml"))


def answer(port: int, route: str) -> int | None:
    """Código HTTP con el que contesta la API (None = no contesta)."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request("GET", f"/{route}")
        return connection.getresponse().status
    except OSError:
        return None
    finally:
        connection.close()


def test_recien_instalada_la_app_abre_su_servidor(tmp_path: Path) -> None:
    """El primer arranque de verdad: carpeta vacía, ajustes de fábrica, lanzado como lo lanza la app y hasta que se va.

    Los demás tests escriben su propio ``.env``: ninguno veía que con el de fábrica el servidor no arrancaba.
    """
    pytest.importorskip("uvicorn")
    port, home, log = sidecar.free_port(0), tmp_path / "AI Trader", tmp_path / "servidor.log"
    mine = ("AI_TRADER_", "API_", "IBKR_", "NTFY_")  # los ajustes de quien lanza los tests no pintan nada aquí
    env = {k: v for k, v in os.environ.items() if not k.startswith(mine)} | {"PYTHONPATH": str(REPO_DIR)}
    args = ["--carpeta", str(home), "--puerto", str(port), "--motor", "no", "--vigilar-entrada"]
    command = [sys.executable, "-m", "product_api.sidecar", *args]
    with log.open("wb") as out:
        server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=out, env=env, cwd=tmp_path)
    assert server.stdin is not None
    try:
        deadline = time.monotonic() + 60
        while answer(port, "estado") is None and server.poll() is None and time.monotonic() < deadline:
            time.sleep(0.2)
        codes = {route: answer(port, route) for route in ROUTES}
    finally:
        server.stdin.close()
        exit_code = server.wait(timeout=45)
    said = log.read_text(encoding="utf-8", errors="replace")
    assert all(code is not None and code < 500 for code in codes.values()), f"{codes}\n{said}"
    assert exit_code == 0 and "Traceback" not in said, said
    assert (home / ".env").read_bytes() == (REPO_DIR / ".env.example").read_bytes()


def test_menos_m_ejecuta_un_modulo(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    assert sidecar.main(["-m", "platform", "--terse"]) == 0
    assert capsys.readouterr().out.strip()
    assert sidecar.run_module(["-m"]) == 2


def test_menos_m_devuelve_el_codigo_de_salida(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "s22_sale_con_3.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    assert sidecar.run_module(["-m", "s22_sale_con_3"]) == 3


def test_free_port() -> None:
    assert sidecar.free_port(8765) == 8765
    assert 0 < sidecar.free_port(0) < 65536


def test_main_prepara_la_carpeta_y_arranca_la_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(HOME_ENV, raising=False)
    monkeypatch.setattr(sidecar, "bundle_dir", lambda: _bundle(tmp_path))
    home = tmp_path / "datos"
    seen: dict[str, object] = {}

    def serve(port: int) -> None:
        seen["port"] = port
        seen["cwd"] = Path.cwd()
        seen["env"] = os.environ[HOME_ENV]

    def no_engine(_home: Path) -> None:
        raise AssertionError("con --motor no no se arranca el motor")

    try:
        code = sidecar.main(
            ["--carpeta", str(home), "--puerto", "9999", "--motor", "no"], serve=serve, start_engine=no_engine
        )
    finally:
        os.environ.pop(HOME_ENV, None)
    assert code == 0
    assert seen == {"port": 9999, "cwd": home.resolve(), "env": str(home.resolve())}
    assert (home / ".env").exists() and (home / "config" / "risk_limits.example.yaml").exists()


def test_main_para_el_motor_al_terminar(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sidecar, "bundle_dir", lambda: _bundle(tmp_path))
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        sidecar.main(["--carpeta", str(tmp_path / "d")], serve=lambda _p: None, start_engine=lambda _h: proc)
    finally:
        os.environ.pop(HOME_ENV, None)
        if proc.poll() is None:
            proc.kill()
    assert proc.wait(timeout=15) is not None


def test_vigilar_entrada_cierra_al_cortarse(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sidecar, "bundle_dir", lambda: _bundle(tmp_path))
    exits: list[int] = []

    def serve(_port: int) -> None:
        end = time.monotonic() + 5
        while not exits and time.monotonic() < end:
            time.sleep(0.01)

    try:
        sidecar.main(
            ["--carpeta", str(tmp_path / "d"), "--motor", "no", "--vigilar-entrada"],
            serve=serve,
            stdin=io.StringIO("hola\n"),
            exit_now=exits.append,
        )
    finally:
        os.environ.pop(HOME_ENV, None)
    assert exits == [0]


def test_stop_process_tolera_none_y_terminados() -> None:
    sidecar.stop_process(None)
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=15)
    sidecar.stop_process(proc)


def test_private_stdin_aparta_la_tuberia_y_los_hijos_reciben_nul() -> None:
    """Con ``--vigilar-entrada``, los procesos que lanza el servidor no heredan la tubería de la app.

    En Windows heredarla mientras otro hilo la lee colgaba ``CreateProcess`` (app 0.3.3: «El motor no responde»).
    Aquí se comprueba el efecto en todas las plataformas: el hijo lee ``NUL`` (vacío) y la tubería sigue llegando
    solo al lector privado.
    """
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(
        """
        import subprocess, sys
        from product_api.sidecar import private_stdin
        stream = private_stdin()
        child = subprocess.run(
            [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"],
            capture_output=True, text=True, timeout=20,
        )
        print("hijo:", child.stdout.strip())
        print("privada:", stream.readline().strip())
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", code], input="hola\n", capture_output=True, text=True, timeout=60, check=True
    )
    assert "hijo: ''" in done.stdout
    assert "privada: hola" in done.stdout
