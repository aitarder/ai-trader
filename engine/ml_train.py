"""Reentreno del director con ML (S20): ``python -m engine.ml_train [--diario RUTA] [--forzar]``.

Lee el diario del motor (``config/engine`` → ``journal_path``), y si toca (ciclo de ``config/ml`` y mínimo de
operaciones) valida y guarda una versión nueva del modelo de pesos. El motor la usa en el siguiente arranque solo si
está aprobada. Pensado para lanzarlo con el Programador de tareas o cron, fuera del horario de mercado.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from engine.journal import read_journal
from engine.runner import EngineConfig
from portfolio.ml_weights import MLConfig, ModelStore, retrain
from validation.trial_registry import TrialRegistry


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.ml_train", description=__doc__.splitlines()[0])
    parser.add_argument("--diario", type=Path, default=None, help="diario JSONL (por defecto, el de config/engine)")
    parser.add_argument("--forzar", action="store_true", help="reentrenar aunque no haya pasado el ciclo")
    args = parser.parse_args(argv)
    cfg = MLConfig.from_config()
    if not cfg.enabled:
        print("El ML está apagado (config/ml: enabled: false).")
        return 0
    path = args.diario or EngineConfig.from_config().journal_path
    if path is None or not path.exists():
        print(f"No hay diario en {path}: el motor aún no ha operado.", file=sys.stderr)
        return 2
    journal = read_journal(path)
    cfg.registry_path.parent.mkdir(parents=True, exist_ok=True)
    result = retrain(
        journal.decisions,
        journal.fills,
        cfg,
        datetime.now(UTC),
        store=ModelStore.load(cfg.model_path),
        registry=TrialRegistry(cfg.registry_path),
        force=args.forzar,
    )
    print(result.message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
