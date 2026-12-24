"""Tests del gestor del motor dentro de la app (S39, ``product_api/bot_local.py``). Procesos falsos, sin red."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from pathlib import Path

import pytest

from core.paths import HOME_ENV
from product_api.bot_local import (
    NEEDS_HUMAN,
    RUNNING,
    STOPPED,
    WAITING,
    BotLocalConfig,
    BotLocalService,
    KeepAwake,
    Supervisor,
    SupervisorSpec,
    engine_command,
    tail_file,
)
from tests.helpers_bot_local import FakePopen, wait_until


def make_service(
    tmp_path: Path, popen: FakePopen, *, port: int = 4002, open_: bool = True, **kw: object
) -> BotLocalService:
    return BotLocalService(
        tmp_path,
        popen=popen,
        keep_awake=KeepAwake(platform="linux", which=lambda _p: None),
        ibkr_address=lambda _h: ("127.0.0.1", port),
        port_open=lambda _h, _p: open_,
        relaunch_after=0.01,
        poll=0.01,
        wait_poll=0.01,
        **kw,  # type: ignore[arg-type]
    )


def test_comando_del_motor_es_el_bucle() -> None:
    assert engine_command()[1:] == ["-m", "engine.live", "--bucle"]


def test_arranca_y_para_el_motor(tmp_path: Path) -> None:
    popen = FakePopen([None])
    svc = make_service(tmp_path, popen)
    svc.start_motor()
    assert wait_until(lambda: svc.motor.status()["estado"] == RUNNING)
    assert popen.calls[0][-2:] == ["engine.live", "--bucle"]
    svc.stop_motor()
    assert popen.procs[0].terminated
    assert svc.motor.status()["estado"] == STOPPED
    assert "arranca" in (tmp_path / "engine_state" / "motor.log").read_text(encoding="utf-8")


def test_relanza_si_se_cae(tmp_path: Path) -> None:
    popen = FakePopen([1, 75, None])  # cae, el vigilante del PR #107 lo mata (75), y a la tercera aguanta
    svc = make_service(tmp_path, popen)
    svc.start_motor()
    assert wait_until(lambda: len(popen.calls) == 3)
    assert wait_until(lambda: svc.motor.status()["estado"] == RUNNING)
    assert svc.motor.status()["lanzamientos"] == 3
    svc.shutdown()


@pytest.mark.parametrize("code", [2, 4])
def test_no_relanza_las_paradas_que_necesitan_a_una_persona(tmp_path: Path, code: int) -> None:
    popen = FakePopen([code, None])
    svc = make_service(tmp_path, popen)
    svc.start_motor()
    assert wait_until(lambda: svc.motor.status()["estado"] == NEEDS_HUMAN)
    assert len(popen.calls) == 1
    assert svc.motor.status()["ultimo_codigo"] == code
    svc.shutdown()


def test_espera_a_ib_gateway_antes_de_lanzar(tmp_path: Path) -> None:
    popen = FakePopen([None])
    state = {"open": False}
    svc = BotLocalService(
        tmp_path,
        popen=popen,
        keep_awake=KeepAwake(platform="linux", which=lambda _p: None),
        ibkr_address=lambda _h: ("127.0.0.1", 4002),
        port_open=lambda _h, _p: state["open"],
        poll=0.01,
        wait_poll=0.01,
    )
    svc.start_motor()
    assert wait_until(lambda: "4002" in svc.motor.status()["detalle"])
    assert svc.motor.status()["estado"] == WAITING and not popen.calls
    state["open"] = True
    assert wait_until(lambda: svc.motor.status()["estado"] == RUNNING)
    svc.shutdown()


@pytest.mark.parametrize("port", [7496, 4001])
def test_nunca_arranca_con_puerto_de_dinero_real(tmp_path: Path, port: int) -> None:
    popen = FakePopen([None])
    svc = make_service(tmp_path, popen, port=port)
    with pytest.raises(ValueError, match="dinero real"):
        svc.start_motor()
    assert not popen.calls
    svc.config.update({"activo": True})
    assert svc.autostart() is False


def test_autostart_solo_con_el_modo_activo(tmp_path: Path) -> None:
    popen = FakePopen([None])
    svc = make_service(tmp_path, popen)
    assert svc.autostart() is False and not popen.calls
    svc.set_config({"activo": True})
    assert BotLocalConfig.load(tmp_path).activo is True
    assert svc.autostart() is True
    assert wait_until(lambda: len(popen.calls) == 1)
    svc.shutdown()


def test_config_valida_tipos_y_persiste(tmp_path: Path) -> None:
    svc = make_service(tmp_path, FakePopen([]))
    with pytest.raises(ValueError, match="sí o no"):
        svc.set_config({"activo": "si"})
    assert svc.set_config({"panel_equipo": True, "desconocido": 1})["panel_equipo"] is True
    assert BotLocalConfig.load(tmp_path).panel_equipo is True
    assert BotLocalConfig.load(tmp_path / "otra").activo is False  # sin archivo: apagado


def test_error_al_lanzar_queda_explicado(tmp_path: Path) -> None:
    def broken(*_a: object, **_k: object) -> object:
        raise FileNotFoundError("sin python")

    sup = Supervisor(
        SupervisorSpec(name="El motor", command=lambda: ["x"], cwd=tmp_path, log=tmp_path / "l.log", poll=0.01),
        popen=broken,
    )
    sup.start()
    assert wait_until(lambda: sup.status()["estado"] == NEEDS_HUMAN)
    assert "sin python" in sup.status()["detalle"]


def test_mantener_despierto_sigue_al_motor(tmp_path: Path) -> None:
    calls: list[int] = []

    def windows_state(flags: int) -> int:
        calls.append(flags)
        return 1

    keep = KeepAwake(platform="win32", windows_state=windows_state)
    svc = BotLocalService(
        tmp_path,
        popen=FakePopen([None]),
        keep_awake=keep,
        ibkr_address=lambda _h: ("127.0.0.1", 4002),
        port_open=lambda _h, _p: True,
        poll=0.01,
    )
    svc.start_motor()
    assert keep.active and svc.motor_status()["mantener_despierto"]["activo"]
    svc.stop_motor()
    assert not keep.active
    assert calls[0] == 0x80000001 and calls[-1] == 0x80000000  # ES_CONTINUOUS|ES_SYSTEM_REQUIRED y luego soltar


def test_mantener_despierto_apagado_en_config(tmp_path: Path) -> None:
    keep = KeepAwake(platform="win32", windows_state=lambda _f: 1)
    svc = BotLocalService(
        tmp_path,
        popen=FakePopen([None]),
        keep_awake=keep,
        ibkr_address=lambda _h: ("127.0.0.1", 4002),
        port_open=lambda _h, _p: True,
        poll=0.01,
    )
    svc.set_config({"mantener_despierto": False})
    svc.start_motor()
    assert not keep.active
    svc.set_config({"mantener_despierto": True})
    assert keep.active
    svc.shutdown()
    assert not keep.active


def test_keep_awake_mac_y_linux() -> None:
    popen = FakePopen([None])
    mac = KeepAwake(platform="darwin", popen=popen, which=lambda p: f"/usr/bin/{p}")
    assert mac.enable() == "caffeinate" and popen.calls[0][0] == "caffeinate"
    mac.disable()
    assert popen.procs[0].terminated and not mac.active

    popen2 = FakePopen([None])
    linux = KeepAwake(platform="linux", popen=popen2, which=lambda p: f"/usr/bin/{p}")
    assert linux.enable() == "systemd-inhibit" and "--what=sleep:idle" in popen2.calls[0]
    assert linux.enable() == "systemd-inhibit" and len(popen2.calls) == 1  # idempotente
    linux.disable()

    none = KeepAwake(platform="linux", popen=FakePopen([]), which=lambda _p: None)
    assert none.enable() is None and not none.active


def test_tail_file(tmp_path: Path) -> None:
    assert tail_file(tmp_path / "no.log") == []
    f = tmp_path / "a.log"
    f.write_text("\n".join(f"l{i}" for i in range(500)), encoding="utf-8")
    assert tail_file(f, 3) == ["l497", "l498", "l499"]


def test_sidecar_no_arranca_el_motor_dos_veces(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Con «este ordenador es el bot» activo, el motor lo lleva el gestor y no el arranque antiguo del servidor."""
    import io

    from product_api import sidecar

    monkeypatch.chdir(tmp_path)  # ``main`` cambia la carpeta y AI_TRADER_HOME: que no les quede a los demás tests
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    started: list[Path] = []
    (tmp_path / "bot_local.json").write_text('{"activo": true}', encoding="utf-8")
    sidecar.main(
        ["--carpeta", str(tmp_path), "--puerto", "0"],
        serve=lambda _p: None,
        start_engine=lambda h: started.append(h),
        stdin=io.StringIO(""),
    )
    assert started == []
    (tmp_path / "bot_local.json").write_text('{"activo": false}', encoding="utf-8")
    sidecar.main(
        ["--carpeta", str(tmp_path), "--puerto", "0"],
        serve=lambda _p: None,
        start_engine=lambda h: started.append(h),
        stdin=io.StringIO(""),
    )
    assert started == [tmp_path.resolve()]


