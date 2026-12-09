"""Vigilante del bucle del motor (engine/watchdog.py)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from engine.watchdog import Watchdog, watchdog_timeout


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def make(timeout: float = 100.0) -> tuple[Watchdog, FakeClock, list[float]]:
    clock = FakeClock()
    hung: list[float] = []
    return Watchdog(timeout, check_every=10.0, clock=clock, on_hung=hung.append), clock, hung


def test_timeout_es_cuatro_intervalos_y_al_menos_20_min() -> None:
    assert watchdog_timeout(timedelta(minutes=5)) == 20 * 60
    assert watchdog_timeout(timedelta(minutes=60)) == 4 * 3600


def test_con_latidos_no_salta() -> None:
    wd, clock, hung = make()
    for _ in range(50):
        clock.t += 10
        wd.beat()
        assert not wd.check()
    assert hung == []


def test_sin_latidos_salta_cuando_pasa_el_tiempo() -> None:
    wd, clock, hung = make()
    for _ in range(10):
        clock.t += 10
        assert not wd.check()
    clock.t += 10
    assert wd.check()
    assert hung == [110.0]


def test_suspension_del_equipo_no_cuenta_como_cuelgue() -> None:
    wd, clock, hung = make()
    clock.t += 3600  # el vigilante tampoco corrió: el equipo dormía
    assert not wd.check()
    clock.t += 10
    assert not wd.check()
    assert hung == []


def test_parametros_invalidos() -> None:
    with pytest.raises(ValueError):
        Watchdog(0)


def test_utf8_env_fuerza_utf8() -> None:
    from tools.arrancar import utf8_env

    env = utf8_env({"PATH": "x", "PYTHONIOENCODING": "cp1252"})
    assert env == {"PATH": "x", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
