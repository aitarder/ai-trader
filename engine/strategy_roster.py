"""Qué estrategias votan en paper y en real: las 3 ★ de siempre + las que la validación ha aprobado sola.

Un trader profesional no pide permiso para usar una herramienta que ya ha demostrado que funciona, pero avisa y deja
que le paren. Así funciona aquí:

1. ``python -m tools.validar_todo`` (walk-forward, Sharpe deflactado, robustez) apunta en
   ``engine_state/strategies_approved.json`` cada estrategia del catálogo que PASA y quita la que deja de pasar
   (:func:`record_validation`). Cada cambio deja un aviso en lenguaje llano (``engine.narrator``).
2. La aprobación entra en vigor sola pasadas ``veto_hours`` (24 h): ese es el plazo para vetarla
   (``python -m engine.strategy_roster --vetar <id>``). Nadie tiene que confirmar nada.
3. ``engine.live`` y ``engine.paper_twin`` montan las estrategias con :func:`default_strategies` al arrancar, así que
   una aprobación se aplica en el siguiente arranque del motor.

Una estrategia aprobada vota con **los parámetros que se validaron**, que se guardan con la aprobación: la validación
prueba por defecto los de I3 (p. ej. medias 20/100), que no son los de ``config/strategies`` (20/50), y montarla con
los de la config sería poner a votar una versión que nadie ha validado.

El backtest NO lee este archivo (usa ``core_strategies``): un backtest tiene que dar lo mismo hoy y mañana.
Solo se pueden aprobar estrategias que se montan con precios (``BUILDERS``); las que necesitan el VIX, pares o el
calendario de resultados siguen fuera hasta conectarlas.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import Instrument
from core.files import write_text
from core.interfaces import BarReader
from strategies.base_strategy import BaseStrategy
from strategies.breakout import BreakoutStrategy
from strategies.gap_drift import GapDriftStrategy
from strategies.key_levels import KeyLevelsStrategy
from strategies.low_volatility import LowVolatilityStrategy
from strategies.mean_reversion import MeanReversionStrategy
from strategies.mean_reversion_v2 import MeanReversionV2Strategy
from strategies.momentum import MomentumStrategy
from strategies.momentum_v2 import MomentumV2Strategy
from strategies.opening_range import OpeningRangeStrategy
from strategies.pullback_trend import PullbackTrendStrategy
from strategies.seasonality import SeasonalityStrategy
from strategies.timeframes import MultiTimeframeStrategy
from strategies.trend import TrendStrategy
from strategies.trend_v2 import TrendV2Strategy
from strategies.tsmom import TimeSeriesMomentumStrategy

Params = Mapping[str, float]
Builder = Callable[[BarReader, Sequence[Instrument], Params | None], BaseStrategy]  # None = los de config/strategies

DEFAULT_PATH = Path("engine_state/strategies_approved.json")
DEFAULT_VETO_HOURS = 24.0
RESULTS_NAME = "validation_results.json"  # último resultado de cada estrategia, pase o no (lo enseña la app)

CORE_IDS = ("trend_v1", "mean_reversion_v1", "momentum_v1")
# Con velas diarias siempre votan FLAT: solo se pueden validar (y aprobar) con ``--marco 1h`` (decisión #52).
INTRADAY_ONLY_IDS = ("opening_range_v1",)

BUILDERS: Mapping[str, Builder] = {
    "trend_v2": lambda r, u, p: TrendV2Strategy(p),
    "mean_reversion_v2": lambda r, u, p: MeanReversionV2Strategy(p),
    "momentum_v2": lambda r, u, p: MomentumV2Strategy(r, u, p),
    "tsmom_v1": lambda r, u, p: TimeSeriesMomentumStrategy(p),
    "seasonality_v1": lambda r, u, p: SeasonalityStrategy(p),
    "breakout_v1": lambda r, u, p: BreakoutStrategy(p),
    "multi_timeframe_v1": lambda r, u, p: MultiTimeframeStrategy(p),
    "key_levels_v1": lambda r, u, p: KeyLevelsStrategy(p),
    # 21-12: estrategias que votan distinto a las de tendencia (solo votan si pasan la validación).
    "pullback_trend_v1": lambda r, u, p: PullbackTrendStrategy(p),
    "opening_range_v1": lambda r, u, p: OpeningRangeStrategy(p),
    "gap_drift_v1": lambda r, u, p: GapDriftStrategy(p),
    # 25-12: se quedó cerca de pasar el estudio de 11 años; compite con dinero simulado (decisión #56).
    "low_volatility_v1": lambda r, u, p: LowVolatilityStrategy(r, u, p),
}


def core_strategies(reader: BarReader, universe: Sequence[Instrument]) -> list[BaseStrategy]:
    """Las 3 estrategias ★ con los parámetros de ``config/strategies``."""
    return [TrendStrategy(), MeanReversionStrategy(), MomentumStrategy(reader, universe)]


def build_strategy(
    strategy_id: str, reader: BarReader, universe: Sequence[Instrument], params: Params | None = None
) -> BaseStrategy | None:
    """Una estrategia suelta por su id (★ o de ``BUILDERS``), p. ej. para simularla sola. ``None`` si no se conoce.

    ``params`` (``approved_params``): los de una aprobada, para que la simulada sea la misma que vota."""
    if strategy_id in BUILDERS:
        return BUILDERS[strategy_id](reader, universe, params)
    for strategy in core_strategies(reader, universe):
        if strategy.strategy_id == strategy_id:
            return strategy
    return None


def roster_settings() -> tuple[Path, float]:
    """``(archivo de aprobaciones, horas de veto)`` de ``config/engine`` (claves ``strategies_approved_path`` y
    ``strategy_veto_hours``)."""
    cfg = load_config("engine")
    path = Path(str(cfg.get("strategies_approved_path") or DEFAULT_PATH))
    hours = cfg.get("strategy_veto_hours", DEFAULT_VETO_HOURS)
    if isinstance(hours, bool) or not isinstance(hours, int | float) or hours < 0:
        raise ValueError(f"strategy_veto_hours debe ser un número >= 0, recibido {hours!r}")
    return path, float(hours)


def read_approvals(path: Path) -> dict[str, dict[str, Any]]:
    """Aprobaciones guardadas (vacío si no hay archivo)."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: se esperaba un objeto JSON")
    return {str(k): dict(v) for k, v in data.items()}


