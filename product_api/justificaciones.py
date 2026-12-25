"""«Por qué»: cada compra, venta y holdeo del bot explicado en lenguaje sencillo (para la app).

Solo lee lo que el motor ya deja en disco: el diario (``journal.jsonl``) y la foto de estado (``status.json``).
No decide nada ni toca el motor: traduce a frases cortas lo que ya está apuntado con su motivo técnico.

- **Compras y ventas**: cada decisión aprobada o reducida (abrir largo, abrir corto, cerrar, salida parcial, stop del
  motor) y cada stop que saltó en el broker. Una compra es abrir largo o recomprar un corto; una venta es cerrar un
  largo o abrir un corto (venta en corto).
- **No entró**: decisiones bloqueadas por ``risk/`` (por qué no se hizo una operación que el director quería) y
  órdenes aprobadas que el broker no ejecutó (rechazadas o canceladas).
- **Mantener (holdeo)**: cada posición abierta ahora, por qué entró, cómo va y por qué el bot la sigue teniendo.
  El director no apunta en el diario cuando mantiene (no hay decisión), así que se explica con lo que sí se sabe:
  el stop no se ha tocado, la votación no se ha girado en contra y no se ha cumplido el tiempo de su horizonte.

Los textos son en español y con números a la española; la app solo los pinta.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.contracts import AssetClass, DecisionRecord, Direction, Fill, Instrument, RiskDecision, Signal
from engine.control import read_status
from engine.journal import Note, parse_dt
from product_api.diario import read_journal
from product_api.funcional import parse_reason
from product_api.stats import EntryDecisions
from product_api.velas import FrameAt, frame_lookup
from validation.metrics import build_trade_book

KINDS = ("compra", "venta", "no_entra")

# Qué mira cada estrategia, para quien no sabe de trading (una estrategia sin traducir cae en un texto genérico).
STRATEGY_PLAIN: dict[str, str] = {
    "tsmom": "mira si el precio lleva meses subiendo o bajando de forma sostenida",
    "trend": "sigue la tendencia: compara el precio con sus medias de los últimos meses",
    "momentum": "compara este valor con el resto: ¿lo está haciendo mejor o peor que los demás?",
    "mean_reversion": "busca precios que se han alejado demasiado de lo normal y suelen volver",
    "breakout": "detecta cuándo el precio rompe su máximo o su mínimo reciente",
    "key_levels": "vigila niveles clave del precio (suelos y techos donde suele rebotar)",
    "seasonality": "usa la época del mes: hay días en los que las bolsas suelen subir más",
    "multi_timeframe": "comprueba que las velas de varios plazos (15 min, 30 min, 1 h…) apuntan en la misma dirección",
    "earnings": "aprovecha el movimiento que suele seguir a los resultados de la empresa",
    "panic_rebound": "busca el rebote que suele llegar tras un día de pánico en el mercado",
    "pairs": "vigila dos valores que suelen ir juntos y apuesta a que vuelvan a juntarse",
    "sector_strength": "mira si su sector entero va fuerte o débil",
    "pullback_trend": "compra pequeñas caídas dentro de una tendencia que sigue a favor",
    "opening_range": "detecta cuándo el precio rompe el rango de los primeros 30 minutos del día",
    "gap_drift": "sigue los saltos grandes de apertura que llegan con mucho volumen",
    "low_volatility": "compra las acciones más tranquilas, las que menos se han movido en el último año",
}

_VERSION = re.compile(r"_v\d+$")
_PRICE = re.compile(r"@ ~([0-9.eE+-]+)")
_STOP_NOTE = re.compile(r"^stop (\w+) ejecutado en el broker: ([+-]?[0-9.eE]+) a ([0-9.eE+-]+)")
# Avisos del motor (``engine/runner.py``) que dicen que una orden aprobada no llegó a hacerse.
_NOT_DONE = re.compile(
    r"^(orden no enviada|entrada (long|short) (cancelada o rechazada|pendiente anulada)"
    r"|salida parcial cancelada o rechazada|cierre \(FLAT\) cancelado o rechazado)"
)
_CURRENCY = {"USD": "$", "EUR": "€", "GBP": "£", "CHF": "CHF"}
_HORIZON = {"short": "corto (horas o días)", "medium": "medio (días o semanas)", "long": "largo (semanas)"}


def strategy_label(strategy_id: str) -> str:
    """``trend_v2`` → «Trend v2» (igual que ``strategyName`` de la app)."""
    m = re.match(r"^(.*)_v(\d+)$", strategy_id)
    base = (m.group(1) if m else strategy_id).replace("_", " ")
    name = base[:1].upper() + base[1:]
    return f"{name} v{m.group(2)}" if m else name


def strategy_plain(strategy_id: str) -> str:
    return STRATEGY_PLAIN.get(_VERSION.sub("", strategy_id), "una de las estrategias del bot")


def es_num(value: float, decimals: int = 2) -> str:
    """Número a la española: 19.914,50."""
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def es_pct(fraction: float, decimals: int = 1) -> str:
    return f"{es_num(fraction * 100, decimals)} %"


def _money(value: float, currency: str) -> str:
    return f"{es_num(value)} {_CURRENCY.get(currency, currency)}"


def _shares(quantity: float) -> str:
    q = abs(quantity)
    text = es_num(q, 0) if q == int(q) else es_num(q, 4).rstrip("0").rstrip(",")
    return f"{text} {'acción' if q == 1 else 'acciones'}"


def _of_ten(probability: float) -> str:
    return f"unas {es_num(probability * 10, 0)} de cada 10"


def _duration(start: datetime, end: datetime) -> str:
    hours = max(0.0, (end - start).total_seconds() / 3600)
    if hours < 1:
        return "menos de una hora"
    if hours < 48:
        n = round(hours)
        return f"{n} hora{'s' if n != 1 else ''}"
    days = round(hours / 24)
    return f"{days} días"


@dataclass(frozen=True)
class _Event:
    at: datetime
    instrument: Instrument
    data: dict[str, Any]


# --- votos ----------------------------------------------------------------------------------------------------


def _vote_lines(signals: Sequence[Signal], side: Direction) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Estrategias a favor y en contra del sentido ``side``, ordenadas por fuerza × confianza."""
    ranked = sorted(signals, key=lambda s: s.strength * s.confidence, reverse=True)
    favor: list[dict[str, str]] = []
    against: list[dict[str, str]] = []
    opposite = Direction.SHORT if side is Direction.LONG else Direction.LONG
    for s in ranked:
        row = {
            "estrategia": strategy_label(s.strategy_id),
            "que_mira": strategy_plain(s.strategy_id),
            "detalle": s.reason,
        }
        if s.direction is side:
            favor.append(row)
        elif s.direction is opposite:
            against.append(row)
    return favor, against


