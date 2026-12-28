"""Diario de decisiones del motor: qué se decidió, por qué, qué se ejecutó y cómo iba la cuenta.

Formato: JSON Lines (una línea JSON por entrada, solo de añadir). Se puede consultar con DuckDB sin convertir nada:
``duckdb -c "select * from read_json_auto('engine_state/journal.jsonl') where type = 'decision'"``.

Tipos de entrada (campo ``type``):
- ``decision``: un ``DecisionRecord`` completo (propuesta, señales, veredicto de riesgo con motivos y ``checks``).
- ``fill``: una ejecución (``Fill``) con su coste.
- ``equity``: foto de la cuenta al empezar un paso (para la curva de equity y el informe de ``validation/``).
- ``note``: aviso del motor (orden caducada, stop sin datos, cambio de capital o de kill-switch...).

Decisiones y ejecuciones llevan además ``velas`` (``15m``, ``30m``, ``1h``, ``1d``): con qué velas operaba el activo en
ese momento. Es opcional (los diarios antiguos y los backtests no lo tienen) y se lee con ``MemoryJournal.frame_at``.

Cumple ``core.interfaces.Journal`` (``record``) y añade ``record_fill``, ``record_equity`` y ``record_note``.
"""

from __future__ import annotations

import json
import os
import threading
import time
from bisect import bisect_right, insort
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import IO, Any, Protocol

from core.contracts import (
    AssetClass,
    DecisionRecord,
    Direction,
    Fill,
    Horizon,
    Instrument,
    PortfolioState,
    RiskDecision,
    RiskVerdict,
    Signal,
    StopKind,
    TradeProposal,
)
from core.files import read_lines

# ---------------------------------------------------------------------------------------------- serialización


def _dt(value: datetime) -> str:
    return value.isoformat()


def parse_dt(value: Any) -> datetime:
    """Fecha ISO con zona horaria (una sin zona revienta luego al compararla con ``now``: se rechaza al leer)."""
    if not isinstance(value, str):
        raise ValueError(f"fecha no válida en el diario: {value!r}")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"fecha sin zona horaria en el diario: {value!r}")
    return parsed


def instrument_to_dict(instrument: Instrument) -> dict[str, Any]:
    return {
        "symbol": instrument.symbol,
        "asset_class": instrument.asset_class.value,
        "currency": instrument.currency,
        "exchange": instrument.exchange,
    }


def instrument_from_dict(data: dict[str, Any]) -> Instrument:
    return Instrument(str(data["symbol"]), AssetClass(data["asset_class"]), str(data["currency"]), data["exchange"])


def signal_to_dict(signal: Signal) -> dict[str, Any]:
    return {
        "strategy_id": signal.strategy_id,
        "instrument": instrument_to_dict(signal.instrument),
        "generated_at": _dt(signal.generated_at),
        "direction": signal.direction.value,
        "strength": signal.strength,
        "confidence": signal.confidence,
        "horizon": signal.horizon.value,
        "reason": signal.reason,
        **({"suggested_stop": signal.suggested_stop} if signal.suggested_stop is not None else {}),
    }


def signal_from_dict(data: dict[str, Any]) -> Signal:
    return Signal(
        strategy_id=str(data["strategy_id"]),
        instrument=instrument_from_dict(data["instrument"]),
        generated_at=parse_dt(data["generated_at"]),
        direction=Direction(data["direction"]),
        strength=float(data["strength"]),
        confidence=float(data["confidence"]),
        horizon=Horizon(data["horizon"]),
        reason=str(data["reason"]),
        suggested_stop=float(data["suggested_stop"]) if data.get("suggested_stop") is not None else None,
    )


def proposal_to_dict(proposal: TradeProposal) -> dict[str, Any]:
    return {
        "instrument": instrument_to_dict(proposal.instrument),
        "created_at": _dt(proposal.created_at),
        "direction": proposal.direction.value,
        "probability": proposal.probability,
        "proposed_fraction": proposal.proposed_fraction,
        "stop_distance": proposal.stop_distance,
        "contributing_signals": [signal_to_dict(s) for s in proposal.contributing_signals],
        "reason": proposal.reason,
        "stop_kind": proposal.stop_kind.value,
    }