def _write(path: Path, data: Mapping[str, Any]) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def approved_params(path: Path, strategy_id: str) -> dict[str, float] | None:
    """Parámetros con los que se validó una estrategia aprobada; ``None`` = los de la config (o no se sabe)."""
    try:
        params = read_approvals(path).get(strategy_id, {}).get("params")
        return {str(k): float(v) for k, v in params.items()} if params else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def record_validation(
    path: Path,
    results: Mapping[str, tuple[bool, str]],
    now: datetime,
    *,
    params: Mapping[str, Params] | None = None,
) -> list[str]:
    """Apunta el resultado de una validación: ``{id: (pasa, motivo)}``. Devuelve los avisos (lenguaje llano).

    Una que pasa y no estaba queda aprobada desde ``now`` (en vigor tras el plazo de veto); una que ya estaba
    conserva su fecha. Una que no pasa se quita. Las ★ y las que no se pueden montar (fuera de ``BUILDERS``) no se
    tocan: las ★ votan siempre y las otras no podrían votar. ``params`` = con qué parámetros se ha validado cada una:
    votará con esos.
    """
    current = read_approvals(path)
    notices: list[str] = []
    for sid, (passed, reason) in sorted(results.items()):
        if sid not in BUILDERS:
            continue
        if passed and sid not in current:
            current[sid] = {"approved_at": now.isoformat(), "reason": reason, "vetoed": False}
            notices.append(
                f"Estrategia {sid} aprobada por la validación ({reason}). Empieza a votar en 24 h salvo veto."
            )
        elif passed:
            current[sid]["reason"] = reason
        elif sid in current:
            del current[sid]
            notices.append(f"Estrategia {sid} retirada: ya no pasa la validación ({reason}).")
        if passed and params is not None and sid in params:
            current[sid]["params"] = dict(params[sid])
    _write(path, current)
    return notices


def validation_results_path(approvals_path: Path) -> Path:
    """Archivo con el último resultado de cada estrategia (pase o no), junto al de aprobaciones."""
    return approvals_path.with_name(RESULTS_NAME)


