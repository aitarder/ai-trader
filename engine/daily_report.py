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

Para el móvil, :meth:`DailyReport.phone_text` lo resume en pocas líneas: lo ganado o perdido en el día y, por cada
operación cerrada, su resultado neto, por qué entró (votos y Monte Carlo) y por qué salió (stop, salida parcial o
cierre del motor); y por qué entró cada operación abierta hoy. Va en la nota del diario (líneas tras la primera) y
llega como aviso «Resumen del día» a la hora del informe (~22:20 en Canarias; ~21:20 sin velas de 1 día).

El día es el de la bolsa de Nueva York (las horas del diario están en UTC). :class:`DailyReportRunner` lo lanza solo
desde el bucle en vivo una vez por día de bolsa a partir de ``after`` (17:20 de Nueva York si algún valor va con velas
de 1 día, que se deciden a las 17:00; si no, 16:20): si el motor estaba parado a esa hora, lo hace en cuanto vuelve.
Apunta una nota ``informe diario: ...`` en el diario, que la app y los avisos al móvil (``product_api.notificaciones``)
enseñan. Solo lee y explica: nunca cambia nada de la operativa.

Uso a mano: ``python -m engine.daily_report [--diario engine_state/journal.jsonl] [--dia AAAA-MM-DD]``.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.config import load_config
from core.files import utf8_output, write_text
from core.market_calendar import UsMarketCalendar
from engine.journal import EngineJournal, Note, fill_from_dict, instrument_from_dict, parse_dt, split_of
from engine.narrator import count, explain, read_entries, short_why
from engine.trade_ledger import TradeLedger

NY = ZoneInfo("America/New_York")
DEFAULT_AFTER = time(16, 20)  # 20 min tras el cierre de Nueva York: ya están las últimas ejecuciones del día
AFTER_DAILY_BARS = time(17, 20)  # con velas de 1 día se decide a las 17:00: antes, el informe se quedaba sin ellas
STATE_NAME = "informe_diario.json"
NOTE_PREFIX = "informe diario: "
PHONE_LIMIT = 3000  # letras del resumen para el móvil (ntfy admite 4 KB por aviso)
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
        ("Efectivo libre", r"efectivo libre|poder de compra"),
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
    side: str = ""  # «largo» o «corto»
    opened_because: str = ""  # por qué entró (votos y Monte Carlo)
    closed_because: str = ""  # por qué salió (stop, salida parcial, cierre del motor)


@dataclass(slots=True)
class _Trail:
    """Lo que se sabe de la operación abierta en un valor para explicarla al cerrarse."""

    side: str = ""
    why_in: str = ""
    exits: list[str] = field(default_factory=list)


STOP_EXIT = "saltó el stop"


