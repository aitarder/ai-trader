"""Canal entre el motor en marcha (``engine.live``) y la API local (S6), por archivos en ``engine_state/``.

- **Estado** (``status.json``): el motor escribe una foto tras cada paso (cuenta, posiciones, kill-switch, órdenes
  pendientes, stops). La API solo la lee.
- **Órdenes de control** (``commands.jsonl``): la API añade una línea por orden (kill-switch, reanudar, capital); el
  motor las recoge cada pocos segundos, las aplica con los mismos métodos de ``Engine`` y las vacía. Así la API no
  toca el estado del motor directamente (dos procesos escribiendo el mismo archivo se pisarían) y una orden no se
  pierde aunque el motor esté parado (se aplica al arrancar) ni aunque se corte a mitad de recogerlas: no se borran
  hasta que están aplicadas (:meth:`CommandInbox.done`).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.files import read_lines, remove_file, replace_file, write_text
from engine.journal import Note
from engine.runner import Engine, StepResult

COMMANDS = ("kill_switch_on", "kill_switch_off", "set_capital")
KILL_SWITCH_DONE = "kill-switch activado"


def status_snapshot(engine: Engine, result: StepResult) -> dict[str, Any]:
    """Foto del motor tras un paso, en JSON (para la API y la app)."""
    s = result.state
    frame_of = getattr(engine.journal, "frame_of", None)
    return {
        "as_of": result.now.isoformat(),
        "mode": engine.mode,
        "equity": s.equity,
        "cash": s.cash,
        "allocated_capital": engine.allocated_capital,
        "peak_equity": s.peak_equity,
        "day_start_equity": s.day_start_equity,
        "drawdown": s.drawdown,
        "daily_pnl": s.equity - s.day_start_equity,
        "kill_switch": {"active": engine.kill_switch.active, "reason": engine.kill_switch.reason},
        "positions": [
            {
                "symbol": p.instrument.symbol,
                "asset_class": p.instrument.asset_class.value,
                "quantity": p.quantity,
                "avg_price": p.avg_price,
                "last_price": p.last_price,
                "stop": (engine.stops[p.instrument].level(p.avg_price) if p.instrument in engine.stops else None),
                # «fixed» o «trailing» (sigue al precio y nunca va hacia atrás); None = el motor no le conoce stop.
                "stop_kind": (engine.stops[p.instrument].kind.value if p.instrument in engine.stops else None),
                # velas con las que opera el activo («15m», «1h»...); None = el diario no las apunta.
                "velas": frame_of(p.instrument) if frame_of else None,
            }
            for p in s.positions
        ],
        "pending_orders": [
            {"symbol": i.symbol, "direction": o.direction.value, "submitted_at": o.submitted_at.isoformat()}
            for i, o in engine.pending.items()
        ],
        "last_step": {"fills": len(result.fills), "decisions": len(result.decisions)},
    }


def write_status(path: Path, engine: Engine, result: StepResult) -> None:
    """Foto para la app. Si Windows no deja reemplazarla ni tras los reintentos, se avisa y el paso sigue: la foto
    solo la lee la app y la siguiente llega en el próximo paso (antes el error cortaba el final del paso)."""
    try:
        write_text(path, json.dumps(status_snapshot(engine, result), indent=2))
    except OSError as exc:
        print(f"AVISO: no se pudo actualizar {path.name} (lo tiene abierto otro programa): {exc}", file=sys.stderr)


def read_status(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


@dataclass(frozen=True, slots=True)
class Command:
    kind: str
    at: datetime
    args: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.kind not in COMMANDS:
            raise ValueError(f"orden desconocida: {self.kind}")


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


class CommandInbox:
    """Buzón de órdenes en JSON Lines. ``send`` lo usa la API; ``drain`` y ``done``, el motor."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._taken = path.with_suffix(".aplicando")  # las recogidas, hasta que ``done`` las da por aplicadas

    def pending(self) -> bool:
        """¿Hay órdenes sin aplicar? (También las recogidas por un motor que se cortó antes de aplicarlas.)"""
        return any(_size(p) > 0 for p in (self.path, self._taken))

    def waiting(self) -> int:
        """Cuántas órdenes esperan a que el motor las aplique (lo enseña la app)."""
        count = 0
        for path in (self._taken, self.path):
            with contextlib.suppress(OSError):  # no existe, o el motor la está recogiendo ahora mismo
                count += sum(1 for line in read_lines(path) if line.strip())
        return count

    def send(self, kind: str, args: Mapping[str, Any], at: datetime | None = None) -> Command:
        cmd = Command(kind, at or datetime.now(UTC), dict(args))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"kind": cmd.kind, "at": cmd.at.isoformat(), "args": dict(cmd.args)}) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return cmd

    def drain(self) -> list[Command]:
        """Recoge las órdenes (renombrando el archivo: una que llegue a la vez va al siguiente).

        Siguen guardadas hasta :meth:`done`: si el motor se corta antes de aplicarlas (la app se actualiza, se va la
        luz), el siguiente las vuelve a recoger. Antes se borraban al leerlas y un kill-switch podía perderse.
        """
        if not self._taken.exists():
            if not self.path.exists():
                return []
            replace_file(self.path, self._taken)
        commands: list[Command] = []
        for line in read_lines(self._taken):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                commands.append(Command(str(raw["kind"]), datetime.fromisoformat(raw["at"]), dict(raw.get("args", {}))))
            except (ValueError, KeyError, TypeError):
                continue  # línea cortada o inválida: se ignora (la API ya validó lo que escribe)
        return commands

    def done(self) -> None:
        """Las órdenes de la última recogida ya están aplicadas (o rechazadas, y apuntado en el diario): se borran."""
        remove_file(self._taken)


def apply_commands(engine: Engine, commands: list[Command], now: datetime) -> list[str]:
    """Aplica las órdenes con los métodos del motor (quedan en el diario). Devuelve qué se hizo.

    Una orden que el motor no acepta (p. ej. un capital no válido) se apunta en el diario y se sigue con las demás:
    detrás puede venir un kill-switch.
    """
    done: list[str] = []
    for cmd in commands:
        try:
            if cmd.kind == "kill_switch_on":
                engine.activate_kill_switch(str(cmd.args.get("reason") or "desde la app"), now)
                done.append(KILL_SWITCH_DONE)
            elif cmd.kind == "kill_switch_off":
                engine.deactivate_kill_switch(now, str(cmd.args.get("who") or ""))
                done.append("kill-switch desactivado")
            elif cmd.kind == "set_capital":
                engine.set_allocated_capital(float(cmd.args["value"]), now)
                done.append(f"capital asignado {float(cmd.args['value']):g}")
        except (ValueError, KeyError, TypeError) as exc:
            engine.journal.record_note(Note(now, f"orden de la app no aplicada ({cmd.kind}): {exc}"), engine.mode)
    return done


def take_commands(inbox: CommandInbox, engine: Engine, now: datetime) -> list[str]:
    """Recoge las órdenes pendientes, las aplica y las da por hechas (también las que llegaron mientras tanto)."""
    done: list[str] = []
    while inbox.pending():
        done += apply_commands(engine, inbox.drain(), now)
        inbox.done()
    return done