def _side_word(direction: Direction) -> str:
    return "a que sube" if direction is Direction.LONG else "a que baja"


# --- decisiones -----------------------------------------------------------------------------------------------


def _price(record: DecisionRecord) -> float | None:
    found = _PRICE.search(record.notes)
    try:
        return float(found.group(1)) if found else None
    except ValueError:
        return None


def _closed_side(record: DecisionRecord, decisions: Sequence[DecisionRecord], fills: Sequence[Fill]) -> Direction:
    """Qué lado cierra una decisión FLAT: por el texto del director, o por la entrada anterior, o por la ejecución."""
    reason = record.verdict.proposal.reason
    if "posición larga" in reason:
        return Direction.LONG
    if "posición corta" in reason:
        return Direction.SHORT
    inst = record.verdict.proposal.instrument
    nxt = next((f for f in fills if f.instrument == inst and f.filled_at >= record.decided_at), None)
    if nxt is not None:
        return Direction.LONG if nxt.quantity < 0 else Direction.SHORT
    prev = [
        d
        for d in decisions
        if d.verdict.proposal.instrument == inst
        and d.decided_at < record.decided_at
        and d.verdict.decision is not RiskDecision.BLOCK
        and d.verdict.proposal.direction is not Direction.FLAT
    ]
    return prev[-1].verdict.proposal.direction if prev else Direction.LONG


