"""Vigilancia del motor y de IB Gateway en los momentos malos: parar a mitad de lanzar, errores pasajeros, un Gateway
que ya estaba abierto y los avisos de «lleva N minutos así»."""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from product_api import bot_local
from product_api import notificaciones as nt
from product_api.bot_local import (
    NEEDS_HUMAN,
    RELAUNCHING,
    RUNNING,
    STEADY_SECONDS,
    STOPPED,
    WAITING,
    BotLocalConfig,
    Supervisor,
    SupervisorSpec,
)
from tests.helpers_bot_local import FakePopen, FakeProc, wait_until


def spec(tmp_path: Path, **kw: Any) -> SupervisorSpec:
    base: dict[str, Any] = {
        "name": "El motor",
        "command": lambda: ["motor"],
        "cwd": tmp_path,
        "log": tmp_path / "motor.log",
        "relaunch_after": 0.0,
        "poll": 0.001,
        "wait_poll": 0.001,
    }
    return SupervisorSpec(**{**base, **kw})


def ticking(step: float = 100.0) -> Callable[[], float]:
    ticks = itertools.count(0.0, step)
    return lambda: next(ticks)


# --- parar y lanzar ------------------------------------------------------------------------------------------------


def test_stopping_while_launching_does_not_leave_an_orphan(tmp_path: Path) -> None:
    """«Parar» justo mientras se creaba el proceso: aún no había nada que terminar, y el motor recién nacido se quedaba
    en marcha sin vigilante. Al pulsar Arrancar había dos."""
    launching, go = threading.Event(), threading.Event()
    proc = FakeProc()

    def slow_popen(command: list[str], **_kw: Any) -> FakeProc:
        launching.set()
        go.wait(5)
        return proc

    sup = Supervisor(spec(tmp_path), popen=slow_popen)
    sup.start()
    assert launching.wait(5)
    stopper = threading.Thread(target=sup.stop)
    stopper.start()
    assert wait_until(sup._run.stop.is_set)
    go.set()
    stopper.join(5)
    assert proc.terminated and not sup.running and sup.status()["estado"] == STOPPED


def test_a_slow_stop_does_not_leave_two_watchers(tmp_path: Path) -> None:
    """Reiniciar mientras el hilo anterior seguía ocupado lo devolvía a la vida: dos vigilantes y dos motores."""
    busy, go = threading.Event(), threading.Event()
    asks: list[str] = []

    def wait_for() -> str | None:
        asks.append(threading.current_thread().name)
        if len(asks) == 1:  # la primera comprobación se queda colgada
            busy.set()
            go.wait(5)
        return None

    popen = FakePopen([None, None])
    sup = Supervisor(spec(tmp_path, wait_for=wait_for), popen=popen)
    sup.start()
    first = sup._thread
    assert first is not None and busy.wait(5)
    sup.stop(timeout=0.01)
    sup.start()
    assert wait_until(lambda: len(popen.calls) == 1)
    go.set()
    first.join(5)
    assert not first.is_alive()
    assert wait_until(lambda: sup.status()["estado"] == RUNNING)
    assert len(popen.calls) == 1 and not popen.procs[0].terminated, "un solo motor, y sigue en marcha"
    sup.stop()


def test_an_unexpected_error_does_not_end_the_watch(tmp_path: Path) -> None:
    """Sin memoria (la Surface va justa) el hilo vigilante moría en silencio y nadie relanzaba ya el motor."""
    popen = FakePopen([None, None])
    sup = Supervisor(spec(tmp_path), popen=popen)
    original, fails = sup._watch, [MemoryError("sin memoria")]

    def flaky(proc: Any, run: Any) -> int | None:
        if fails:
            raise fails.pop()
        return original(proc, run)

    sup._watch = flaky  # type: ignore[method-assign]
    sup.start()
    log = tmp_path / "motor.log"
    assert wait_until(lambda: log.exists() and "error al vigilar (MemoryError" in log.read_text(encoding="utf-8"))
    assert len(popen.calls) == 1, "el motor sigue vivo: se vigila ese, no se lanza otro"
    popen.procs[0].code = 1
    assert wait_until(lambda: len(popen.calls) == 2), "y si se cae, se relanza"
    sup.stop()


