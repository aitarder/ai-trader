"""Orquestación: descargar → validar esquema → guardar → control de calidad."""
from __future__ import annotations

import logging
from dataclasses import dataclass

import pandas as pd

from data.calendar import get_calendar
from data.providers.base import DataProvider, ProviderError
from data.quality import QualityConfig, QualityReport, check
from data.store import ParquetStore

log = logging.getLogger(__name__)


@dataclass
class IngestResult:
    symbol: str
    report: QualityReport | None
    n_revisions: int = 0
    error: str | None = None


def last_complete_session(exchange: str = "XNYS",
                          now: pd.Timestamp | None = None) -> pd.Timestamp:
    """Última sesión ya cerrada. Nunca ingerimos la barra del día en curso (incompleta)."""
    cal = get_calendar(exchange)
    now = now or pd.Timestamp.now(tz="UTC")
    closes = cal.schedule["close"]
    done = closes[closes <= now]
    last: pd.Timestamp = pd.Timestamp(done.index[-1])
    return last.tz_localize(None) if last.tzinfo is not None else last


def ingest(provider: DataProvider, store: ParquetStore, symbols: list[str],
           start: pd.Timestamp, end: pd.Timestamp | None = None,
           qcfg: QualityConfig | None = None) -> list[IngestResult]:
    qcfg = qcfg or QualityConfig()
    end = min(end, last_complete_session(qcfg.exchange)) if end is not None \
        else last_complete_session(qcfg.exchange)
    results: list[IngestResult] = []
    for sym in symbols:
        try:
            data = provider.fetch_daily(sym, start, end, qcfg.exchange)
        except ProviderError as e:
            log.error("%s", e)
            results.append(IngestResult(sym, None, error=str(e)))
            continue
        revisions = store.write(data)
        full = store.load(sym)
        rep = check(full, store.load_actions(sym), qcfg)
        results.append(IngestResult(sym, rep, n_revisions=len(revisions)))
        log.info("%s", rep.summary())
    return results