def _entry_event(record: DecisionRecord) -> dict[str, Any]:
    v = record.verdict
    p = v.proposal
    inst = p.instrument
    cur = inst.currency
    price = _price(record)
    qty = v.approved_quantity
    long = p.direction is Direction.LONG
    what = f"{'Compró' if long else 'Vendió en corto'} {_shares(qty)} de {inst.symbol}"
    if price is not None:
        what += f" a unos {_money(price, cur)} (≈{_money(qty * price, cur)})"
    favor, against = _vote_lines(p.contributing_signals, p.direction)
    names = ", ".join(f["estrategia"] for f in favor[:3]) or "sus estrategias"
    title = (
        f"Apuesta {_side_word(p.direction)}: {names} {'lo ven' if len(favor) != 1 else 'lo ve'} "
        f"{'al alza' if long else 'a la baja'}"
    )
    points: list[str] = []
    if not long:
        points.append("Venta en corto: vende acciones prestadas para recomprarlas más baratas. Gana si el precio baja.")
    if favor:
        points.append(
            f"{len(favor)} {'estrategias votaron' if len(favor) != 1 else 'estrategia votó'} {_side_word(p.direction)} "
            f"y {len(against) or 'ninguna'} en contra."
        )
    parsed = parse_reason(p.reason)
    points.append(
        f"Con todo junto, el bot calcula que operaciones así salen bien {_of_ten(p.probability)} veces "
        f"({es_pct(p.probability, 0)})."
    )
    if parsed:
        mc = parsed["monte_carlo"]
        points.append(
            f"Antes de entrar simuló miles de caminos posibles del precio: de media "
            f"{'ganaba' if mc['media'] >= 0 else 'perdía'} un {es_pct(abs(mc['media']), 2)} y tocaba el stop en "
            f"{es_pct(mc['toca_stop'], 0)} de ellos. Horizonte {_HORIZON.get(mc['horizonte'], mc['horizonte'])}."
        )
    if p.stop_distance > 0:
        stop_txt = f"Protección: si el precio va en contra un {es_pct(p.stop_distance)}"
        if price is not None:
            level = price * (1 - p.stop_distance if long else 1 + p.stop_distance)
            stop_txt += f" (hasta unos {_money(level, cur)})"
        stop_txt += ", sale solo con una orden stop para cortar la pérdida."
        points.append(stop_txt)
    if p.proposed_fraction > 0:
        points.append(f"Si salta el stop, pierde como mucho un {es_pct(p.proposed_fraction, 2)} del capital asignado.")
    if v.decision is RiskDecision.REDUCE:
        cut = [r for r in v.reasons if r != "ok"]
        points.append("El control de riesgo recortó el tamaño" + (f": {'; '.join(cut)}." if cut else "."))
    return {
        "tipo": "compra" if long else "venta",
        "accion": "abrir largo" if long else "abrir corto",
        "que": what + ".",
        "titular": title,
        "puntos": points,
        "a_favor": favor,
        "en_contra": against,
        "probabilidad": p.probability,
        "detalle_tecnico": p.reason,
    }


