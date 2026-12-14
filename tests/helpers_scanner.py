"""Ayudas de los tests del escáner (C25): candidatos falsos y fuentes sin red."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from core.contracts import AssetClass, Instrument
from data.models import DataSourceUnavailableError
from scanner.model import Candidate, ScannerConfig

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)  # 07:00 en Nueva York: antes de la apertura
PREV_CLOSE = datetime(2026, 12, 11, 21, 0, tzinfo=UTC)


def inst(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.STOCK, "USD", None)


def cand(symbol: str, **kw: float | datetime | None) -> Candidate:
    base: dict[str, object] = {
        "as_of": PREV_CLOSE,
        "price": 50.0,
        "avg_dollar_volume": 50e6,
        "volume_ratio": 1.0,
        "momentum": 0.02,
        "atr_pct": 0.025,
        "gap_pct": 0.0,
        "spread_pct": None,
    }
    base.update(kw)
    return Candidate(inst(symbol), **base)  # type: ignore[arg-type]


def config(tmp_path: Path, **raw: object) -> ScannerConfig:
    data: dict[str, object] = {
        "enabled": True,
        "state_path": str(tmp_path / "scanner.json"),
        "log_path": str(tmp_path / "log.jsonl"),
        "max_picks": 3,
        "reserved_lines": 10,
    }
    data.update(raw)
    return ScannerConfig.from_dict(data)


class FakeSymbols:
    def __init__(self, symbols: Sequence[str], fail: bool = False) -> None:
        self.names = list(symbols)
        self.fail = fail

    def symbols(self, now: datetime) -> list[Instrument]:
        if self.fail:
            raise DataSourceUnavailableError("IBKR caído")
        return [inst(s) for s in self.names]


class FakeCandidates:
    """Devuelve los candidatos fijados; ``by_call`` permite cambiarlos en cada llamada."""

    def __init__(self, cands: Sequence[Candidate]) -> None:
        self.cands = list(cands)
        self.calls = 0
        self.fail = False

    def candidates(self, instruments: Sequence[Instrument], now: datetime, config: ScannerConfig) -> list[Candidate]:
        self.calls += 1
        if self.fail:
            raise DataSourceUnavailableError("Yahoo caído")
        wanted = {i.symbol for i in instruments}
        return [c for c in self.cands if c.instrument.symbol in wanted]