def _auto_clock(step: float = 100.0) -> Callable[[], float]:
    """Reloj que avanza solo en cada lectura (lo lee únicamente el hilo vigilante)."""
    ticks = itertools.count(0.0, step)
    return lambda: next(ticks)


def _gateway_spec(tmp_path: Path, serving: Callable[[], bool], **kw: object) -> SupervisorSpec:
    return SupervisorSpec(
        name="IB Gateway",
        command=lambda: ["gw"],
        cwd=tmp_path,
        log=tmp_path / "g.log",
        no_relaunch=frozenset(),
        relaunch_after=0.0,
        poll=0.001,
        serving=serving,
        **kw,  # type: ignore[arg-type]
    )


def test_vivo_sin_servicio_se_relanza_hasta_un_tope(tmp_path: Path) -> None:
    # 16-12: IB Gateway se quedó de 8:02 a 11:26 en el inicio de sesión, vivo, y nadie lo relanzó.
    popen = FakePopen([None, None, None])
    sup = Supervisor(_gateway_spec(tmp_path, lambda: False, max_stuck_restarts=2), popen=popen, clock=_auto_clock())
    sup.start()
    assert wait_until(lambda: sup.status()["estado"] == NEEDS_HUMAN, 5.0)
    assert len(popen.procs) == 3 and all(p.terminated for p in popen.procs)
    assert "Se reintenta solo a las" in sup.status()["detalle"] and sup.running  # sigue esperando, no se rinde
    log = (tmp_path / "g.log").read_text(encoding="utf-8")
    assert "reintento 1 de 2 en 24 h" in log and "reintento 2 de 2 en 24 h" in log
    assert sup.start()  # una persona pulsa Arrancar: vuelve a lanzarlo ya
    assert wait_until(lambda: len(popen.procs) == 4)
    sup.stop()