def _exit_event(record: DecisionRecord, decisions: Sequence[DecisionRecord], fills: Sequence[Fill]) -> dict[str, Any]:
    v = record.verdict
    p = v.proposal
    inst = p.instrument
    cur = inst.currency
    side = _closed_side(record, decisions, fills)
    price = _price(record)
    reason = p.reason
    buy_back = side is Direction.SHORT
    verb = "Recompró" if buy_back else "Vendió"
    what = f"{verb} {_shares(v.approved_quantity)} de {inst.symbol}"
    if price is not None:
        what += f" a unos {_money(price, cur)}"
    points: list[str] = []
    favor: list[dict[str, str]] = []
    against: list[dict[str, str]] = []
    if reason.startswith("salida parcial"):
        action = "salida parcial"
        title = "Recoge parte de la ganancia: el precio llegó al primer objetivo del plan"
        points.append(
            "Al entrar, el bot fijó objetivos de precio. Al llegar a uno, cierra una parte y deja correr el resto."
        )
        points.append(
            "Al resto le sube el stop (como poco, a la entrada): esa parte ya no puede acabar en pérdida grande."
        )
    elif reason.startswith("stop:") and "(trailing" in reason:
        action = "stop"
        title = "Saltó el stop que acompaña al precio"
        points.append(
            "Este stop se mueve con el precio cuando la operación va a favor y nunca retrocede: corta la pérdida y, si "
            "ya iba ganando, asegura parte de la ganancia."
        )
    elif reason.startswith("stop:"):
        action = "stop"
        title = "Saltó el stop: el precio fue en contra hasta el límite fijado al entrar"
        points.append("El stop es la pérdida máxima que el bot acepta en cada operación. Al tocarlo, sale sin dudar.")
        points.append("Así una mala operación no se convierte en una pérdida grande.")
    elif "salida por tiempo" in reason:
        action = "salida por tiempo"
        title = "Pasó el tiempo previsto y las estrategias que la abrieron ya no la apoyan"
        points.append(
            "Cada operación tiene un plazo según su horizonte. Si se cumple y ya nadie vota a favor, el bot la cierra "
            "para no tener el dinero parado en algo que ya no tiene motivo."
        )
    elif "votación se vuelve en contra" in reason:
        action = "cambio de opinión"
        title = "Las estrategias cambiaron de opinión: ahora votan en contra"
        keep, turn = _vote_lines(p.contributing_signals, side)
        points.append(
            f"Para mantener, el bot necesita que la votación no se gire en contra. Ahora votan en contra "
            f"{len(turn) or 'ninguna'} y siguen a favor {len(keep) or 'ninguna'}, así que cierra."
        )
        # «a favor» de esta acción (cerrar) son las que se giraron; «en contra», las que querían mantener
        favor, against = turn, keep
    elif "kill-switch" in reason:
        action = "kill-switch"
        title = "Kill-switch: se cerró todo por seguridad"
        points.append("Con el kill-switch activo el bot cierra posiciones y no abre nada nuevo hasta que se quite.")
    else:
        action = "cierre"
        title = "Cierra la posición"
        points.append(reason)
    if buy_back:
        points.insert(0, "Era una venta en corto: para cerrarla hay que recomprar las acciones.")
    return {
        "tipo": "compra" if buy_back else "venta",
        "accion": action,
        "que": what + ".",
        "titular": title,
        "puntos": points,
        "a_favor": favor,
        "en_contra": against,
        "probabilidad": None,
        "detalle_tecnico": reason,
    }


def _blocked_event(record: DecisionRecord) -> dict[str, Any]:
    v = record.verdict
    p = v.proposal
    reasons = [r for r in v.reasons if r != "ok"]
    if p.direction is Direction.FLAT:
        what = f"No cerró {p.instrument.symbol}."
        title = "El control de riesgo no dejó cerrar"
    else:
        what = f"No {'compró' if p.direction is Direction.LONG else 'vendió en corto'} {p.instrument.symbol}."
        title = "El director quería entrar, pero el control de riesgo lo frenó"
    points = [
        "El control de riesgo tiene la última palabra y sigue reglas fijas: "
        "si una operación rompe un límite, no se hace.",
    ]
    if reasons:
        points.append("Motivo: " + "; ".join(reasons) + ".")
    favor, against = _vote_lines(p.contributing_signals, p.direction) if p.direction is not Direction.FLAT else ([], [])
    return {
        "tipo": "no_entra",
        "accion": "bloqueada",
        "que": what,
        "titular": title,
        "puntos": points,
        "a_favor": favor,
        "en_contra": against,
        "probabilidad": p.probability if p.direction is not Direction.FLAT else None,
        "detalle_tecnico": p.reason,
    }


