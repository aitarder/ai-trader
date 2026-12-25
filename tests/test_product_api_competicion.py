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
from product_api.competicion import CompetitionRunner, add_routes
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
