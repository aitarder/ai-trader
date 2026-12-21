"""Informe diario automático: resultado del día, operaciones y qué filtro frena más las entradas.

Lee el diario del motor (``journal.jsonl``, la fuente de verdad) y, tras el cierre de Nueva York, deja en
``<estado>/informes/informe_diario_AAAA-MM-DD.md``:

- **Resultado:** cuenta al cierre frente al cierre anterior, resultado neto de las operaciones cerradas ese día
  (ganadoras/perdedoras) y costes pagados.
- **Operaciones:** entradas aprobadas por ``risk/`` (con su motivo, en lenguaje llano de ``engine.narrator``) y
  operaciones cerradas con su resultado neto.
- **Qué frenó entradas:** cada entrada descartada (bloqueo de ``risk/``, descarte del director o filtro del motor)
  se clasifica por el filtro que la frenó (:func:`classify`) y se cuenta: veces, valores distintos y un ejemplo.
  Así se ve de un vistazo qué filtro deja al bot sin operaciones.
- **Posiciones abiertas** al cierre.

El día es el de la bolsa de Nueva York (las horas del diario están en UTC). :class:`DailyReportRunner` lo lanza solo
desde el bucle en vivo una vez por día de bolsa a partir de ``after`` (16:20 de Nueva York): si el motor estaba
parado a esa hora, lo hace en cuanto vuelve. Apunta una nota ``informe diario: ...`` en el diario, que la app y los
avisos al móvil (``product_api.notificaciones``) enseñan. Solo lee y explica: nunca cambia nada de la operativa.

Uso a mano: ``python -m engine.daily_report [--diario engine_state/journal.jsonl] [--dia AAAA-MM-DD]``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.config import load_config
from engine.journal import EngineJournal, Note, fill_from_dict, parse_dt
from engine.narrator import explain, read_entries
from engine.trade_ledger import TradeLedger

NY = ZoneInfo("America/New_York")
DEFAULT_AFTER = time(16, 20)  # 20 min tras el cierre de Nueva York: ya están las últimas ejecuciones del día
STATE_NAME = "informe_diario.json"
NOTE_PREFIX = "informe diario: "
DIRECTOR_PREFIX = "descarte del director: "  # nota que deja engine.runner cuando el director descarta una entrada

# (etiqueta, patrón) en orden de prioridad: el primero que casa es el filtro que frenó la entrada. La volatilidad
# va antes que «cantidad 0» porque, cuando las dos aparecen, la cantidad es 0 POR la volatilidad.
_FILTERS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (label, re.compile(pattern, re.IGNORECASE))
    for label, pattern in (
        ("Kill-switch", r"kill-switch"),
        ("Pérdida diaria máxima", r"pérdida diaria"),
        ("Cortos no permitidos", r"cortos no permitidos"),
        ("Posición contraria abierta", r"sentido contrario"),
        ("Tope de posiciones en el mismo sentido", r"posiciones en (largo|corto) \(tope"),
        ("Filtro de tendencia del valor", r"contra su tendencia"),
        ("Filtro de amplitud del mercado", r"el mercado (sube|baja)"),
        ("Volatilidad de la cartera", r"volatilidad de la cartera"),
        ("Racha mala (drawdown)", r"racha mala"),
        ("Tope de exposición", r"exposición (total|por activo)|sin margen de exposición"),
        ("Efectivo libre", r"efectivo libre"),
        ("Cantidad por debajo del mínimo", r"redondeada es 0|mínimo operable"),
        ("Cupo diario de entradas", r"presupuesto diario agotado"),
        ("Beneficio esperado < riesgo exigido", r"veces el riesgo"),
        ("Evitar la apertura", r"apertura"),
        ("Meta-filtro (ML)", r"meta-label"),
        ("Pausa por sentido (stops del día)", r"pausa por sentido"),
        ("Pausa tras un stop en el valor", r"pausa tras el stop"),
        ("Días de resultados", r"resultados el|días de resultados"),
        ("Calendario de eventos", r"calendario"),
    )
)
OTHER = "Otro"
# Notas del motor que son una entrada descartada (el resto de notas no cuentan como descarte).
_NOTE_DISCARDS = re.compile(
    r"^(" + re.escape(DIRECTOR_PREFIX) + r"|pausa tras el stop|pausa por sentido|resultados el|calendario)"
)


def classify(reason: str) -> str:
    """Filtro que frenó una entrada, a partir de su motivo (``Otro`` si no se reconoce)."""
    return classify_reasons([reason])[0]


def classify_reasons(reasons: Sequence[str]) -> tuple[str, str]:
    """``(filtro, motivo que lo dice)`` de una lista de motivos de ``risk/``: gana el filtro de más prioridad."""
    for label, pattern in _FILTERS:
        for reason in reasons:
            if pattern.search(reason):
                return label, reason
    return OTHER, "; ".join(reasons)


def _num(value: float, decimals: int = 2) -> str:
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def _signed(value: float, decimals: int = 2) -> str:
    return ("+" if value >= 0 else "−") + _num(abs(value), decimals)


def _at(entry: Mapping[str, Any]) -> datetime | None:
    try:
        return parse_dt(entry.get("at"))
    except (TypeError, ValueError):
        return None


def ny_day(moment: datetime) -> date:
    """Día de bolsa de Nueva York de un instante (con zona)."""
    return moment.astimezone(NY).date()


def _symbol(entry: Mapping[str, Any]) -> str:
    inst = entry.get("instrument") or entry.get("verdict", {}).get("proposal", {}).get("instrument") or {}
    return str(inst.get("symbol", "")) if isinstance(inst, Mapping) else ""


@dataclass(frozen=True, slots=True)
class Discard:
    """Una entrada descartada: cuándo, en qué valor, por qué filtro y el motivo completo."""

    at: datetime
    symbol: str
    label: str
    reason: str


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    symbol: str
    closed_at: datetime
    net_pnl: float


@dataclass(slots=True)
class DailyReport:
    """Todo lo del día; :meth:`markdown` y :meth:`headline` lo cuentan."""

    day: date
    equity_start: float | None = None
    equity_end: float | None = None
    costs: float = 0.0
    entries: list[str] = field(default_factory=list)  # entradas aprobadas, en lenguaje llano
    exits: list[str] = field(default_factory=list)  # cierres decididos por el motor, en lenguaje llano
    closed: list[ClosedTrade] = field(default_factory=list)
    discards: list[Discard] = field(default_factory=list)
    open_positions: dict[str, float] = field(default_factory=dict)

    @property
    def realized(self) -> float:
        return sum(t.net_pnl for t in self.closed)

    def ranking(self) -> list[tuple[str, int, int, str]]:
        """``(filtro, veces, valores distintos, ejemplo)`` de más a menos frecuente."""
        groups: dict[str, list[Discard]] = {}
        for d in self.discards:
            groups.setdefault(d.label, []).append(d)
        rows = [(label, len(ds), len({d.symbol for d in ds if d.symbol}), ds[-1]) for label, ds in groups.items()]
        rows.sort(key=lambda r: (-r[1], r[0]))
        return [(label, n, k, f"{d.symbol}: {d.reason}" if d.symbol else d.reason) for label, n, k, d in rows]

    def headline(self) -> str:
        """Una línea para el móvil."""
        parts = [f"{self.day:%d-%m}"]
        if self.equity_end is not None:
            text = f"cuenta {_num(self.equity_end, 0)} $"
            if self.equity_start:
                text += f" ({_signed((self.equity_end / self.equity_start - 1) * 100, 1)} %)"
            parts.append(text)
        parts.append(f"{len(self.entries)} entradas, {len(self.closed)} cierres ({_signed(self.realized, 0)} $ netos)")
        ranking = self.ranking()
        if ranking:
            label, n, _, _ = ranking[0]
            parts.append(f"{len(self.discards)} descartes, el que más frena: {label.lower()} ({n})")
        else:
            parts.append("sin descartes")
        return "; ".join(parts) + "."

    def markdown(self) -> str:
        lines = [f"# Informe diario del bot: {self.day.isoformat()} (sesión de Nueva York)", ""]
        lines.append("## Resultado")
        if self.equity_end is not None:
            text = f"- Cuenta al cierre: **{_num(self.equity_end)} $**"
            if self.equity_start:
                diff = self.equity_end - self.equity_start
                text += f" ({_signed(diff)} $, {_signed((self.equity_end / self.equity_start - 1) * 100)} % en el día)"
            lines.append(text + ".")
        else:
            lines.append("- Sin fotos de la cuenta ese día (motor parado o mercado cerrado).")
        wins = sum(1 for t in self.closed if t.net_pnl > 0)
        lines.append(
            f"- Operaciones cerradas: {len(self.closed)} ({wins} ganadoras, {len(self.closed) - wins} perdedoras), "
            f"resultado neto {_signed(self.realized)} $."
        )
        lines.append(f"- Costes pagados (comisión, spread, slippage): {_num(self.costs)} $.")
        lines.append("")
        lines.append(f"## Operaciones ({len(self.entries)} entradas, {len(self.exits)} cierres decididos)")
        lines += [f"- {t}" for t in self.entries + self.exits] or ["- Ninguna."]
        if self.closed:
            lines.append("")
            lines.append("Cerradas hoy (neto de costes):")
            lines += [
                f"- {t.symbol} a las {t.closed_at.astimezone(NY):%H:%M} NY: {_signed(t.net_pnl)} $" for t in self.closed
            ]
        lines.append("")
        ranking = self.ranking()
        lines.append(f"## Qué frenó entradas ({len(self.discards)} descartes)")
        if ranking:
            label, n, _, _ = ranking[0]
            share = n / len(self.discards)
            lines.append(f"El que más frena: **{label}** ({n} veces, {_num(share * 100, 0)} % de los descartes).")
            lines.append("")
            lines.append("| Filtro | Veces | Valores | Último ejemplo |")
            lines.append("| --- | ---: | ---: | --- |")
            for label, n, k, example in ranking:
                lines.append(f"| {label} | {n} | {k} | {example[:160].replace('|', '/')} |")
        else:
            lines.append("Ninguna entrada descartada.")
        lines.append("")
        lines.append("## Posiciones abiertas al cierre")
        if self.open_positions:
            lines += [
                f"- {s}: {_num(q, 0)} ({'largo' if q > 0 else 'corto'})" for s, q in sorted(self.open_positions.items())
            ]
        else:
            lines.append("- Ninguna.")
        return "\n".join(lines).rstrip() + "\n"


def build_report(entries: Sequence[Mapping[str, Any]], day: date) -> DailyReport:
    """Informe del día de bolsa ``day`` (Nueva York) a partir de TODAS las líneas del diario (en orden)."""
    report = DailyReport(day)
    ledgers: dict[str, TradeLedger] = {}
    positions: dict[str, float] = {}
    for entry in entries:
        at = _at(entry)
        if at is None:
            continue
        d = ny_day(at)
        if d > day:
            continue
        kind = entry.get("type")
        if kind == "equity":
            value = float(entry.get("equity") or 0.0)
            if d < day:
                report.equity_start = value
            else:
                if report.equity_start is None:
                    report.equity_start = value
                report.equity_end = value
        elif kind == "fill":
            fill = fill_from_dict(dict(entry))
            sym = fill.instrument.symbol
            positions[sym] = positions.get(sym, 0.0) + fill.quantity
            if abs(positions[sym]) < 1e-9:
                positions.pop(sym)
            done = ledgers.setdefault(sym, TradeLedger()).on_fill(fill)
            if d == day:
                report.costs += fill.costs
                report.closed += [ClosedTrade(sym, o.closed_at, o.net_pnl) for o in done]
        elif d == day and kind == "decision":
            _add_decision(report, entry, at)
        elif d == day and kind == "note":
            message = str(entry.get("message", ""))
            if _NOTE_DISCARDS.match(message):
                reason = message.removeprefix(DIRECTOR_PREFIX)
                # En las notas del motor el motivo de la propuesta va entre paréntesis al final: no clasifica.
                head = reason if message.startswith(DIRECTOR_PREFIX) else reason.split(" (")[0]
                report.discards.append(Discard(at, _symbol(entry), classify(head), head))
    report.open_positions = positions
    return report


def _add_decision(report: DailyReport, entry: Mapping[str, Any], at: datetime) -> None:
    verdict = entry.get("verdict") or {}
    proposal = verdict.get("proposal") or {}
    flat = proposal.get("direction") == "flat"
    text = explain(entry) or ""
    if verdict.get("decision") == "block":
        if flat:
            return  # «nada que cerrar» no es una entrada descartada
        reasons = [str(r) for r in verdict.get("reasons") or []] or [str(proposal.get("reason", ""))]
        label, reason = classify_reasons(reasons)
        report.discards.append(Discard(at, _symbol(entry), label, reason))
    elif flat:
        report.exits.append(text)
    else:
        report.entries.append(text)


def target_day(now: datetime, after: time = DEFAULT_AFTER) -> date:
    """Último día de bolsa (lunes a viernes) cuyo informe ya toca a la hora ``now``."""
    local = now.astimezone(NY)
    day = local.date() if local.time() >= after else local.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def write_report(journal_path: Path, day: date, out_dir: Path) -> tuple[Path, DailyReport]:
    """Lee el diario, escribe ``informe_diario_<día>.md`` (y ``ultimo_informe_diario.md``) y lo devuelve."""
    entries, _ = read_entries(journal_path)
    report = build_report(entries, day)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"informe_diario_{day.isoformat()}.md"
    text = report.markdown()
    for target in (path, out_dir / "ultimo_informe_diario.md"):
        tmp = target.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    return path, report


@dataclass(slots=True)
class DailyReportRunner:
    """Lanza el informe diario desde el bucle en vivo, una vez por día de bolsa (también con el mercado cerrado)."""

    journal_path: Path
    out_dir: Path
    journal: EngineJournal
    mode: str
    after: time = DEFAULT_AFTER
    last_day: date | None = None

    def __post_init__(self) -> None:
        state = self.out_dir / STATE_NAME
        if self.last_day is None and state.exists():
            try:
                self.last_day = date.fromisoformat(str(json.loads(state.read_text(encoding="utf-8"))["last_day"]))
            except (ValueError, KeyError, OSError, TypeError):
                self.last_day = None  # ilegible: como mucho se repite un informe

    def tick(self, now: datetime) -> Path | None:
        """Si toca, escribe el informe y lo apunta en el diario. Devuelve su ruta, o ``None``. Nunca lanza."""
        day = target_day(now, self.after)
        if self.last_day is not None and day <= self.last_day:
            return None
        try:
            path, report = write_report(self.journal_path, day, self.out_dir)
            self.last_day = day
            (self.out_dir / STATE_NAME).write_text(json.dumps({"last_day": day.isoformat()}), encoding="utf-8")
            self.journal.record_note(Note(now, f"{NOTE_PREFIX}{report.headline()} ({path.name})"), self.mode)
            return path
        except Exception as exc:  # noqa: BLE001 - un informe nunca debe parar el motor
            self.last_day = day  # no reintentar cada 5 minutos; mañana toca otro
            self.journal.record_note(Note(now, f"informe diario no generado: {type(exc).__name__}: {exc}"), self.mode)
            return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Informe diario del bot (resultado, operaciones y filtros)")
    parser.add_argument("--diario", type=Path, default=None, help="journal.jsonl (por defecto, el de config/engine)")
    parser.add_argument("--dia", help="día de bolsa (AAAA-MM-DD, Nueva York); por defecto, el último cerrado")
    parser.add_argument("--salida", type=Path, default=None, help="carpeta (por defecto, informes/ junto al diario)")
    args = parser.parse_args(argv)
    journal = args.diario or Path(str(load_config("engine").get("journal_path") or "engine_state/journal.jsonl"))
    day = date.fromisoformat(args.dia) if args.dia else target_day(datetime.now(NY))
    path, report = write_report(journal, day, args.salida or journal.parent / "informes")
    print(report.markdown())
    print(f"Informe: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