def _not_done(decisions: Sequence[DecisionRecord], notes: Sequence[Note]) -> dict[int, str]:
    """Decisiones aprobadas cuya orden no se ejecutó (por ``id``), con el aviso del motor que lo dice. Sin esto, una
    entrada rechazada por IBKR salía como «Compró 10 acciones…»."""
    approved: dict[Instrument, list[DecisionRecord]] = {}
    for d in decisions:
        if d.verdict.decision is not RiskDecision.BLOCK and d.verdict.approved_quantity > 0:
            approved.setdefault(d.verdict.proposal.instrument, []).append(d)
    out: dict[int, str] = {}
    for note in notes:
        if note.instrument is None or not _NOT_DONE.match(note.message):
            continue
        last = next((d for d in reversed(approved.get(note.instrument, [])) if d.decided_at <= note.at), None)
        if last is not None:
            out.setdefault(id(last), note.message)  # el primero: «orden no enviada» trae el motivo del broker
    return out


def _not_done_event(record: DecisionRecord, message: str) -> dict[str, Any]:
    p = record.verdict.proposal
    favor: list[dict[str, str]] = []
    against: list[dict[str, str]] = []
    if p.direction is Direction.FLAT:
        verb = "cerró una parte de" if p.reason.startswith("salida parcial") else "cerró"
    else:
        verb = "compró" if p.direction is Direction.LONG else "vendió en corto"
        favor, against = _vote_lines(p.contributing_signals, p.direction)
    return {
        "tipo": "no_entra",
        "accion": "orden sin ejecutar",
        "que": f"No {verb} {p.instrument.symbol}: el bot mandó la orden, pero no se ejecutó.",
        "titular": "El bot quería hacerlo, pero la orden no llegó a hacerse",
        "puntos": [
            f"Lo que apuntó el motor: {message}.",
            "Una orden que no se ejecuta no cuesta nada ni cuenta como operación.",
        ],
        "a_favor": favor,
        "en_contra": against,
        "probabilidad": p.probability if p.direction is not Direction.FLAT else None,
        "detalle_tecnico": p.reason,
    }


def _broker_stop_event(note: Note) -> dict[str, Any] | None:
    m = _STOP_NOTE.match(note.message)
    if m is None or note.instrument is None:
        return None
    qty, price = float(m.group(2)), float(m.group(3))
    inst = note.instrument
    buy_back = qty > 0
    kind = m.group(1)
    points = [
        "La orden stop vivía en el broker desde la entrada, así que salta aunque el bot no esté mirando.",
        "El stop es la pérdida máxima que el bot acepta en cada operación: al tocarlo, sale sin dudar.",
    ]
    if kind == "trailing":
        points.insert(0, "Era un stop que sube con el precio (trailing): protege la ganancia que ya llevaba.")
    if buy_back:
        points.insert(0, "Era una venta en corto: para cerrarla hay que recomprar las acciones.")
    return {
        "tipo": "compra" if buy_back else "venta",
        "accion": "stop",
        "que": f"{'Recompró' if buy_back else 'Vendió'} {_shares(qty)} de {inst.symbol} "
        f"a {_money(price, inst.currency)}.",
        "titular": "Saltó el stop en el broker: el precio llegó al límite de protección",
        "puntos": points,
        "a_favor": [],
        "en_contra": [],
        "probabilidad": None,
        "detalle_tecnico": note.message,
    }


# --- resultado de cada operación -----------------------------------------------------------------------------


def _results(decisions: Sequence[DecisionRecord], fills: Sequence[Fill]) -> dict[int, dict[str, Any]]:
    """Resultado neto de cada operación cerrada, por ``id`` de la decisión que la abrió."""
    out: dict[int, dict[str, Any]] = {}
    entries = EntryDecisions(decisions)
    for t in build_trade_book(fills).closed:
        entry = entries.origin(t)
        if entry is not None and not math.isnan(t.net_pnl):
            out[id(entry)] = {
                "neto": round(t.net_pnl, 2),
                "cerrada": t.closed_at.isoformat(),
                "texto": (
                    f"{'Ganó' if t.net_pnl >= 0 else 'Perdió'} {_money(abs(t.net_pnl), t.instrument.currency)} "
                    f"después de costes ({_duration(t.opened_at, t.closed_at)} abierta)."
                ),
            }
    return out


