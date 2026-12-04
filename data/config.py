"""Carga de ``config/data.yaml`` (parámetros de la capa de datos, nunca en el código)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import yaml

from data.quality import QualityConfig
from data.splits import SplitSpec


@dataclass(frozen=True)
class DataConfig:
    storage_root: Path
    exchange: str
    symbols: tuple[str, ...]
    start: pd.Timestamp
    split: SplitSpec
    quality: QualityConfig


def load_config(path: str | Path = "config/data.yaml") -> DataConfig:
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    root = Path(raw["storage"]["root"])
    if not root.is_absolute():
        root = p.resolve().parent.parent / root
    u, s, q = raw["universe"], raw["splits"], raw.get("quality", {})
    return DataConfig(
        storage_root=root,
        exchange=u["exchange"],
        symbols=tuple(u["symbols"]),
        start=pd.Timestamp(u["start"]),
        split=SplitSpec(train_end=pd.Timestamp(s["train_end"]),
                        validation_end=pd.Timestamp(s["validation_end"]),
                        embargo_days=int(s["embargo_days"])),
        quality=QualityConfig(exchange=u["exchange"], **q),
    )
