"""Velas DIARIAS de SPY y del VIX para el tipo de mercado (C30/S36) en paper y real.

El tipo de mercado (tendencia / lateral / pánico) se mide con velas diarias de SPY y del VIX
(``events.regime.MarketTypeEventSource``: eficiencia de 40 sesiones, percentil del VIX de 252...). En vivo el almacén
del motor tiene velas de 1 h (o 15/30 min) y no tiene el VIX, así que con el lector del motor el evento nunca salía y
la ponderación por tipo de mercado no hacía nada.

``DailyContextReader`` cumple ``BarReader``: guarda SPY y ^VIX diarios en su propia carpeta (``<almacén>/contexto_1d``)
y los pone al día desde la fuente (Yahoo diario por defecto) como mucho una vez cada ``refresh_hours``. Point-in-time:
lee con ``PointInTimeReader`` (solo velas con ``available_at <= as_of``) y la ingesta de ``data/`` solo guarda velas
ya cerradas. Un fallo al descargar NUNCA para el motor: se avisa y se sigue con lo guardado (si está viejo, el evento
no sale y el director vota sin ponderar, como antes).
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.contracts import Bar, Instrument
from data.config import DataConfig
from data.ingest import ingest
from data.sources.base import DataSource
from data.store import BarStore, ParquetBackend, PointInTimeReader

SUBFOLDER = "contexto_1d"
RETRY_AFTER = timedelta(minutes=15)  # tras un fallo, no esperar las 6 h: un corte de red de un minuto costaba el día
HISTORY_DAYS = 800  # primera descarga: de sobra para 252 sesiones del VIX + 50 de SPY


class DailyContextReader:
    """Lector de velas diarias de contexto (SPY, ^VIX) que se pone al día solo. Cumple ``BarReader``."""

    def __init__(
        self,
        root: Path,
        instruments: Sequence[Instrument],
        data_config: DataConfig,
        source_factory: Callable[[str, DataConfig], DataSource],
        *,
        source_spec: str = "yahoo",
        refresh_hours: float = 6.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._backend = ParquetBackend(root)
        self.store = BarStore(self._backend)
        self._reader = PointInTimeReader(self.store)
        self._instruments = tuple(instruments)
        self._config = data_config
        self._factory = source_factory
        self._spec = source_spec
        self._every = timedelta(hours=refresh_hours)
        self._clock = clock
        self._next_refresh: datetime | None = None

    def refresh(self) -> None:
        """Descarga lo que falte de cada activo de contexto (nunca lanza: avisa por stderr)."""
        now = self._clock()
        if self._next_refresh is not None and now < self._next_refresh:
            return
        self._next_refresh = now + min(RETRY_AFTER, self._every)
        failed = False
        try:
            source = self._factory(self._spec, self._config)
        except Exception as exc:  # sin fuente se sigue con lo guardado
            print(f"Tipo de mercado: sin fuente {self._spec} ({type(exc).__name__}: {exc})", file=sys.stderr)
            return
        for instrument in self._instruments:
            try:
                bars = self._backend.load(instrument)
                start = bars[-1].timestamp - timedelta(days=5) if bars else now - timedelta(days=HISTORY_DAYS)
                report = ingest(source, instrument, start, now, self.store, self._config, retrieved_at=now)
                if report.cleaning.received == 0:  # yfinance traga los cortes de red y devuelve una tabla vacía
                    raise RuntimeError("la fuente no devolvió ninguna vela")
            except Exception as exc:  # un fallo de descarga no para el motor
                failed = True
                print(
                    f"Tipo de mercado: no se pudo poner al día {instrument.symbol} ({type(exc).__name__}: {exc})",
                    file=sys.stderr,
                )
        if not failed:
            self._next_refresh = now + self._every

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        self.refresh()
        return list(self._reader.latest(instrument, as_of=as_of, count=count))