def record_validation_results(
    path: Path,
    results: Mapping[str, tuple[bool, str]],
    now: datetime,
    *,
    timeframe: str,
    params: Mapping[str, Params] | None = None,
) -> None:
    """Guarda el último resultado de CADA estrategia en ``timeframe`` (``1d``, ``1h``), también las que no pasan.

    Es para enseñarlo (panel semanal de la app) y para la validación continua: quién vota lo sigue decidiendo
    ``strategies_approved.json``. ``params`` = con qué parámetros se ha probado cada una.
    """
    current = read_validation_results(path)
    for sid, (passed, reason) in results.items():
        entry = {"at": now.isoformat(), "passed": passed, "reason": reason}
        if params is not None and sid in params:
            entry["params"] = dict(params[sid])
        current.setdefault(sid, {})[timeframe] = entry
    _write(path, current)


def read_validation_results(path: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """``{estrategia: {marco: {at, passed, reason[, params]}}}``. Archivo ausente o roto → vacío (solo informa)."""

    def entry(v: Mapping[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"at": str(v["at"]), "passed": bool(v["passed"]), "reason": str(v["reason"])}
        if v.get("params"):
            out["params"] = {str(k): float(x) for k, x in v["params"].items()}
        return out

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(sid): {str(f): entry(v) for f, v in frames.items()} for sid, frames in data.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def veto(path: Path, strategy_id: str) -> bool:
    """Veta una aprobación (no vota aunque pase la validación). Devuelve False si no estaba aprobada."""
    current = read_approvals(path)
    if strategy_id not in current:
        return False
    current[strategy_id]["vetoed"] = True
    _write(path, current)
    return True


def active_ids(path: Path, now: datetime, veto_hours: float) -> list[str]:
    """Estrategias aprobadas, sin vetar y con el plazo de veto ya cumplido.

    Un archivo dañado no deja al motor sin arrancar: se avisa y votan solo las ★ hasta la próxima validación."""
    out = []
    try:
        for sid, entry in read_approvals(path).items():
            if sid not in BUILDERS or entry.get("vetoed"):
                continue
            approved_at = datetime.fromisoformat(str(entry["approved_at"]))
            if now >= approved_at + timedelta(hours=veto_hours):
                out.append(sid)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"AVISO: no se pudo leer {path} ({exc}): votan solo las estrategias base.", file=sys.stderr)
        return []
    return sorted(out)


def default_strategies(
    reader: BarReader,
    universe: Sequence[Instrument],
    *,
    now: datetime | None = None,
    path: Path | None = None,
    veto_hours: float | None = None,
) -> list[BaseStrategy]:
    """Las ★ + las aprobadas en vigor (para paper y real)."""
    if path is None or veto_hours is None:
        cfg_path, cfg_hours = roster_settings()
        path = path or cfg_path
        veto_hours = cfg_hours if veto_hours is None else veto_hours
    chosen = core_strategies(reader, universe)
    for sid in active_ids(path, now or datetime.now(UTC), veto_hours):
        try:
            chosen.append(BUILDERS[sid](reader, universe, approved_params(path, sid)))
        except ValueError as exc:  # p. ej. una versión nueva ya no tiene ese parámetro: no deja al motor sin arrancar
            print(
                f"AVISO: {sid} no se puede montar como se validó ({exc}): no vota. Repite su validación.",
                file=sys.stderr,
            )
    return chosen


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Estrategias que votan (aprobadas por la validación)")
    parser.add_argument("--vetar", metavar="ID", help="vetar una estrategia aprobada")
    args = parser.parse_args(argv)
    path, hours = roster_settings()
    if args.vetar:
        if not veto(path, args.vetar):
            print(f"{args.vetar} no está aprobada")
            return 1
        print(f"{args.vetar} vetada: no votará")
        return 0
    now = datetime.now(UTC)
    active = active_ids(path, now, hours)
    print("Votan siempre: " + ", ".join(CORE_IDS))
    for sid, entry in sorted(read_approvals(path).items()):
        state = "vetada" if entry.get("vetoed") else ("vota" if sid in active else "en plazo de veto")
        print(f"- {sid}: {state} · aprobada {entry['approved_at'][:16]} · {entry.get('reason', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