def proposal_from_dict(data: dict[str, Any]) -> TradeProposal:
    return TradeProposal(
        instrument=instrument_from_dict(data["instrument"]),
        created_at=parse_dt(data["created_at"]),
        direction=Direction(data["direction"]),
        probability=float(data["probability"]),
        proposed_fraction=float(data["proposed_fraction"]),
        stop_distance=float(data["stop_distance"]),
        contributing_signals=tuple(signal_from_dict(s) for s in data["contributing_signals"]),
        reason=str(data["reason"]),
        stop_kind=StopKind(data.get("stop_kind", StopKind.FIXED.value)),
    )


def verdict_to_dict(verdict: RiskVerdict) -> dict[str, Any]:
    return {
        "proposal": proposal_to_dict(verdict.proposal),
        "decision": verdict.decision.value,
        "approved_quantity": verdict.approved_quantity,
        "reasons": list(verdict.reasons),
        "estimated_costs": verdict.estimated_costs,
        "checks": dict(verdict.checks),
    }


def verdict_from_dict(data: dict[str, Any]) -> RiskVerdict:
    return RiskVerdict(
        proposal=proposal_from_dict(data["proposal"]),
        decision=RiskDecision(data["decision"]),
        approved_quantity=float(data["approved_quantity"]),
        reasons=tuple(str(r) for r in data["reasons"]),
        estimated_costs=float(data["estimated_costs"]),
        checks={str(k): bool(v) for k, v in data["checks"].items()},
    )


def decision_to_dict(record: DecisionRecord) -> dict[str, Any]:
    return {
        "decided_at": _dt(record.decided_at),
        "verdict": verdict_to_dict(record.verdict),
        "mode": record.mode,
        "notes": record.notes,
    }


def decision_from_dict(data: dict[str, Any]) -> DecisionRecord:
    return DecisionRecord(
        decided_at=parse_dt(data["decided_at"]),
        verdict=verdict_from_dict(data["verdict"]),
        mode=str(data["mode"]),
        notes=str(data["notes"]),
    )


def fill_to_dict(fill: Fill) -> dict[str, Any]:
    return {
        "instrument": instrument_to_dict(fill.instrument),
        "filled_at": _dt(fill.filled_at),
        "quantity": fill.quantity,
        "price": fill.price,
        "costs": fill.costs,
    }


def fill_from_dict(data: dict[str, Any]) -> Fill:
    return Fill(
        instrument=instrument_from_dict(data["instrument"]),
        filled_at=parse_dt(data["filled_at"]),
        quantity=float(data["quantity"]),
        price=float(data["price"]),
        costs=float(data["costs"]),
    )


# ---------------------------------------------------------------------------------------------- diarios


@dataclass(frozen=True, slots=True)
class EquityPoint:
    """Foto de la cuenta en un paso del motor."""

    at: datetime
    equity: float
    cash: float
    allocated_capital: float
    drawdown: float
    kill_switch_active: bool

    @classmethod
    def from_state(cls, state: PortfolioState) -> EquityPoint:
        return cls(
            at=state.as_of,
            equity=state.equity,
            cash=state.cash,
            allocated_capital=state.allocated_capital,
            drawdown=state.drawdown,
            kill_switch_active=state.kill_switch_active,
        )


@dataclass(frozen=True, slots=True)
class Note:
    """Aviso del motor que no es una decisión ni una ejecución."""

    at: datetime
    message: str
    instrument: Instrument | None = None
    # Split de una posición: (cantidad nueva / anterior, cuándo se vio). Las ejecuciones del activo anteriores a la nota
    # se leen ya en las acciones nuevas (``_restate``): sin eso, comprar 10 y vender 40 no cuadraría.
    split: tuple[float, datetime] | None = None