# --- holdeo ---------------------------------------------------------------------------------------------------


def _asset_class(pos: dict[str, Any]) -> AssetClass:
    try:
        return AssetClass(str(pos.get("asset_class")))
    except ValueError:
        return AssetClass.STOCK


def _holds(
    status: dict[str, Any] | None, decisions: Sequence[DecisionRecord], notes: Sequence[Note], frame_at: FrameAt
) -> list[dict[str, Any]]:
    if not status:
        return []
    try:
        as_of = parse_dt(str(status.get("as_of")))
    except (ValueError, TypeError):
        as_of = None
    out: list[dict[str, Any]] = []
    for pos in status.get("positions") or []:
        qty = float(pos.get("quantity") or 0.0)
        if qty == 0:
            continue
        symbol = str(pos.get("symbol"))
        long = qty > 0
        side = Direction.LONG if long else Direction.SHORT
        avg = float(pos.get("avg_price") or 0.0)
        last = pos.get("last_price")
        stop = pos.get("stop")
        entry = next(
            (
                d
                for d in reversed(decisions)
                if d.verdict.proposal.instrument.symbol == symbol
                and d.verdict.proposal.direction is side
                and d.verdict.decision is not RiskDecision.BLOCK
            ),
            None,
        )
        instrument = entry.verdict.proposal.instrument if entry else Instrument(symbol, _asset_class(pos))
        cur = instrument.currency
        points: list[str] = []
        status_line = (
            f"{'Tiene' if long else 'Debe (venta en corto)'} {_shares(qty)} de {symbol} a {_money(avg, cur)} de media."
        )
        change: float | None = None
        if isinstance(last, int | float) and avg > 0:
            change = (float(last) / avg - 1) * (1 if long else -1)
            pnl = (float(last) - avg) * qty
            status_line += (
                f" Ahora {_money(float(last), cur)}: va {'+' if change >= 0 else '−'}{es_pct(abs(change), 2)} "
                f"({'+' if pnl >= 0 else '−'}{_money(abs(pnl), cur)} sin contar costes)."
            )
        why_keep: list[str] = []
        if isinstance(stop, int | float) and isinstance(last, int | float) and float(last) > 0:
            room = (float(last) - float(stop)) / float(last) * (1 if long else -1)
            why_keep.append(
                f"El precio no ha tocado el stop ({_money(float(stop), cur)}): "
                f"aún queda un {es_pct(max(room, 0.0), 1)} de margen."
            )
            if (long and float(stop) >= avg) or (not long and float(stop) <= avg):
                why_keep.append(
                    "El stop ya está en la entrada o mejor: esta operación ya no puede acabar en pérdida grande."
                )
        elif stop is None:
            why_keep.append(
                "El motor aún no tiene un stop apuntado para esta posición (por ejemplo, tras un reinicio)."
            )
        why_keep.append(
            "Las estrategias no se han girado en contra con fuerza suficiente para cerrar: el bot no cambia de idea "
            "por un movimiento pequeño."
        )
        if entry is not None:
            p = entry.verdict.proposal
            parsed = parse_reason(p.reason)
            horizon = parsed["monte_carlo"]["horizonte"] if parsed else None
            since = f"Abierta hace {_duration(entry.decided_at, as_of)}" if as_of else "Abierta"
            why_keep.append(
                f"{since}; su plazo es {_HORIZON.get(horizon or '', 'el de sus estrategias')}. "
                "Al cumplirse, solo la cierra si ya nadie vota a favor."
            )
            favor, _ = _vote_lines(p.contributing_signals, side)
            names = ", ".join(f["estrategia"] for f in favor[:3]) or "sus estrategias"
            points.append(
                f"Entró el {entry.decided_at:%d-%m} apostando {_side_word(side)}, porque {names} "
                f"{'lo veían' if len(favor) != 1 else 'lo veía'} {'al alza' if long else 'a la baja'} "
                f"(probabilidad {es_pct(p.probability, 0)})."
            )
        else:
            favor = []
            points.append("No hay decisión de entrada en el diario (posición traída del broker o anterior al diario).")
        recent = [
            n.message
            for n in notes
            if n.instrument is not None
            and n.instrument.symbol == symbol
            and n.message.startswith(("stop subido", "tras la primera salida parcial", "salida parcial"))
            and (entry is None or n.at >= entry.decided_at)  # las de una operación anterior ya no cuentan
        ][-2:]
        out.append(
            {
                "simbolo": symbol,
                "lado": "largo" if long else "corto",
                "cantidad": qty,
                "precio_medio": avg,
                "precio_actual": last,
                "stop": stop,
                "cambio": change,
                "titular": f"Mantiene {symbol}: la apuesta {'al alza' if long else 'a la baja'} sigue en pie",
                "que": status_line,
                "puntos": points,
                "por_que_sigue": why_keep,
                "cuando_sale": [
                    "Si el precio toca el stop, sale solo para cortar la pérdida (o asegurar la ganancia si ya subió).",
                    "Si las estrategias cambian de opinión y la votación se gira en contra.",
                    "Si se cumple el tiempo de su horizonte y ya nadie vota a favor.",
                    "Si llega a un objetivo del plan, recoge parte de la ganancia (salida parcial).",
                ],
                "a_favor": favor,
                "cambios_recientes": recent,
                "desde": entry.decided_at.isoformat() if entry else None,
                "velas": frame_at(instrument, entry.decided_at if entry else datetime.now(UTC)),
            }
        )
    return out