def test_lo_que_no_cuenta_no_agota_el_tope(tmp_path: Path) -> None:
    # 21-12: IBKR frenaba los inicios de sesión («Authenticating...»); eso no bloquea la cuenta, así que no hay tope.
    popen = FakePopen([None] * 6)
    spec = _gateway_spec(
        tmp_path, lambda: False, max_stuck_restarts=1, stuck_backoff=(0.0,), stuck_counts=lambda: False
    )
    sup = Supervisor(spec, popen=popen, clock=_auto_clock())
    sup.start()
    assert wait_until(lambda: len(popen.procs) >= 5)
    assert sup.status()["estado"] != NEEDS_HUMAN
    assert "reintento seguido n.º 4 (no cuenta para el tope)" in (tmp_path / "g.log").read_text(encoding="utf-8")
    sup.stop()


def test_espera_creciente_entre_relanzamientos_sin_servicio(tmp_path: Path) -> None:
    sup = Supervisor(_gateway_spec(tmp_path, lambda: False, stuck_backoff=(60.0, 300.0, 900.0)))
    waits = []
    for streak in range(1, 6):
        sup._stuck_streak = streak
        waits.append(sup._stuck_wait())
    assert waits == [60.0, 300.0, 900.0, 900.0, 900.0]
    plain = Supervisor(_gateway_spec(tmp_path, lambda: False))
    plain._stuck_streak = 3
    assert plain._stuck_wait() == 0.0  # sin escalera: ``relaunch_after``


def test_tope_agotado_espera_a_que_se_libere_un_hueco(tmp_path: Path) -> None:
    from product_api.bot_local import STUCK_WINDOW_SECONDS

    now = [10_000.0]
    sup = Supervisor(_gateway_spec(tmp_path, lambda: False), clock=lambda: now[0])
    sup._stuck_restarts = [9_000.0, 9_500.0]
    assert sup._until_free_slot() == 9_000.0 + STUCK_WINDOW_SECONDS - now[0]
    now[0] = 9_000.0 + STUCK_WINDOW_SECONDS + 5
    assert sup._until_free_slot() == 0.0  # ya libre: al menos ``relaunch_after`` (0 en el test)


def test_con_servicio_no_se_relanza(tmp_path: Path) -> None:
    checks = [0]

    def serving() -> bool:
        checks[0] += 1
        return True

    popen = FakePopen([None])
    sup = Supervisor(_gateway_spec(tmp_path, serving), popen=popen, clock=_auto_clock())
    sup.start()
    assert wait_until(lambda: checks[0] >= 30)
    assert len(popen.procs) == 1 and not popen.procs[0].terminated and sup.status()["estado"] == RUNNING
    sup.stop()


def test_caidas_cortas_del_servicio_no_relanzan(tmp_path: Path) -> None:
    pattern = itertools.cycle([False, False, True])  # nunca 10 min seguidos sin servicio
    checks = [0]

    def serving() -> bool:
        checks[0] += 1
        return next(pattern)

    popen = FakePopen([None])
    sup = Supervisor(_gateway_spec(tmp_path, serving), popen=popen, clock=_auto_clock())
    sup.start()
    assert wait_until(lambda: checks[0] >= 30)
    assert len(popen.procs) == 1 and not popen.procs[0].terminated
    sup.stop()