class EngineJournal(Protocol):
    """Lo que el motor necesita de un diario (``core.interfaces.Journal`` + ejecuciones, equity y avisos)."""

    def record(self, record: DecisionRecord) -> None: ...

    def record_fill(self, fill: Fill, mode: str) -> None: ...

    def record_equity(self, point: EquityPoint, mode: str) -> None: ...

    def record_note(self, note: Note, mode: str) -> None: ...


@dataclass
class MemoryJournal:
    """Diario en memoria (backtests y tests). Guarda los objetos tal cual."""

    decisions: list[DecisionRecord] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    equity: list[EquityPoint] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    frames: dict[str, list[tuple[datetime, str]]] = field(default_factory=dict)  # símbolo → (momento, velas)

    def frame_at(self, instrument: Instrument, at: datetime) -> str | None:
        """Velas (``15m``, ``1h``...) apuntadas para el activo en ``at`` o lo último antes; ``None`` si no consta."""
        noted = self.frames.get(instrument.symbol, [])
        i = bisect_right(noted, at, key=lambda x: x[0])
        return noted[i - 1][1] if i else None

    def note_frame(self, instrument: Instrument, at: datetime, frame: object) -> None:
        """Apunta las velas de una entrada del diario (sin ellas, nada). Siempre en orden de fecha."""
        if frame:
            insort(self.frames.setdefault(instrument.symbol, []), (at, str(frame)))

    def record(self, record: DecisionRecord) -> None:
        self.decisions.append(record)

    def record_fill(self, fill: Fill, mode: str) -> None:
        self.fills.append(fill)

    def record_equity(self, point: EquityPoint, mode: str) -> None:
        self.equity.append(point)

    def record_note(self, note: Note, mode: str) -> None:
        self.notes.append(note)


class JsonlJournal:
    """Diario en disco, una línea JSON por entrada.

    ``durable=True`` (paper/live): cada línea se escribe y se fuerza a disco (``fsync``); si el proceso se corta,
    como mucho se pierde la última línea. ``durable=False`` (backtest): archivo abierto con búfer, más rápido;
    hay que llamar a ``close`` al terminar.
    """

    def __init__(
        self, path: Path, *, durable: bool = True, frame_of: Callable[[Instrument], str | None] | None = None
    ) -> None:
        self.path = path
        self.frame_of = frame_of  # velas con las que opera cada activo (None = no se apuntan)
        self.durable = durable
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh: IO[str] | None = None
        self._drop_cut_tail()

    def _drop_cut_tail(self) -> None:
        """Si un corte dejó la última línea a medias, se quita antes de añadir nada: si no, la siguiente entrada
        se pegaría a ella y se perdería (o dejaría una línea corrupta en medio que impide leer el diario)."""
        if not self.path.exists():
            return
        with self.path.open("rb+") as fh:
            size = fh.seek(0, os.SEEK_END)
            if size == 0:
                return
            fh.seek(size - 1)
            if fh.read(1) == b"\n":
                return
            fh.seek(0)
            data = fh.read()
            fh.truncate(data.rfind(b"\n") + 1)
            fh.flush()
            os.fsync(fh.fileno())

    def _append(self, entry: dict[str, Any]) -> None:
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True)
        if self.durable:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            return
        if self._fh is None:
            self._fh = self.path.open("a", encoding="utf-8")
        self._fh.write(line + "\n")

    def _frame(self, instrument: Instrument) -> dict[str, str]:
        frame = self.frame_of(instrument) if self.frame_of is not None else None
        return {"velas": frame} if frame else {}

    def close(self) -> None:
        """Vacía y cierra el archivo (solo hace falta con ``durable=False``, p. ej. en backtests)."""
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def record(self, record: DecisionRecord) -> None:
        self._append(
            {
                "type": "decision",
                "mode": record.mode,
                "at": _dt(record.decided_at),
                **decision_to_dict(record),
                **self._frame(record.verdict.proposal.instrument),
            }
        )

    def record_fill(self, fill: Fill, mode: str) -> None:
        self._append(
            {
                "type": "fill",
                "mode": mode,
                "at": _dt(fill.filled_at),
                **fill_to_dict(fill),
                **self._frame(fill.instrument),
            }
        )

    def record_equity(self, point: EquityPoint, mode: str) -> None:
        self._append(
            {
                "type": "equity",
                "mode": mode,
                "at": _dt(point.at),
                "equity": point.equity,
                "cash": point.cash,
                "allocated_capital": point.allocated_capital,
                "drawdown": point.drawdown,
                "kill_switch_active": point.kill_switch_active,
            }
        )

    def record_note(self, note: Note, mode: str) -> None:
        entry: dict[str, Any] = {
            "type": "note",
            "mode": mode,
            "at": _dt(note.at),
            "message": note.message,
            "instrument": instrument_to_dict(note.instrument) if note.instrument else None,
        }
        if note.split is not None:
            entry["split"] = {"ratio": note.split[0], "at": _dt(note.split[1])}
        self._append(entry)