# --- todo junto -----------------------------------------------------------------------------------------------


def justifications(journal_path: Path, status_path: Path, kind: str | None = None, limit: int = 60) -> dict[str, Any]:
    """Lo que enseña la pantalla «Por qué»: posiciones que mantiene y las últimas compras, ventas y descartes."""
    if kind is not None and kind not in KINDS:
        raise ValueError(f"tipo debe ser uno de {', '.join(KINDS)}")
    journal = read_journal(journal_path)
    decisions = sorted(journal.decisions, key=lambda d: d.decided_at)
    fills = sorted(journal.fills, key=lambda f: f.filled_at)
    results = _results(decisions, fills)
    not_done = _not_done(decisions, journal.notes)
    frame_at = frame_lookup(journal)
    events: list[_Event] = []
    for d in decisions:
        p = d.verdict.proposal
        if d.verdict.decision is RiskDecision.BLOCK:
            data = _blocked_event(d)
        elif id(d) in not_done:
            data = _not_done_event(d, not_done[id(d)])
        elif p.direction is Direction.FLAT:
            if d.verdict.approved_quantity <= 0:
                continue
            data = _exit_event(d, decisions, fills)
        else:
            if d.verdict.approved_quantity <= 0:
                continue
            data = _entry_event(d)
            result = results.get(id(d))
            if result is not None:
                data["resultado"] = result
        events.append(_Event(d.decided_at, p.instrument, data))
    for n in journal.notes:
        stop = _broker_stop_event(n)
        if stop is not None and n.instrument is not None:
            events.append(_Event(n.at, n.instrument, stop))
    events.sort(key=lambda e: e.at, reverse=True)
    counts = {k: sum(1 for e in events if e.data["tipo"] == k) for k in KINDS}
    chosen = [e for e in events if kind is None or e.data["tipo"] == kind]
    holds = _holds(read_status(status_path), decisions, journal.notes, frame_at)
    return {
        "mantener": holds,
        "conteo": counts | {"mantener": len(holds)},
        "total": len(chosen),
        "eventos": [
            {
                "at": e.at.isoformat(),
                "simbolo": e.instrument.symbol,
                "resultado": None,
                "velas": frame_at(e.instrument, e.at),
            }
            | e.data
            for e in chosen[: max(1, min(limit, 500))]
        ],
    }