def test_a_passing_error_launching_is_retried(tmp_path: Path) -> None:
    """El registro abierto por otro programa o Windows sin memoria virtual: se pasa solo. Antes el motor se quedaba
    parado hasta que alguien pulsara Arrancar."""
    tries: list[int] = []
    good = FakePopen([None])

    def flaky(command: list[str], **kw: Any) -> FakeProc:
        tries.append(1)
        if len(tries) < 3:
            raise OSError(1455, "El archivo de paginación es demasiado pequeño")
        return good(command, **kw)

    sup = Supervisor(spec(tmp_path), popen=flaky)
    sup.start()
    assert wait_until(lambda: sup.status()["estado"] == RUNNING)
    assert len(tries) == 3 and sup.status()["lanzamientos"] == 1
    assert "se reintenta en 0 s" in (tmp_path / "motor.log").read_text(encoding="utf-8")
    sup.stop()


def test_a_missing_program_needs_a_person(tmp_path: Path) -> None:
    def missing(*_a: Any, **_k: Any) -> FakeProc:
        raise FileNotFoundError(2, "No existe servidor-app.exe")

    sup = Supervisor(spec(tmp_path), popen=missing)
    sup.start()
    assert wait_until(lambda: sup.status()["estado"] == NEEDS_HUMAN)
    assert wait_until(lambda: not sup.running)


# --- IB Gateway que ya estaba abierto ------------------------------------------------------------------------------


def test_an_open_gateway_is_watched_and_replaced_when_it_closes(tmp_path: Path) -> None:
    """Al actualizarse la app, IB Gateway sigue abierto. No se lanza otro, pero antes tampoco lo vigilaba nadie: si se
    cerraba, el motor se quedaba esperando hasta que alguien abriera la app y pulsara Arrancar."""
    up = [True]
    popen = FakePopen([None])

    def serving() -> bool:  # el que se lanza sí da servicio: si no, se relanzaría otra vez a los pocos milisegundos
        return up[0] or bool(popen.calls)

    sup = Supervisor(
        spec(tmp_path, name="IB Gateway", serving=serving, adopt_running=True, stuck_check_every=0.001),
        popen=popen,
        clock=ticking(),
    )
    sup.start()
    assert wait_until(lambda: sup.status()["detalle"] == "Ya estaba abierto: se vigila.")
    assert sup.status()["estado"] == RUNNING and sup.running and popen.calls == []
    up[0] = False
    assert wait_until(lambda: len(popen.calls) == 1), "se cerró: se lanza el nuestro"
    log = (tmp_path / "motor.log").read_text(encoding="utf-8")
    assert "ya estaba abierto; no se lanza otro" in log and "lleva 10 min sin responder" in log
    sup.stop()


def test_a_short_cut_of_the_open_gateway_does_not_launch_another(tmp_path: Path) -> None:
    """IB Gateway se reinicia solo cada día (un par de minutos con el puerto cerrado)."""
    checks = [0]
    pattern = itertools.cycle([True, False, False])

    def serving() -> bool:
        checks[0] += 1
        return next(pattern)

    popen = FakePopen([None])
    sup = Supervisor(
        spec(tmp_path, serving=serving, adopt_running=True, stuck_check_every=0.0), popen=popen, clock=ticking()
    )
    sup.start()
    assert wait_until(lambda: checks[0] >= 30)
    assert popen.calls == [] and sup.status()["estado"] == RUNNING
    sup.stop()
    assert sup.status()["estado"] == STOPPED


def test_an_open_gateway_can_be_stopped_from_the_app(tmp_path: Path) -> None:
    sup = Supervisor(spec(tmp_path, serving=lambda: True, adopt_running=True, stuck_check_every=30.0))
    sup.start()
    assert wait_until(lambda: sup.status()["estado"] == RUNNING)
    sup.stop(timeout=5)
    assert not sup.running, "se para al momento, sin esperar a la siguiente comprobación"