def split_of(entry: Mapping[str, Any]) -> tuple[float, datetime] | None:
    """El split de una nota del diario ya descodificada (ver ``Note.split``)."""
    raw = entry.get("split")
    return (float(raw["ratio"]), parse_dt(raw["at"])) if isinstance(raw, dict) else None


def _restate(journal: MemoryJournal, note: Note) -> None:
    """Pasa las ejecuciones de antes de un split a las acciones nuevas. Una nota repetida (el motor cayó justo tras
    escribirla y la ha vuelto a escribir) no cuenta dos veces."""
    if note.split is None or any(n.split == note.split and n.instrument == note.instrument for n in journal.notes):
        return
    ratio = note.split[0]
    for i, fill in enumerate(journal.fills):
        if fill.instrument == note.instrument:
            journal.fills[i] = replace(fill, quantity=fill.quantity * ratio, price=fill.price / ratio)


def _add_entry(out: MemoryJournal, entry: dict[str, Any]) -> None:
    """Añade a ``out`` una línea del diario ya descodificada."""
    kind = entry.get("type")
    if kind == "decision":
        decision = decision_from_dict(entry)
        out.decisions.append(decision)
        out.note_frame(decision.verdict.proposal.instrument, decision.decided_at, entry.get("velas"))
    elif kind == "fill":
        fill = fill_from_dict(entry)
        out.fills.append(fill)
        out.note_frame(fill.instrument, fill.filled_at, entry.get("velas"))
    elif kind == "equity":
        out.equity.append(
            EquityPoint(
                at=parse_dt(entry["at"]),
                equity=float(entry["equity"]),
                cash=float(entry["cash"]),
                allocated_capital=float(entry["allocated_capital"]),
                drawdown=float(entry["drawdown"]),
                kill_switch_active=bool(entry["kill_switch_active"]),
            )
        )
    elif kind == "note":
        raw = entry.get("instrument")
        note = Note(
            parse_dt(entry["at"]),
            str(entry["message"]),
            instrument_from_dict(raw) if raw else None,
            split_of(entry),
        )
        _restate(out, note)
        out.notes.append(note)
    else:
        raise ValueError(f"tipo de entrada desconocido en el diario: {kind!r}")


def read_journal(path: Path) -> MemoryJournal:
    """Lee un diario JSONL y lo devuelve como objetos (para la API, la app y los tests).

    Una última línea cortada (proceso interrumpido a mitad de escritura) se ignora; cualquier otra línea
    corrupta es un error.
    """
    out = MemoryJournal()
    if not path.exists():
        return out
    lines = read_lines(path)
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            entry: dict[str, Any] = json.loads(line)
        except json.JSONDecodeError:
            if i == len(lines) - 1:
                break
            raise
        _add_entry(out, entry)
    return out


@dataclass(slots=True)
class _Followed:
    """Hasta dónde se ha leído un diario que sigue creciendo."""

    file_id: tuple[int, int]  # para notar que ya es otro archivo
    offset: int = 0  # bytes leídos; siempre justo después de un salto de línea
    tail: bytes = b""  # últimos bytes leídos, para notar que lo han reescrito
    journal: MemoryJournal = field(default_factory=MemoryJournal)
    used: float = 0.0


