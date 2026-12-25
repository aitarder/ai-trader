"""La app lanza la competición de noche, sin estorbar al bot, y enseña la clasificación."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.competition import CompetitionConfig
from engine.paper_twin import PaperTwinError, TwinProfile
from product_api import recursos
from product_api.competicion import START_MB, STOP_MB, CompetitionRunner, add_routes, machine_problem
from tests.helpers_competition import write_record

FRIDAY = date(2026, 12, 18)
OPEN = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
NIGHT = datetime(2026, 12, 18, 22, 30, tzinfo=UTC)
CONFIG = CompetitionConfig(True, 10_000.0, Path("velas"), (TwinProfile("a", label="A", about="algo"),))


class FakeProc:
    def __init__(self) -> None:
        self.code: int | None = None
        self.terminated = False

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.terminated, self.code = True, -1

    def wait(self, timeout: float | None = None) -> int | None:
        return self.code

    kill = terminate


class World:
    def __init__(self, tmp: Path) -> None:
        self.now, self.active, self.config = NIGHT, True, CONFIG
        self.machine: dict[int, str | None] = {}
        self.procs: list[FakeProc] = []
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        write_record(tmp / "lista.json", FRIDAY)
        self.runner = CompetitionRunner(
            tmp,
            lambda: self.active,
            load=lambda: self.config,
            record_path=lambda: tmp / "lista.json",
            popen=self.popen,
            now=lambda: self.now,
            machine=lambda needed: self.machine.get(needed),
        )

    def popen(self, command: list[str], **kwargs: Any) -> FakeProc:
        self.calls.append((command, kwargs))
        self.procs.append(FakeProc())
        return self.procs[-1]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def finish(tmp: Path, day: date = FRIDAY) -> None:
    folder = tmp / "engine_state" / "paper" / "a"
    folder.mkdir(parents=True, exist_ok=True)
    point = {"capital": 1.0, "last_day": day.isoformat(), "engine": {}, "broker": None, "journal_bytes": 0}
    (folder / "punto.json").write_text(json.dumps({**point, "frames": {}, "days": []}), encoding="utf-8")


def test_con_la_bolsa_abierta_solo_guarda_la_lista(world: World, tmp_path: Path) -> None:
    world.now = OPEN
    assert not world.runner.tick() and not world.calls
    assert (tmp_path / "engine_state" / "paper" / "_listas" / "2026-12-18.json").exists()


def test_de_noche_lanza_una_vez_en_otro_proceso(world: World, tmp_path: Path) -> None:
    assert world.runner.tick() and world.runner.running
    command, kwargs = world.calls[0]
    assert command[-2:] == ["-m", "engine.competition"] and kwargs["cwd"] == tmp_path
    assert not world.runner.tick()  # sigue en marcha
    finish(tmp_path)
    world.procs[0].code = 0
    assert not world.runner.tick() and len(world.calls) == 1  # al día: nada que hacer
    assert world.runner.problem is None


def test_si_falla_espera_una_hora(world: World) -> None:
    world.runner.tick()
    world.procs[0].code = 1
    assert not world.runner.tick() and "Se reintenta" in str(world.runner.problem)
    world.now += timedelta(minutes=59)
    assert not world.runner.tick()
    world.now += timedelta(minutes=2)
    assert world.runner.tick() and len(world.calls) == 2


def test_no_empieza_si_el_ordenador_no_puede(world: World) -> None:
    world.machine = {START_MB: "En pausa: poca memoria"}
    assert not world.runner.tick() and world.runner.estado()["problema"] == "En pausa: poca memoria"
    world.machine = {}
    assert world.runner.tick() and world.runner.problem is None  # en cuanto puede, sin esperar una hora


@pytest.mark.parametrize("why", ["memoria", "abre la bolsa"])
def test_se_para_a_medias_si_estorba(world: World, why: str) -> None:
    world.runner.tick()
    world.runner.tick()
    assert world.runner.running
    if why == "memoria":
        world.machine = {STOP_MB: "En pausa: poca memoria"}
    else:
        world.now = datetime(2026, 12, 21, 13, 46, tzinfo=UTC)  # lunes, 08:46 en Nueva York
    world.runner.tick()
    assert world.procs[0].terminated and not world.runner.running and "En pausa" in str(world.runner.problem)


def test_que_problemas_tiene_el_ordenador(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recursos, "on_battery", lambda: None)
    monkeypatch.setattr(recursos, "free_memory_mb", lambda: 500)
    assert machine_problem(300) is None and "500 MB" in str(machine_problem(900))
    monkeypatch.setattr(recursos, "free_memory_mb", lambda: None)
    assert machine_problem(900) is None  # lo que no se sabe no frena
    monkeypatch.setattr(recursos, "on_battery", lambda: True)
    assert "sin enchufar" in str(machine_problem(300))


def test_memoria_real_de_este_ordenador() -> None:
    free = recursos.free_memory_mb()
    assert free is None or free > 0
    assert recursos.on_battery() in (True, False, None)


def _not_the_bot(world: World) -> None:
    world.active = False


def _turned_off(world: World) -> None:
    world.config = CompetitionConfig(False, 10_000.0, Path("velas"), CONFIG.profiles)


@pytest.mark.parametrize("change", [_not_the_bot, _turned_off])
def test_solo_en_el_ordenador_del_bot_y_encendida(world: World, change: Callable[[World], None]) -> None:
    change(world)
    assert not world.runner.tick() and not world.calls


def test_al_cerrar_la_app_no_queda_huerfana(world: World) -> None:
    world.runner.tick()
    world.runner.shutdown()
    assert world.procs[0].terminated and not world.runner.tick() and len(world.calls) == 1


def test_ruta(world: World, tmp_path: Path) -> None:
    app = FastAPI()
    add_routes(app, world.runner, [])
    client = TestClient(app)
    body = client.get("/competicion").json()
    assert body["encendida"] and not body["simulando"] and body["clasificacion"] is None
    assert body["versiones"] == [{"id": "a", "nombre": "A", "que_cambia": "algo"}]
    path = tmp_path / "engine_state" / "paper" / "clasificacion.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"texto": "va ganando A"}', encoding="utf-8")
    assert client.get("/competicion").json()["clasificacion"] == {"texto": "va ganando A"}


def test_config_mala_no_rompe_la_pantalla(world: World) -> None:
    def broken() -> CompetitionConfig:
        raise PaperTwinError("frames debe ser una lista")

    world.runner._load = broken
    state = world.runner.estado()
    assert not state["encendida"] and "frames" in state["problema"] and state["versiones"] == []
