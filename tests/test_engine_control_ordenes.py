"""Buzón de órdenes de la app (``engine.control``): un kill-switch no se pierde ni se queda detrás de otra orden."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import engine.live as live
from engine.control import CommandInbox, apply_commands, read_status, take_commands
from engine.runner import Engine, EngineConfig
from tests.helpers_engine import FakeCosts, make_bars, stock
from tests.test_engine_live import CLOSES, FakeSource, day, live_config, session
from tests.test_engine_review import avail, sim_world

AAA = stock("AAA")


def small_engine() -> Engine:
    engine, _, _ = sim_world(make_bars(AAA, [100.0] * 5), {}, [AAA])
    engine.step(avail(3))
    return engine


def notes_of(engine: Engine) -> list[str]:
    return [n.message for n in engine.journal.notes]  # type: ignore[attr-defined]


def test_kill_switch_survives_a_cut_before_being_applied(tmp_path: Path) -> None:
    """El motor recoge la orden y se corta (la app se actualiza, se va la luz): el siguiente la vuelve a encontrar.
    Antes se borraba al leerla."""
    path = tmp_path / "commands.jsonl"
    CommandInbox(path).send("kill_switch_on", {"reason": "botón"})
    assert [c.kind for c in CommandInbox(path).drain()] == ["kill_switch_on"]  # y aquí muere el proceso
    CommandInbox(path).send("set_capital", {"value": 5_000.0})  # mientras tanto llega otra

    engine = small_engine()
    inbox = CommandInbox(path)
    assert inbox.pending()
    done = take_commands(inbox, engine, avail(4))
    assert done == ["kill-switch activado", "capital asignado 5000"], "en el orden en que se pidieron"
    assert engine.kill_switch.active and engine.allocated_capital == 5_000.0
    assert not inbox.pending() and list(tmp_path.iterdir()) == []


def test_an_order_the_engine_rejects_does_not_hide_the_kill_switch(tmp_path: Path) -> None:
    """Un capital que no vale lanzaba un error y el kill-switch pedido detrás se perdía."""
    engine = small_engine()
    inbox = CommandInbox(tmp_path / "commands.jsonl")
    inbox.send("set_capital", {"value": -5.0})
    inbox.send("set_capital", {})
    inbox.send("kill_switch_off", {"who": ""})
    inbox.send("kill_switch_on", {"reason": "botón"})
    assert take_commands(inbox, engine, avail(4)) == ["kill-switch activado"]
    assert engine.kill_switch.active and engine.allocated_capital == 10_000.0
    rejected = [n for n in notes_of(engine) if n.startswith("orden de la app no aplicada")]
    assert [n.split("(")[1].split(")")[0] for n in rejected] == ["set_capital", "set_capital", "kill_switch_off"]


def test_broken_lines_are_ignored_and_the_rest_is_applied(tmp_path: Path) -> None:
    path = tmp_path / "commands.jsonl"
    inbox = CommandInbox(path)
    path.write_text('{"kind": "borrar_todo", "at": "2026-12-24T10:00:00+00:00"}\n["x"]\nno es json\n', encoding="utf-8")
    inbox.send("kill_switch_on", {"reason": "titular con\u2028salto raro"})
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"kind": "kill_switch_off", "at": "2026-')  # la API se cortó escribiendo
    engine = small_engine()
    assert take_commands(inbox, engine, avail(4)) == ["kill-switch activado"]
    assert not inbox.pending()


def test_an_order_after_a_cut_one_is_not_lost(tmp_path: Path) -> None:
    """Se fue la luz mientras la app escribía una orden: la siguiente se pegaba a sus restos y no se aplicaba."""
    inbox = CommandInbox(tmp_path / "commands.jsonl")
    inbox.path.write_text('{"kind": "kill_switch_on", "at": "2026-', encoding="utf-8")
    inbox.send("kill_switch_on", {"reason": "botón"})
    engine = small_engine()
    assert take_commands(inbox, engine, avail(4)) == ["kill-switch activado"] and engine.kill_switch.active


def test_a_damaged_status_is_like_none_yet(tmp_path: Path) -> None:
    """La app daba error 500 en Inicio, Posiciones y Mercado hasta el siguiente paso del motor."""
    path = tmp_path / "status.json"
    assert read_status(path) is None
    for damaged in ("", "\x00\x00\x00", '{"equity": 97'):
        path.write_text(damaged, encoding="utf-8")
        assert read_status(path) is None
    path.write_text('{"equity": 9730}', encoding="utf-8")
    assert read_status(path) == {"equity": 9730}


def test_leftovers_of_older_versions_are_never_applied(tmp_path: Path) -> None:
    """Las versiones de antes dejaban ``commands.processing`` si se cortaban: una orden de hace días no se aplica."""
    old = tmp_path / "commands.processing"
    old.write_text(
        json.dumps({"kind": "kill_switch_off", "at": "2026-12-16T10:00:00+00:00", "args": {"who": "sebas"}}),
        encoding="utf-8",
    )
    inbox = CommandInbox(tmp_path / "commands.jsonl")
    assert not inbox.pending() and inbox.drain() == []


def test_an_order_sent_while_applying_the_others_goes_in_the_same_step(tmp_path: Path) -> None:
    engine = small_engine()
    inbox = CommandInbox(tmp_path / "commands.jsonl")
    inbox.send("set_capital", {"value": 6_000.0})
    original = engine.set_allocated_capital

    def slow(capital: float, now: datetime) -> None:
        original(capital, now)
        inbox.send("kill_switch_on", {"reason": "justo ahora"})

    engine.set_allocated_capital = slow  # type: ignore[method-assign]
    assert take_commands(inbox, engine, avail(4)) == ["capital asignado 6000", "kill-switch activado"]


def test_apply_commands_on_and_off_leave_the_last_one(tmp_path: Path) -> None:
    engine = small_engine()
    inbox = CommandInbox(tmp_path / "commands.jsonl")
    inbox.send("kill_switch_on", {})
    inbox.send("kill_switch_off", {"who": "sebas"})
    assert apply_commands(engine, inbox.drain(), avail(4)) == ["kill-switch activado", "kill-switch desactivado"]
    assert not engine.kill_switch.active
    assert "kill-switch activado: desde la app" in notes_of(engine)


# --- en la sesión de paper -----------------------------------------------------------------------------------------


def test_the_kill_switch_closes_without_waiting_for_the_download(tmp_path: Path) -> None:
    """Con ~100 valores bajar las velas tarda minutos: el botón de parada no puede esperar a eso."""
    source = FakeSource()
    s, client, _, _ = session(tmp_path, source)
    i = 380
    while not client.placed:
        s.run_once(day(i) + timedelta(hours=3))  # type: ignore[attr-defined]
        i += 1
    client.execute(client.last_ref(), price=CLOSES[i - 1], at=day(i - 1) + timedelta(hours=4))
    result = s.run_once(day(i - 1) + timedelta(hours=5))  # type: ignore[attr-defined]
    assert result.state.positions and len(client.placed) == 1, "posición abierta y nada pendiente"

    s.inbox.send("kill_switch_on", {"reason": "botón"})  # type: ignore[attr-defined]
    downloads = len(source.calls)
    s.run_once(day(i - 1) + timedelta(hours=6))  # type: ignore[attr-defined]
    assert len(source.calls) == downloads, "no descarga nada en el paso del botón"
    assert [o.action.value for o in client.placed[1:]] == ["SELL"], "y en ese mismo paso manda el cierre"
    assert s.engine.kill_switch.active and not s.has_commands()  # type: ignore[attr-defined]
    s.run_once(day(i - 1) + timedelta(hours=7))  # type: ignore[attr-defined]
    assert len(source.calls) > downloads, "en los siguientes vuelve a descargar"


def test_stop_from_the_console_reaches_the_running_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--parar`` desde otra ventana cambiaba el archivo de estado y el motor en marcha lo pisaba en su paso."""
    s, _, _, _ = session(tmp_path, FakeSource())
    now = day(400) + timedelta(hours=3)
    s.run_once(now)  # type: ignore[attr-defined]
    monkeypatch.setattr(
        EngineConfig, "from_config", classmethod(lambda cls: EngineConfig(state_path=tmp_path / "state.json"))
    )
    monkeypatch.setattr(live.LiveConfig, "from_config", classmethod(lambda cls: live_config(tmp_path)))

    def no_ibkr() -> object:
        raise AssertionError("para dejar una orden no hace falta conectarse a IBKR")

    assert live.main(["--parar", "revisar algo"], client_factory=no_ibkr) == 0
    assert "Kill-switch pedido" in capsys.readouterr().out
    assert s.has_commands()  # type: ignore[attr-defined]
    s.run_once(now + timedelta(minutes=5))  # type: ignore[attr-defined]
    assert s.engine.kill_switch.active and s.engine.kill_switch.reason == "revisar algo"  # type: ignore[attr-defined]
    again, _, _, _ = session(tmp_path, FakeSource())
    assert again.engine.kill_switch.active, "sigue activo tras reiniciar"  # type: ignore[attr-defined]

    assert live.main(["--reanudar", "sebas"], client_factory=no_ibkr) == 0
    s.run_once(now + timedelta(minutes=10))  # type: ignore[attr-defined]
    assert not s.engine.kill_switch.active  # type: ignore[attr-defined]
    assert live.main(["--reanudar", "  "], client_factory=no_ibkr) == 2, "hay que decir quién lo pide"


def test_notes_carry_the_mode_of_the_engine(tmp_path: Path) -> None:
    """El diario de dinero real apuntaba sus avisos como «paper»."""
    from data.config import load_data_config
    from data.store import BarStore, MemoryBackend
    from engine.journal import JsonlJournal
    from tests.helpers_execution import FakeIbkrClient, make_settings

    journal = JsonlJournal(tmp_path / "j.jsonl")
    s = live.build_session(
        client=FakeIbkrClient(),
        config=live_config(tmp_path),
        store=BarStore(MemoryBackend()),
        data_config=load_data_config(),
        journal=journal,
        settings=make_settings(tmp_path),
        engine_config=EngineConfig(state_path=tmp_path / "state.json"),
        costs=FakeCosts(),
        capital=10_000.0,
        source_factory=lambda spec, cfg: FakeSource(fail=True),
        mode="live",
    )
    s.run_once(datetime(2024, 3, 4, 15, tzinfo=UTC))
    journal.close()
    rows = [json.loads(line) for line in (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any("datos viejos" in str(r.get("message")) for r in rows)
    assert {r["mode"] for r in rows} == {"live"}
