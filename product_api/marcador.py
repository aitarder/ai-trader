"""Marcador hacia el dinero real: cuántas operaciones cerradas lleva la demo y si va como dijo la historia.

``GET /marcador``. Solo lectura: informa, no cambia cómo opera el bot ni abre nada. La puerta del dinero real sigue
siendo «¿Listo para dinero real?» (``tools/listo_para_real.py``) más la confirmación de los dos.

- **Qué cuenta**: operaciones cerradas del diario que se abrieron con las velas que ese valor usa hoy
  (``config/live``). Al pasar el bot a otras velas es otro bot y la cuenta vuelve a empezar; las de antes se enseñan
  aparte (``anteriores``), igual que las que no tienen apuntadas sus velas o no tienen historia con que compararse.
- **Lo esperado**: por operación y por marco, de ``config/marcador`` (estudio de 2012 a 2022, neto de costes).
- **Igual, mejor o peor**: distancia entre la media de la demo y la de la historia, medida en errores típicos con la
  dispersión de la historia (más estable que la de pocas operaciones): ``z = Σ(xᵢ − μ) / √(Σ σ²)``. Hasta ``|z| < 2``
  la diferencia cabe en la suerte y se dice «igual». Con menos de ``minimo_para_comparar`` no se dice nada.
- **Veredicto**: manda el resultado en R (neto / riesgo asumido). Ir «igual que la historia» no basta: si la historia
  no demuestra ganancias (su media no llega a 2 errores típicos por encima de cero), no da luz verde y lo dice.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import load_config
from product_api.diario import read_journal
from product_api.panel_estrategias import FrameOf
from product_api.stats import EntryDecisions, _num
from product_api.velas import configured_frame
from validation.metrics import Trade, build_trade_book

CLEAR_Z = 2.0
MIN_FOR_PACE = 5  # con menos operaciones, el ritmo no dice nada


@dataclass(frozen=True, slots=True)
class Reference:
    """Lo que dio la historia por operación en un marco, neto de costes."""

    operaciones: int
    acierto: float  # 0-1
    r_medio: float
    r_desviacion: float
    neto_pct: float  # resultado neto / dinero de la entrada (0,01 = 1 %)
    neto_pct_desviacion: float

    def __post_init__(self) -> None:
        values = [float(getattr(self, f.name)) for f in fields(self)]
        if not all(math.isfinite(v) for v in values) or not 0 < self.acierto < 1:
            raise ValueError("marcador: referencia no válida (números finitos y acierto entre 0 y 1)")
        if self.r_desviacion <= 0 or self.neto_pct_desviacion <= 0:
            raise ValueError("marcador: las desviaciones de la referencia deben ser mayores que 0")


@dataclass(frozen=True, slots=True)
class ScoreConfig:
    target: int
    minimum: int
    source: str
    references: Mapping[str, Reference]  # marco → referencia

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ScoreConfig:
        refs = {
            str(k): Reference(**{f.name: v[f.name] for f in fields(Reference)}) for k, v in data["historia"].items()
        }
        target, minimum = int(data["objetivo_operaciones"]), int(data["minimo_para_comparar"])
        if not 2 <= minimum <= target:
            raise ValueError("marcador: hace falta 2 <= minimo_para_comparar <= objetivo_operaciones")
        return cls(target, minimum, str(data["origen"]), refs)

    @classmethod
    def from_config(cls) -> ScoreConfig:
        return cls.from_dict(load_config("marcador"))


@dataclass(frozen=True, slots=True)
class _Row:
    trade: Trade
    ref: Reference
    r: float | None  # None si no se sabe qué riesgo asumía


def scoreboard(
    journal_path: Path,
    config: ScoreConfig,
    frame_of: FrameOf | None = None,
    frames_now: Sequence[str] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """El marcador de la demo. ``frame_of`` da las velas que usa hoy cada activo y ``frames_now``, las del escáner: lo
    esperado mientras no se haya cerrado ninguna operación (por defecto, los dos de ``config/live``)."""
    now = now or datetime.now(UTC)
    frame_of = frame_of or configured_frame()
    journal = read_journal(journal_path)
    closed = build_trade_book(journal.fills).closed
    entries = EntryDecisions(journal.decisions)
    rows: list[_Row] = []
    frames: set[str] = set()
    for t in closed:
        frame = journal.frame_at(t.instrument, t.opened_at)
        ref = config.references.get(frame) if frame else None
        if frame is None or ref is None or frame != frame_of(t.instrument):
            continue
        frames.add(frame)
        rows.append(_Row(t, ref, _r_multiple(t, entries)))

    n = len(rows)
    with_r = [(row.r, row.ref) for row in rows if row.r is not None]
    enough = n >= config.minimum
    measures = {
        "r_medio": _compare(
            [r for r, _ in with_r], [(k.r_medio, k.r_desviacion) for _, k in with_r], len(with_r) >= config.minimum
        ),
        "acierto": _compare(
            [float(row.trade.net_pnl > 0) for row in rows],
            [(k.ref.acierto, math.sqrt(k.ref.acierto * (1 - k.ref.acierto))) for k in rows],
            enough,
        ),
        "neto_pct": _compare(
            [row.trade.return_on_notional for row in rows],
            [(k.ref.neto_pct, k.ref.neto_pct_desviacion) for k in rows],
            enough,
        ),
    }
    net = math.fsum(row.trade.net_pnl for row in rows)
    result = str(measures["r_medio"]["resultado"])
    refs = [row.ref for row in rows]
    if not refs:
        now_frames = scanner_frames() if frames_now is None else frames_now
        refs = [config.references[f] for f in now_frames if f in config.references]
        for key in measures if refs else ():
            measures[key]["esperado"] = _num(math.fsum(getattr(k, key) for k in refs) / len(refs))
    proven = _history_wins(refs)
    verdict, title, text = _verdict(n, config, result, proven, net)
    return {
        "operaciones": n,
        "objetivo": config.target,
        "minimo_para_comparar": config.minimum,
        "anteriores": len(closed) - n,
        "velas": sorted(frames),
        "neto": _num(net),
        "costes": _num(math.fsum(row.trade.costs for row in rows)),
        "medidas": measures,
        "resultado": result,
        "historia_gana": proven,
        "veredicto": verdict,
        "titulo": title,
        "texto": text,
        "dias_restantes": _days_left(rows, config.target, now),
        "origen": config.source,
    }


def scanner_frames() -> tuple[str, ...]:
    """Velas que usan hoy los valores del escáner según ``config/live``; sin config legible, ninguna."""
    from engine.live import LiveConfig
    from engine.timeframes import source_frame

    try:
        realtime = LiveConfig.from_config().realtime
    except (OSError, ValueError, KeyError):
        return ()
    frame = source_frame(realtime.scanner_source)
    return tuple(realtime.scanner_timeframes) or ((frame,) if frame else ())


def _history_wins(refs: Sequence[Reference]) -> bool | None:
    """¿La historia gana dinero de forma clara (media en R a 2 errores típicos o más por encima de cero)? ``None`` si
    no hay historia. ``refs`` lleva una referencia por operación: pesa más el marco con más operaciones."""
    if not refs:
        return None
    share = {ref: refs.count(ref) / len(refs) for ref in set(refs)}
    mean = math.fsum(w * ref.r_medio for ref, w in share.items())
    error = math.sqrt(math.fsum((w * ref.r_desviacion) ** 2 / ref.operaciones for ref, w in share.items()))
    return mean >= CLEAR_Z * error


def _r_multiple(trade: Trade, entries: EntryDecisions) -> float | None:
    """Resultado neto / riesgo asumido al abrir; ``None`` si no hay decisión que lo diga."""
    entry = entries.origin(trade)
    if entry is None:
        return None
    risked = trade.entry_notional * entry.verdict.proposal.stop_distance
    return trade.net_pnl / risked if risked > 0 else None


def _compare(real: Sequence[float], expected: Sequence[tuple[float, float]], enough: bool) -> dict[str, Any]:
    """Media de la demo y de la historia (mismas operaciones, cada una con su marco) y si se distinguen."""
    n = len(real)
    if n == 0:
        return {"demo": None, "esperado": None, "resultado": "pronto"}
    total, hoped = math.fsum(real), math.fsum(m for m, _ in expected)
    z = (total - hoped) / math.sqrt(math.fsum(sd * sd for _, sd in expected))
    result = "pronto" if not enough else "mejor" if z >= CLEAR_Z else "peor" if z <= -CLEAR_Z else "igual"
    return {"demo": _num(total / n), "esperado": _num(hoped / n), "resultado": result}


def _days_left(rows: Sequence[_Row], target: int, now: datetime) -> int | None:
    """Días que faltan para el objetivo al ritmo de cierres que lleva; ``None`` si aún no hay ritmo."""
    if not MIN_FOR_PACE <= len(rows) < target:
        return None
    days = (now - min(row.trade.opened_at for row in rows)).total_seconds() / 86_400
    return math.ceil((target - len(rows)) * days / len(rows)) if days > 0 else None


def _verdict(n: int, config: ScoreConfig, result: str, history_wins: bool | None, net: float) -> tuple[str, str, str]:
    """``(veredicto, titular, explicación)``. Veredictos: ``pronto``, ``bien``, ``mal``, ``sin_ventaja`` y ``listo``."""
    left = config.target - n
    if result == "pronto":
        first = (
            "Aún no se ha cerrado ninguna operación con las velas que usa ahora el bot."
            if n == 0
            else f"Con {_ops(n)}, el resultado es casi todo suerte."
        )
        warning = (
            " Ojo: con estas velas, el backtest no demuestra que el bot gane dinero, así que igualarlo no bastará."
            if history_wins is False
            else ""
        )
        title = "Empezando a contar" if n == 0 else "Aún es pronto para saberlo"
        return "pronto", title, f"{first} La comparación empieza con {config.minimum}.{warning}"
    if result == "peor":
        return (
            "mal",
            "No está listo: va peor que la historia",
            "La diferencia es demasiado grande para ser solo mala suerte. Hay que encontrar la causa antes de pensar "
            "en dinero real.",
        )
    if result == "igual" and not history_wins:
        return (
            "sin_ventaja",
            "Va igual que la historia, pero eso no basta",
            "La demo se porta como dijo el backtest, y el backtest no demuestra que el bot gane dinero tras pagar los "
            "costes. Hace falta una mejora antes de pasar a dinero real.",
        )
    if left > 0:
        return "bien", f"De momento va {result} que la historia", f"Faltan {_ops(left)} para poder decidir."
    if net <= 0:
        return (
            "sin_ventaja",
            "No está listo: la demo no gana dinero",
            f"Va {result} que la historia, pero después de costes el resultado no es positivo.",
        )
    return (
        "listo",
        f"Marcador completo: va {result} que la historia",
        "La demo gana dinero tras costes. Mirad «¿Listo para dinero real?» en Ajustes: ahí están las demás "
        "condiciones, y lo decidís los dos.",
    )


def _ops(n: int) -> str:
    return f"{n} operación" if n == 1 else f"{n} operaciones"


__all__ = ["Reference", "ScoreConfig", "scanner_frames", "scoreboard"]