# --- avisos --------------------------------------------------------------------------------------------------------


def test_waiting_for_ibkr_keeps_its_start_time_and_reaches_the_phone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Esperando a IBKR, el estado se repite cada 10 s y renovaba «desde»: el aviso de «lleva 10 min sin poder
    arrancar» no podía salir nunca (el 16-12 fueron tres horas y media)."""
    now = [datetime(2026, 12, 24, 15, 0, tzinfo=UTC)]
    monkeypatch.setattr(bot_local, "_now", lambda: now[0].isoformat())
    asks: list[int] = []

    def wait_for() -> str:
        asks.append(1)
        return "Esperando a IB Gateway (puerto 4002)"

    sup = Supervisor(spec(tmp_path, wait_for=wait_for), popen=FakePopen([]))
    sup.start()
    assert wait_until(lambda: len(asks) > 3)
    now[0] += timedelta(minutes=12)
    seen = len(asks)
    assert wait_until(lambda: len(asks) > seen + 3)
    status = sup.status()
    assert status["estado"] == WAITING and status["desde"] == "2026-12-24T15:00:00+00:00"
    alerts = nt.health_messages({"motor": status}, now[0], {})
    assert [m.title for m in alerts] == ["El motor lleva 12 min sin poder arrancar"]
    sup.stop()


def test_only_crashes_in_a_row_are_a_relaunch_alert(tmp_path: Path) -> None:
    """Contaba los arranques desde que se abrió la app: tras días abierta, un relanzamiento suelto (el vigilante, la
    actualización nocturna de IBKR) ya salía como «El motor se cae y se relanza»."""
    states: list[dict[str, Any]] = []
    sup = Supervisor(spec(tmp_path), popen=FakePopen([75, 75, 75, 75, None]), clock=ticking(STEADY_SECONDS))
    original = sup._set

    def spy(state: str, detail: str, run: Any = None) -> None:
        original(state, detail, run)
        states.append(sup.status())

    sup._set = spy  # type: ignore[method-assign]
    sup.start()
    assert wait_until(lambda: sup.status()["lanzamientos"] == 5)
    now = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)
    relaunching = [s for s in states if s["estado"] == RELAUNCHING]
    assert len(relaunching) == 4 and {s["caidas_seguidas"] for s in relaunching} == {1}, "cada una tras aguantar bien"
    assert all(nt.health_messages({"motor": s}, now, {}) == [] for s in relaunching)
    sup.stop()

    quick = Supervisor(spec(tmp_path), popen=FakePopen([1, 1, 1, None]), clock=ticking(1.0))
    seen: list[dict[str, Any]] = []
    set_quick = quick._set

    def spy_quick(state: str, detail: str, run: Any = None) -> None:
        set_quick(state, detail, run)
        seen.append(quick.status())

    quick._set = spy_quick  # type: ignore[method-assign]
    quick.start()
    assert wait_until(lambda: quick.status()["lanzamientos"] == 4)
    alerts = [m for s in seen for m in nt.health_messages({"motor": s}, now, {}) if "se cae" in m.title]
    assert len(alerts) == 1 and "Lleva 3 arranques seguidos" in alerts[0].body
    quick.stop()


# --- configuración -------------------------------------------------------------------------------------------------


def test_the_settings_of_this_computer_survive_a_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``bot_local.json`` a medias = «este ordenador no es el bot»: tras un apagón la app no arrancaba el motor."""
    cfg = BotLocalConfig.load(tmp_path)
    cfg.update({"activo": True})

    def cut(self: Path, *_a: Any, **_k: Any) -> int:
        raise OSError(28, "No queda espacio en el disco")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", cut)
        patch.setattr(Path, "write_bytes", cut)
        with pytest.raises(OSError):
            BotLocalConfig.load(tmp_path).update({"mantener_despierto": False})
    again = BotLocalConfig.load(tmp_path)
    assert again.activo and again.mantener_despierto