@dataclass(slots=True)
class DailyReport:
    """Todo lo del día; :meth:`markdown` y :meth:`headline` lo cuentan."""

    day: date
    equity_start: float | None = None
    equity_end: float | None = None
    costs: float = 0.0
    entries: list[str] = field(default_factory=list)  # entradas aprobadas, en lenguaje llano
    queued: list[str] = field(default_factory=list)  # las decididas tras el cierre: entran en la próxima apertura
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
        entries, closed = count(len(self.entries), "entrada", "entradas"), count(len(self.closed), "cierre", "cierres")
        parts.append(f"{entries}, {closed} ({_signed(self.realized, 0)} $ netos)")
        if self.queued:
            parts.append(f"{count(len(self.queued), 'entrada', 'entradas')} para la próxima apertura")
        ranking = self.ranking()
        if ranking:
            label, n, _, _ = ranking[0]
            discards = count(len(self.discards), "descarte", "descartes")
            parts.append(f"{discards}, el que más frena: {label.lower()} ({n})")
        else:
            parts.append("sin descartes")
        return "; ".join(parts) + "."

    def phone_text(self, limit: int = PHONE_LIMIT) -> str:
        """Resumen para el móvil: lo ganado o perdido y el porqué de cada operación (como mucho ``limit`` letras)."""
        head = f"{self.day:%d-%m}: "
        if self.equity_end is not None and self.equity_start:
            diff = self.equity_end - self.equity_start
            pct = (self.equity_end / self.equity_start - 1) * 100
            head += f"{'ganado' if diff >= 0 else 'perdido'} {_signed(diff, 0)} $ ({_signed(pct, 1)} %)"
            head += f", cuenta {_num(self.equity_end, 0)} $."
        elif self.equity_end is not None:
            head += f"cuenta {_num(self.equity_end, 0)} $."
        else:
            head += "sin fotos de la cuenta (motor parado o mercado cerrado)."
        lines = [head]
        if self.closed:
            wins = sum(1 for t in self.closed if t.net_pnl > 0)
            lines.append(
                f"Cerradas {len(self.closed)} ({count(wins, 'gana', 'ganan')}, "
                f"{count(len(self.closed) - wins, 'pierde', 'pierden')}): "
                f"{_signed(self.realized, 0)} $ netos."
            )
            for t in self.closed:
                text = f"• {t.symbol}{' ' + t.side if t.side else ''} {_signed(t.net_pnl, 0)} $"
                if t.opened_because:
                    text += f". Entró: {t.opened_because}"
                if t.closed_because:
                    text += f". Salió: {t.closed_because}"
                lines.append(text + ".")
        else:
            lines.append("Sin operaciones cerradas hoy.")
        if self.entries:
            lines.append(f"Abiertas hoy ({len(self.entries)}):")
            lines += [f"• {e}" for e in self.entries]
        if self.queued:
            lines.append(f"Para la próxima apertura ({len(self.queued)}):")
            lines += [f"• {e}" for e in self.queued]
        ranking = self.ranking()
        if ranking:
            lines.append(f"Lo que más frenó: {ranking[0][0].lower()} ({ranking[0][1]} de {len(self.discards)}).")
        if self.open_positions:
            lines.append(f"Abiertas al cierre: {', '.join(sorted(self.open_positions))}.")
        out: list[str] = []
        for line in lines:  # corta por líneas enteras para no dejar frases a medias
            if len("\n".join([*out, line])) > limit - 40:
                out.append("… detalle en el informe diario de la app.")
                break
            out.append(line)
        return "\n".join(out)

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
            f"- Operaciones cerradas: {len(self.closed)} ({count(wins, 'ganadora', 'ganadoras')}, "
            f"{count(len(self.closed) - wins, 'perdedora', 'perdedoras')}), "
            f"resultado neto {_signed(self.realized)} $."
        )
        lines.append(f"- Costes pagados (comisión, spread, slippage): {_num(self.costs)} $.")
        lines.append("")
        exits = count(len(self.exits), "cierre decidido", "cierres decididos")
        lines.append(f"## Operaciones ({count(len(self.entries), 'entrada', 'entradas')}, {exits})")
        lines += [f"- {t}" for t in self.entries + self.exits] or ["- Ninguna."]
        if self.queued:
            lines += ["", "Para la próxima apertura:", *(f"- {t}" for t in self.queued)]
        if self.closed:
            lines.append("")
            lines.append("Cerradas hoy (neto de costes):")
            lines += [
                f"- {t.symbol} a las {t.closed_at.astimezone(NY):%H:%M} NY: {_signed(t.net_pnl)} $" for t in self.closed
            ]
        lines.append("")
        ranking = self.ranking()
        lines.append(f"## Qué frenó entradas ({count(len(self.discards), 'descarte', 'descartes')})")
        if ranking:
            label, n, _, _ = ranking[0]
            share = n / len(self.discards)
            times = count(n, "vez", "veces")
            lines.append(f"El que más frena: **{label}** ({times}, {_num(share * 100, 0)} % de los descartes).")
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
    """Informe del día de bolsa ``day`` (Nueva York) a partir de TODAS las líneas del diario (en orden).

    Una entrada decidida con la bolsa cerrada (velas de 1 día) cuenta como abierta el día en que se ejecuta. Hasta
    entonces, si se decidió tras el cierre de ``day``, sale aparte: espera a la próxima apertura."""
    report = DailyReport(day)
    calendar = UsMarketCalendar()
    waiting: dict[str, tuple[datetime, str]] = {}  # entradas decididas con la bolsa cerrada, aún sin ejecutar
    ledgers: dict[str, TradeLedger] = {}
    positions: dict[str, float] = {}
    why_in: dict[str, str] = {}  # última entrada aprobada por valor (su porqué)
    why_out: dict[str, str] = {}  # último cierre aprobado por valor, aún sin ejecutar
    trails: dict[str, _Trail] = {}
    splits: dict[str, tuple[float, datetime]] = {}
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
            before = positions.get(sym, 0.0)
            if abs(before) < 1e-9 or (before > 0) == (fill.quantity > 0):  # abre o aumenta
                _, text = waiting.pop(sym, (at, ""))
                report.entries += [text] if text and d == day else []
            trail = _track_fill(trails, why_in, why_out, sym, before, fill.quantity)
            positions[sym] = before + fill.quantity
            if abs(positions[sym]) < 1e-9:
                positions.pop(sym)
            done = ledgers.setdefault(sym, TradeLedger()).on_fill(fill)
            if d == day:
                report.costs += fill.costs
                closing = "; luego ".join(dict.fromkeys(trail.exits))
                report.closed += [
                    ClosedTrade(sym, o.closed_at, o.net_pnl, trail.side, trail.why_in, closing) for o in done
                ]
        elif kind == "note" and (split := split_of(entry)) is not None:
            sym = _symbol(entry)
            if splits.get(sym) != split:  # una nota repetida (reinicio justo al escribirla) no cuenta dos veces
                splits[sym] = split
                if sym in positions:
                    positions[sym] *= split[0]
                if sym in ledgers:
                    ledgers[sym].on_split(instrument_from_dict(entry["instrument"]), split[0])
        elif kind == "decision":
            _remember_decision(entry, why_in, why_out)
            text = _entry_text(entry)
            if text and not calendar.is_open(at):
                waiting[_symbol(entry)] = (at, text)
                continue
            if text:
                waiting.pop(_symbol(entry), None)  # la anterior no llegó a ejecutarse
            if day in (d, _session_day(at, calendar)):
                _add_decision(report, entry, at)
        elif kind == "note" and day in (d, _session_day(at, calendar)):
            message = str(entry.get("message", ""))
            if _NOTE_DISCARDS.match(message):
                reason = message.removeprefix(DIRECTOR_PREFIX)
                # En las notas del motor el motivo de la propuesta va entre paréntesis al final: no clasifica.
                head = reason if message.startswith(DIRECTOR_PREFIX) else reason.split(" (")[0]
                report.discards.append(Discard(at, _symbol(entry), classify(head), head))
    report.open_positions = positions
    session = calendar.session(day)
    if session is not None:
        report.queued = [text for at, text in waiting.values() if at >= session[1]]
    return report


