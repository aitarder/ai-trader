"""Reentreno del director con ML (S20): ``python -m engine.ml_train [--diario RUTA] [--forzar]``.

Lee el diario del motor (``config/engine`` → ``journal_path``), y si toca (ciclo de ``config/ml`` y mínimo de
operaciones) valida y guarda una versión nueva del modelo de pesos. El motor la usa en el siguiente arranque solo si
está aprobada. Pensado para lanzarlo con el Programador de tareas o cron, fuera del horario de mercado.

Con el bot en velas de 1 día (decisión #56) el ML empieza de cero, con su propio archivo (:func:`ml_config`), y solo
aprende de lo decidido con esas velas (:func:`learns_from`): el voto de una estrategia en velas de 15 min no dice lo que
vale su voto en velas de 1 día.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.contracts import DecisionRecord
from core.files import utf8_output
from engine.journal import MemoryJournal, read_journal
from engine.runner import EngineConfig
from engine.timeframes import DAILY_FRAME, bar_frame
from portfolio.ml_weights import MLConfig, ModelStore, TradeSample, retrain, shadow_samples
from validation.trial_registry import TrialRegistry


def daily_bot() -> bool | None:
    """¿Decide el bot con velas de 1 día? ``False`` = con más cortas; ``None`` = mezcla las dos o no se sabe."""
    from engine.live import LiveConfig

    try:
        live = LiveConfig.from_config()
    except (ValueError, OSError, KeyError):
        return None
    frames = {bar_frame(a.source) for a in live.assets}
    if live.realtime.enabled:
        frames |= set(live.realtime.scanner_timeframes) or {bar_frame(live.realtime.scanner_source)}
    kinds = {frame == DAILY_FRAME for frame in frames}
    return kinds.pop() if len(kinds) == 1 else None


def ml_config(daily: bool | None = None) -> MLConfig:
    """``config/ml`` para las velas con las que decide hoy el bot, o para las de ``daily``.

    Las de 1 día tienen su modelo aparte (``ml_model_1d.json``): al cambiar de velas no se aplica lo aprendido con las
    otras, y al volver se sigue donde se dejó."""
    cfg = MLConfig.from_config()
    daily = daily_bot() if daily is None else daily
    path = cfg.model_path
    return replace(cfg, daily=daily, model_path=path.with_stem(f"{path.stem}_{DAILY_FRAME}") if daily else path)


def learns_from(journal: MemoryJournal, cfg: MLConfig) -> Callable[[DecisionRecord], bool]:
    """Si el ML de ``cfg`` aprende de una decisión: solo si se tomó con sus velas. Las que no las llevan apuntadas son
    de antes de la 0.3.27, cuando aún no había velas de 1 día."""

    def counts(decision: DecisionRecord) -> bool:
        frame = journal.frame_at(decision.verdict.proposal.instrument, decision.decided_at)
        return cfg.daily is None or (frame == DAILY_FRAME) is cfg.daily

    return counts


def _shadows(decisions: Sequence[Any], fills: Sequence[Any], cfg: MLConfig, now: datetime) -> list[TradeSample]:
    """Operaciones sombra con las velas del almacén del motor en vivo (``config/live`` → ``store_path``)."""
    if cfg.shadow_weight <= 0:
        return []
    from data.config import load_data_config
    from engine.live import LiveConfig
    from engine.timeframes import journal_reader

    try:
        store_path = LiveConfig.from_config().store_path or load_data_config().store_path
        return shadow_samples(decisions, fills, journal_reader(Path(store_path)), cfg, now)
    except (ValueError, OSError) as exc:
        print(f"Sin operaciones sombra ({exc}): solo las reales.", file=sys.stderr)
        return []


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m engine.ml_train", description=__doc__.splitlines()[0])
    parser.add_argument("--diario", type=Path, default=None, help="diario JSONL (por defecto, el de config/engine)")
    parser.add_argument("--forzar", action="store_true", help="reentrenar aunque no haya pasado el ciclo")
    args = parser.parse_args(argv)
    cfg = ml_config()
    if not cfg.enabled:
        print("El ML está apagado (config/ml: enabled: false).")
        return 0
    path = args.diario or EngineConfig.from_config().journal_path
    if path is None or not path.exists():
        print(f"No hay diario en {path}: el motor aún no ha operado.", file=sys.stderr)
        return 2
    journal = read_journal(path)
    now = datetime.now(UTC)
    counts = learns_from(journal, cfg)
    shadows = _shadows([d for d in journal.decisions if counts(d)], journal.fills, cfg, now)
    cfg.registry_path.parent.mkdir(parents=True, exist_ok=True)
    result = retrain(
        journal.decisions,
        journal.fills,
        cfg,
        now,
        store=ModelStore.load(cfg.model_path),
        registry=TrialRegistry(cfg.registry_path),
        force=args.forzar,
        shadows=shadows,
        counts=counts,
    )
    print(result.message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