class JournalReader:
    """Como :func:`read_journal`, sin volver a leer lo ya leído: para la app, que consulta el diario sin parar.

    El diario solo crece, y leerlo entero cuesta más cada semana: con 3 meses (28 MB) cada consulta tardaba segundos
    en la Surface y ocupaba cientos de MB, y la app espera 8 s como mucho antes de decir que no hay conexión. Aquí se
    guarda lo leído y cada consulta lee solo las líneas nuevas. Si el archivo es otro, se ha acortado o lo han
    reescrito, se lee de cero.

    Recuerda ``max_files`` diarios (el del motor y, p. ej., el de un backtest que se esté mirando) y suelta los que no
    se consultan en ``keep_s`` segundos. Se puede usar desde varios hilos; devuelve copias.
    """

    _TAIL = 256

    def __init__(
        self, *, max_files: int = 2, keep_s: float = 600.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._max_files = max_files
        self._keep_s = keep_s
        self._clock = clock
        self._followed: dict[Path, _Followed] = {}
        self._lock = threading.Lock()

    def read(self, path: Path) -> MemoryJournal:
        with self._lock:
            now = self._clock()
            self._followed = {p: f for p, f in self._followed.items() if now - f.used <= self._keep_s}
            try:
                fh = path.open("rb")
            except FileNotFoundError:
                self._followed.pop(path, None)
                return MemoryJournal()
            with fh:
                known = self._resume(path, fh)
                unfinished = self._read_new(known, fh)
            known.used = now
            self._followed.pop(path, None)
            self._followed[path] = known  # el último consultado, al final
            while len(self._followed) > self._max_files:
                del self._followed[next(iter(self._followed))]
            j = known.journal
            out = MemoryJournal(
                list(j.decisions),
                list(j.fills),
                list(j.equity),
                list(j.notes),
                {symbol: list(noted) for symbol, noted in j.frames.items()},
            )
        if unfinished is not None:
            _add_entry(out, unfinished)
        return out

    def _resume(self, path: Path, fh: IO[bytes]) -> _Followed:
        """Lo ya leído de ``path`` si sigue siendo el mismo archivo con más líneas; si no, desde el principio."""
        stat = os.fstat(fh.fileno())
        file_id = (stat.st_dev, stat.st_ino)
        known = self._followed.get(path)
        if known is not None and known.file_id == file_id and stat.st_size >= known.offset:
            fh.seek(known.offset - len(known.tail))
            if fh.read(len(known.tail)) == known.tail:
                return known
        fh.seek(0)
        return _Followed(file_id)

    def _read_new(self, known: _Followed, fh: IO[bytes]) -> dict[str, Any] | None:
        """Suma a ``known`` las líneas nuevas terminadas. Devuelve la última si aún no tiene salto pero ya se entiende.

        Si una línea está dañada no se apunta nada de lo leído ahora: la próxima consulta vuelve a dar el error.
        """
        new = MemoryJournal()
        offset, tail = known.offset, known.tail
        unfinished: dict[str, Any] | None = None
        for raw in fh:
            text = raw.decode("utf-8", errors="replace")
            try:
                entry: dict[str, Any] | None = json.loads(text) if text.strip() else None
            except json.JSONDecodeError:
                if fh.read(1):
                    raise
                break  # la última, a medio escribir
            if not raw.endswith(b"\n"):
                unfinished = entry
                break
            if entry is not None:
                _add_entry(new, entry)
            offset += len(raw)
            tail = (tail + raw)[-self._TAIL :]
        known.offset, known.tail = offset, tail
        for note in new.notes:
            _restate(known.journal, note)
            known.journal.notes.append(note)
        known.journal.decisions += new.decisions
        known.journal.fills += new.fills
        known.journal.equity += new.equity
        for symbol, noted in new.frames.items():
            for item in noted:
                insort(known.journal.frames.setdefault(symbol, []), item)
        return unfinished