def _session_day(at: datetime, calendar: UsMarketCalendar) -> date:
    """Día de bolsa en cuyo informe va lo ocurrido en ``at``: en fin de semana o festivo, el de la sesión siguiente."""
    day = ny_day(at)
    while not calendar.is_trading_day(day):
        day += timedelta(days=1)
    return day


def _entry_text(entry: Mapping[str, Any]) -> str:
    """La entrada aprobada, en lenguaje llano; vacío si es un cierre o ``risk/`` la bloqueó."""
    verdict = entry.get("verdict") or {}
    if verdict.get("decision") == "block" or (verdict.get("proposal") or {}).get("direction") == "flat":
        return ""
    return explain(entry) or ""


def _remember_decision(entry: Mapping[str, Any], why_in: dict[str, str], why_out: dict[str, str]) -> None:
    """Guarda el porqué de la última entrada o cierre aprobado de cada valor (para explicar sus ejecuciones)."""
    verdict = entry.get("verdict") or {}
    if verdict.get("decision") == "block":
        return
    proposal = verdict.get("proposal") or {}
    sym, reason = _symbol(entry), str(proposal.get("reason", "")).strip()
    if not sym:
        return
    if proposal.get("direction") == "flat":
        why_out[sym] = _exit_why(reason)
    else:
        why_in[sym] = short_why(reason)


def _exit_why(reason: str) -> str:
    if reason.startswith("salida parcial"):
        return "salida parcial con beneficio"
    text = reason.split(";")[0].strip() or "cierre del motor"
    return f"lo cerró el motor ({text[:120]})"


def _track_fill(
    trails: dict[str, _Trail], why_in: dict[str, str], why_out: dict[str, str], sym: str, before: float, qty: float
) -> _Trail:
    """Apunta en la operación del valor si esta ejecución abre (con su porqué) o reduce (cierre, parcial o stop)."""
    if abs(before) < 1e-9 or (before > 0) == (qty > 0):  # abre o aumenta
        if abs(before) < 1e-9:
            trails[sym] = _Trail("largo" if qty > 0 else "corto", why_in.pop(sym, ""))
        return trails.setdefault(sym, _Trail("largo" if qty > 0 else "corto"))
    trail = trails.setdefault(sym, _Trail("largo" if before > 0 else "corto"))
    # Un cierre aprobado por risk/ pendiente de ejecutar es el motivo; si no lo hay, la orden fue el stop del broker.
    trail.exits.append(why_out.pop(sym, STOP_EXIT))
    if abs(before + qty) > 1e-9 and (before > 0) != (before + qty > 0):  # cruza el cero: abre la contraria
        trails[sym] = _Trail("largo" if before + qty > 0 else "corto", why_in.pop(sym, ""))
        return _Trail(trail.side, trail.why_in, trail.exits)
    return trail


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
    """Último día con sesión en Nueva York (ni fin de semana ni festivo) cuyo informe ya toca a la hora ``now``."""
    local = now.astimezone(NY)
    calendar = UsMarketCalendar()
    day = local.date() if local.time() >= after else local.date() - timedelta(days=1)
    while not calendar.is_trading_day(day):  # en festivo no hay nada que contar: saldría un resumen vacío al móvil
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
        write_text(target, text)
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
            write_text(self.out_dir / STATE_NAME, json.dumps({"last_day": day.isoformat()}))
            # Primera línea: el titular (Diario de la app); el resto, el resumen para el móvil (notificaciones).
            note = f"{NOTE_PREFIX}{report.headline()} ({path.name})\n{report.phone_text()}"
            self.journal.record_note(Note(now, note), self.mode)
            return path
        except Exception as exc:  # noqa: BLE001 - un informe nunca debe parar el motor
            self.last_day = day  # no reintentar cada 5 minutos; mañana toca otro
            self.journal.record_note(Note(now, f"informe diario no generado: {type(exc).__name__}: {exc}"), self.mode)
            return None


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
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
