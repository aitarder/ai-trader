"""Seguimiento del aprendizaje (bloque S7d): cómo aprende el bot, solo leyendo lo que el motor ya guarda.

Fuentes (todas de solo lectura; la app no reentrena, no aprueba modelos ni cambia parámetros):

- ``ml_model.json`` (S20, ``portfolio/ml_weights.py``): versiones del modelo de pesos, aprobadas o no. Con el bot en
  velas de 1 día, ``ml_model_1d.json``, y solo cuentan las operaciones hechas con ellas (``engine.ml_train``).
- ``trial_registry.jsonl`` (``validation/trial_registry.py``): cada prueba hecha, para el Sharpe deflactado.
- ``engine_state/lab/proposals.jsonl`` (S21, ``engine_ai/lab.py``): propuestas de Claude. El laboratorio solo escribe
  ``status: pendiente_validacion``; si alguien (o un bloque futuro) añade ``status: validada|rechazada`` y un campo
  ``validacion`` (texto u objeto con el resultado de ``validation/``), la pantalla lo enseña tal cual.
- El diario (decisiones y ejecuciones) para el acierto mensual del voto de cada estrategia, neto de costes.

Rutas: ``GET /aprendizaje`` (resumen de todo), ``/aprendizaje/modelos``, ``/aprendizaje/pruebas`` y
``/aprendizaje/propuestas``. Si falta un archivo, la respuesta sale vacía y con un texto claro (nunca un error).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.config import load_config
from core.contracts import DecisionRecord, Direction, Fill
from core.files import read_lines
from engine.journal import MemoryJournal
from engine.ml_train import learns_from, ml_config
from engine.narrator import count
from engine_ai.client import LabConfig
from portfolio.ml_weights import MLConfig, ModelStore, WeightModel, trades_from_journal, trades_to_retrain
from product_api.diario import read_journal
from product_api.stats import EntryDecisions
from validation.deflated_sharpe import deflated_sharpe_ratio
from validation.metrics import build_trade_book
from validation.trial_registry import Trial, TrialRegistry

if TYPE_CHECKING:
    from fastapi import FastAPI

    from product_api.app import ApiSettings

# Avisos de sobreajuste del registro de pruebas (umbrales deliberadamente simples y explicados en el texto).
MIN_TRIALS_FOR_WARNING = 10  # con menos pruebas no hay forma de juzgar si "crecen sin mejorar"
DSR_THRESHOLD = 0.95  # probabilidad mínima de que el mejor Sharpe no sea suerte
TREND_MONTHS = 3  # meses recientes que se comparan con los anteriores
TREND_MIN_VOTES = 10
TREND_DELTA = 0.05  # 5 puntos de acierto


def _num(x: float | None) -> float | None:
    return round(x, 10) if x is not None and math.isfinite(x) else None


# --- modelo (S20) ---------------------------------------------------------------------------------------------


def _version_dict(m: WeightModel, active: WeightModel | None) -> dict[str, Any]:
    gain = m.base_log_loss - m.test_log_loss if m.test_log_loss is not None and m.base_log_loss is not None else None
    return {
        "version": m.version,
        "entrenado": m.trained_at.isoformat(),
        "fin_datos": m.data_end.isoformat(),
        "operaciones": m.n_trades,
        "aprobada": m.approved,
        "en_uso": active is not None and m.version == active.version,
        "perdida_modelo": _num(m.test_log_loss),
        "perdida_referencia": _num(m.base_log_loss),
        "mejora": _num(gain),  # > 0: el modelo falla menos que la tasa de acierto sola
        "nota": m.notes,
        "pesos": {k: _num(v) for k, v in sorted(m.weights.items())},
    }


def models_info(cfg: MLConfig) -> dict[str, Any]:
    try:
        store = ModelStore.load(cfg.model_path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"activado": cfg.enabled, "versiones": [], "en_uso": None, "error": f"ml_model.json ilegible: {exc}"}
    active = store.active
    return {
        "activado": cfg.enabled,
        "versiones": [_version_dict(m, active) for m in store.versions],
        "en_uso": active.version if active is not None else None,
        "error": None,
    }


def weights_info(models: dict[str, Any]) -> dict[str, Any]:
    """Pesos por estrategia en cada versión aprobada (para el gráfico) y los de la versión en uso (tabla)."""
    versions = [v for v in models["versiones"] if v["aprobada"] and v["pesos"]]
    ids = sorted({sid for v in versions for sid in v["pesos"]})
    series = [
        {
            "id": sid,
            "puntos": [
                {"version": v["version"], "entrenado": v["entrenado"], "peso": v["pesos"].get(sid)} for v in versions
            ],
        }
        for sid in ids
    ]
    in_use = next((v for v in models["versiones"] if v["en_uso"]), None)
    table = []
    if in_use is not None:
        previous = [v for v in versions if v["version"] < in_use["version"]]
        before = previous[-1]["pesos"] if previous else {}
        table = [
            {
                "id": sid,
                "peso": w,
                "anterior": before.get(sid),
                "cambio": _num(w - before[sid]) if sid in before else None,
            }
            for sid, w in in_use["pesos"].items()
            if w is not None
        ]
    return {"series": series, "en_uso": table}


def next_retrain(cfg: MLConfig, models: dict[str, Any], closed_trades: int, now: datetime) -> dict[str, Any]:
    """Cuándo toca reentrenar y cuántas operaciones faltan (misma regla que ``portfolio.ml_weights.retrain``)."""
    last = models["versiones"][-1] if models["versiones"] else None
    due: datetime | None = None
    new_trades: int | None = None  # operaciones nuevas que adelantan el reentreno (None = solo cuenta la fecha)
    if last is not None:
        due = datetime.fromisoformat(last["entrenado"]) + timedelta(days=cfg.retrain_every_days)
        new_trades = trades_to_retrain(cfg, last["operaciones"], closed_trades)
    missing = max(0, cfg.min_trades - closed_trades)
    time_ok = due is None or now >= due or new_trades == 0
    days_left = None if due is None else max(0, math.ceil((due - now).total_seconds() / 86400))
    wait = "" if days_left is None else f" (en {count(days_left, 'día', 'días')})"
    sooner = ""
    if new_trades:
        closing = "se cierra" if new_trades == 1 else "se cierran"
        sooner = f", o antes si {closing} {count(new_trades, 'operación', 'operaciones')} más"
    lacking = f"falta{'' if missing == 1 else 'n'} {count(missing, 'operación cerrada', 'operaciones cerradas')}"
    if cfg.daily:
        lacking += " con velas de 1 día"
    if not cfg.enabled:
        text = "El ML está apagado (config/ml: enabled: false): el director vota con los pesos fijos."
    elif missing > 0 and time_ok:
        text = f"Toca reentrenar, pero {lacking} (mínimo {cfg.min_trades})."
    elif missing > 0:
        text = f"Próximo reentreno el {due.date() if due else '—'} y aún {lacking}."
    elif not time_ok and due is not None:
        text = f"Próximo reentreno el {due.date()}{wait}{sooner}."
    elif cfg.auto_retrain:
        text = "Toca reentrenar: el motor lo hará solo cuando cierren los mercados."
    else:
        text = "Toca reentrenar ya: hay operaciones suficientes. Se hace con «python -m engine.ml_train»."
    return {
        "ultima_version": last["version"] if last else None,
        "fecha_prevista": due.isoformat() if due else None,
        "dias_restantes": days_left,
        "cada_dias": cfg.retrain_every_days,
        "cada_operaciones": cfg.retrain_every_trades,
        "operaciones_cerradas": closed_trades,
        "operaciones_minimas": cfg.min_trades,
        "faltan_operaciones": missing,
        "toca_ya": cfg.enabled and time_ok and missing == 0,
        "texto": text,
    }


def no_model_message(cfg: MLConfig, models: dict[str, Any]) -> str | None:
    if models["en_uso"] is not None and cfg.enabled:
        return None
    if not cfg.enabled:
        return "El ML está apagado: el director vota sin ML, con los pesos fijos de config/portfolio."
    if models["versiones"]:
        return "Ninguna versión del modelo está aprobada: el director vota sin ML (todas las estrategias, peso normal)."
    return "Todavía no hay ningún modelo: el director vota sin ML (todas las estrategias, peso normal)."


# --- acierto de cada estrategia en el tiempo ------------------------------------------------------------------


def monthly_accuracy(decisions: Sequence[DecisionRecord], fills: Sequence[Fill]) -> dict[str, Any]:
    """Acierto del voto de cada estrategia por mes de cierre, neto de costes (misma regla que ``/estadisticas``:
    a favor y ganó, o en contra y perdió; los votos neutrales no cuentan)."""
    book = build_trade_book(fills)
    cells: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))  # sid → mes → [bien, n]
    entries = EntryDecisions(decisions)
    for t in book.closed:
        entry = entries.origin(t)
        if entry is None:
            continue
        month = f"{t.closed_at:%Y-%m}"
        for s in entry.verdict.proposal.contributing_signals:
            if s.direction is Direction.FLAT:
                continue
            right = (t.net_pnl > 0) if s.direction is t.direction else (t.net_pnl < 0)
            cell = cells[s.strategy_id][month]
            cell[0] += int(right)
            cell[1] += 1
    months = sorted({m for per in cells.values() for m in per})
    strategies = []
    for sid, per in sorted(cells.items()):
        points = [{"mes": m, "acierto": _num(per[m][0] / per[m][1]), "votos": per[m][1]} for m in months if m in per]
        strategies.append({"id": sid, "meses": points, "tendencia": _trend(points)})
    return {"meses": months, "estrategias": strategies}


def _trend(points: list[dict[str, Any]]) -> str | None:
    """``mejora``/``empeora``/``estable``: últimos meses frente a los anteriores; ``None`` si hay pocos votos."""
    recent, older = points[-TREND_MONTHS:], points[:-TREND_MONTHS]

    def pooled(rows: list[dict[str, Any]]) -> tuple[float, int]:
        n = sum(r["votos"] for r in rows)
        return (sum(r["acierto"] * r["votos"] for r in rows) / n if n else 0.0), n

    (a_new, n_new), (a_old, n_old) = pooled(recent), pooled(older)
    if n_new < TREND_MIN_VOTES or n_old < TREND_MIN_VOTES:
        return None
    if a_new - a_old >= TREND_DELTA:
        return "mejora"
    if a_old - a_new >= TREND_DELTA:
        return "empeora"
    return "estable"


# --- registro de pruebas --------------------------------------------------------------------------------------


def _mean_var(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    m = sum(values) / len(values)
    return sum((v - m) ** 2 for v in values) / (len(values) - 1)


def trials_info(path: Path) -> dict[str, Any]:
    """Resumen del registro: nº de pruebas, mejor Sharpe, Sharpe deflactado del mejor y aviso de sobreajuste."""
    empty: dict[str, Any] = {
        "n_pruebas": 0,
        "n_lineas": 0,
        "mejor": None,
        "sharpe_deflactado": None,
        "serie": [],
        "por_estrategia": [],
        "sobreajuste": False,
        "avisos": [],
        "texto": "Aún no hay pruebas registradas.",
        "error": None,
    }
    if not path.exists():
        return empty
    try:
        registry = TrialRegistry(path)
        lines = registry.trials()
        unique = list(registry.unique_trials())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return empty | {"texto": "El registro de pruebas no se puede leer.", "error": str(exc)}
    if not unique:
        return empty
    # Los Sharpes de distinta frecuencia no se comparan: se usa la frecuencia más común.
    freqs: dict[float, int] = defaultdict(int)
    for t in unique:
        freqs[t.periods_per_year] += 1
    ppy = max(freqs, key=lambda f: freqs[f])
    same = sorted((t for t in unique if t.periods_per_year == ppy), key=lambda t: t.recorded_at)

    series: list[dict[str, Any]] = []
    best: Trial | None = None
    sharpes: list[float] = []
    for i, t in enumerate(same, start=1):
        if t.sharpe is not None:
            sharpes.append(t.sharpe)
            if best is None or (best.sharpe is not None and t.sharpe > best.sharpe):
                best = t
        dsr = _dsr(best, i, _mean_var(sharpes))
        series.append(
            {
                "n_pruebas": i,
                "registrada": t.recorded_at.isoformat(),
                "mejor_sharpe": _num(best.sharpe * math.sqrt(ppy)) if best and best.sharpe is not None else None,
                "sharpe_deflactado": _num(dsr),
            }
        )
    last = series[-1]
    warnings = _overfit_warnings(series)
    per_strategy = []
    for sid in sorted({t.strategy_id for t in unique}):
        own = [t for t in unique if t.strategy_id == sid]
        sh = [t.sharpe * math.sqrt(t.periods_per_year) for t in own if t.sharpe is not None]
        per_strategy.append(
            {
                "id": sid,
                "n_pruebas": len(own),
                "mejor_sharpe": _num(max(sh)) if sh else None,
            }
        )
    return {
        "n_pruebas": len(unique),
        "n_lineas": len(lines),
        "periodos_por_anio": ppy,
        "mejor": None
        if best is None
        else {
            "estrategia": best.strategy_id,
            "sharpe_anual": _num((best.sharpe or 0.0) * math.sqrt(ppy)),
            "registrada": best.recorded_at.isoformat(),
            "notas": best.notes,
        },
        "sharpe_deflactado": last["sharpe_deflactado"],
        "serie": series,
        "por_estrategia": per_strategy,
        "sobreajuste": bool(warnings),
        "avisos": warnings,
        "texto": (
            f"{len(unique)} pruebas distintas ({len(lines)} líneas; las repetidas cuentan una vez). "
            "El Sharpe deflactado es la probabilidad de que el mejor Sharpe no sea suerte dadas tantas pruebas."
        ),
        "error": None,
    }


def _dsr(best: Trial | None, n_trials: int, variance: float) -> float:
    if best is None or best.sharpe is None or best.skew is None or best.kurtosis is None:
        return math.nan
    try:
        return deflated_sharpe_ratio(best.sharpe, n_trials, variance, best.n_obs, best.skew, best.kurtosis)
    except ValueError:
        return math.nan


def _overfit_warnings(series: list[dict[str, Any]]) -> list[str]:
    n = len(series)
    if n < MIN_TRIALS_FOR_WARNING:
        return []
    out: list[str] = []
    half = series[n // 2 - 1]["mejor_sharpe"]
    now = series[-1]["mejor_sharpe"]
    if now is None or half is None or now <= half + 1e-9:
        out.append(
            f"Se han hecho {n - n // 2} pruebas nuevas desde la {n // 2} y el mejor Sharpe no ha mejorado: "
            "probar más variantes sin mejorar es señal de que se está buscando ruido."
        )
    dsr = series[-1]["sharpe_deflactado"]
    if dsr is not None and dsr < DSR_THRESHOLD:
        out.append(
            f"El Sharpe deflactado del mejor resultado es {dsr:.0%}, por debajo del {DSR_THRESHOLD:.0%} que se pide: "
            "con tantas pruebas, ese Sharpe puede ser suerte."
        )
    return out


# --- propuestas del laboratorio (S21) -------------------------------------------------------------------------

_STATES = {
    "pendiente": "pendiente",
    "pendiente_validacion": "pendiente",
    "validada": "validada",
    "aprobada": "validada",
    "rechazada": "rechazada",
    "descartada": "rechazada",
}


def proposals_info(path: Path, current: dict[str, Any] | None = None) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    unreadable = 0
    if path.exists():
        for line in read_lines(path):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                params = {str(k): float(v) for k, v in dict(raw["params"]).items()}
                sid = str(raw["strategy_id"])
            except (ValueError, KeyError, TypeError):
                unreadable += 1
                continue
            own = (current or {}).get(sid)
            now_params = own if isinstance(own, dict) else {}
            items.append(
                {
                    "creada": raw.get("created_at"),
                    "modelo": raw.get("model"),
                    "estrategia": sid,
                    "parametros": params,
                    "actuales": {k: now_params.get(k) for k in params if isinstance(now_params.get(k), int | float)},
                    "motivo": str(raw.get("motivo") or ""),
                    "estado": _STATES.get(str(raw.get("status", "pendiente_validacion")), "pendiente"),
                    "validacion": raw.get("validacion", raw.get("validation")),
                }
            )
    items.sort(key=lambda x: str(x["creada"] or ""), reverse=True)
    counts = {s: sum(1 for i in items if i["estado"] == s) for s in ("pendiente", "validada", "rechazada")}
    return {"total": len(items), **counts, "ilegibles": unreadable, "propuestas": items}


# --- piezas para la API ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Sources:
    ml: MLConfig
    proposals_path: Path


def _sources(settings: ApiSettings) -> Sources:
    ml = settings.ml_config or ml_config()
    proposals = settings.proposals_path or LabConfig.from_config().proposals_path
    return Sources(ml, proposals)


def _current_params() -> dict[str, Any]:
    try:
        return dict(load_config("strategies"))
    except (OSError, ValueError):
        return {}


def summary(src: Sources, journal_path: Path, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    models = models_info(src.ml)
    journal = read_journal(journal_path) if journal_path.exists() else MemoryJournal()
    learned = trades_from_journal(journal.decisions, journal.fills, learns_from(journal, src.ml))
    closed = sum(s.closed_at <= now for s in learned)
    trials = trials_info(src.ml.registry_path)
    proposals = proposals_info(src.proposals_path, _current_params())
    in_use = next((v for v in models["versiones"] if v["en_uso"]), None)
    return {
        "ahora": now.isoformat(),
        "ml": {
            "activado": src.ml.enabled,
            "min_operaciones": src.ml.min_trades,
            "reentreno_cada_dias": src.ml.retrain_every_days,
            "error": models["error"],
        },
        "modelo_en_uso": in_use,
        "aviso_sin_modelo": no_model_message(src.ml, models),
        "versiones": len(models["versiones"]),
        "pesos": weights_info(models),
        "proximo_reentreno": next_retrain(src.ml, models, closed, now),
        "acierto_mensual": monthly_accuracy(journal.decisions, journal.fills),
        "pruebas": {k: trials[k] for k in ("n_pruebas", "sharpe_deflactado", "sobreajuste", "avisos", "texto")},
        "propuestas": {k: proposals[k] for k in ("total", "pendiente", "validada", "rechazada")},
    }


def add_routes(app: FastAPI, settings: ApiSettings, deps: Sequence[Any]) -> None:
    """Registra las rutas ``/aprendizaje*`` (solo lectura) en la API."""
    guard: list[Any] = list(deps)

    @app.get("/aprendizaje", dependencies=guard)
    def aprendizaje() -> dict[str, Any]:
        return summary(_sources(settings), settings.journal_path)

    @app.get("/aprendizaje/modelos", dependencies=guard)
    def aprendizaje_modelos() -> dict[str, Any]:
        return models_info(_sources(settings).ml)

    @app.get("/aprendizaje/pruebas", dependencies=guard)
    def aprendizaje_pruebas() -> dict[str, Any]:
        return trials_info(_sources(settings).ml.registry_path)

    @app.get("/aprendizaje/propuestas", dependencies=guard)
    def aprendizaje_propuestas() -> dict[str, Any]:
        return proposals_info(_sources(settings).proposals_path, _current_params())


__all__ = ["Sources", "add_routes", "summary", "models_info", "trials_info", "proposals_info", "monthly_accuracy"]
