"""Tubería de ingesta: descargar → limpiar → fechar (available_at) → guardar.

Uso desde la terminal (en la carpeta del repo):

    python -m data.ingest --symbol SPY --asset etf --exchange ARCA --source yahoo --start 2015-01-01
    python -m data.ingest --symbol BTC/USDT --asset crypto --currency USDT --source ccxt:kraken --start 2020-01-01
    python -m data.ingest --symbol SPY --asset etf --source csv:ruta/al/archivo.csv --start 2015-01-01
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path

from core.contracts import AssetClass, Instrument
from data.cleaning import CleaningReport, clean, to_bars
from data.config import DataConfig, load_data_config
from data.exchanges import canonical_exchange
from data.sources.base import DataSource
from data.store import BarStore, ParquetBackend, WriteResult


@dataclass(frozen=True, slots=True)
class IngestReport:
    """Qué se descargó, qué se descartó y qué se guardó."""

    instrument: Instrument
    source: str
    retrieved_at: datetime
    cleaning: CleaningReport
    write: WriteResult

    def summary(self) -> str:
        c, w = self.cleaning, self.write
        lines = [
            f"{self.instrument.symbol} ({self.source}) descargado {self.retrieved_at.isoformat(timespec='seconds')}",
            f"  recibidas {c.received} · válidas {c.kept} · inválidas {c.dropped_invalid} · "
            f"sin cerrar o sin cierre definitivo {c.dropped_unclosed} · duplicadas {c.dropped_duplicates} "
            f"({c.conflicting_duplicates} distintas)",
            f"  guardadas nuevas {w.added} · ya existían {w.unchanged} · conflictos con lo guardado {w.conflicts}",
        ]
        if c.suspicious_jumps:
            fechas = ", ".join(d.date().isoformat() for d in c.suspicious_jumps[:5])
            lines.append(f"  AVISO: {len(c.suspicious_jumps)} salto(s) sospechoso(s) (¿split?): {fechas}")
        if c.invalid_examples:
            lines.append(f"  Ejemplos de velas inválidas: {'; '.join(c.invalid_examples)}")
        return "\n".join(lines)


def ingest(
    source: DataSource,
    instrument: Instrument,
    start: datetime,
    end: datetime,
    store: BarStore,
    config: DataConfig,
    *,
    retrieved_at: datetime | None = None,
) -> IngestReport:
    """Descarga ``[start, end]``, limpia, fecha y guarda. ``retrieved_at`` es el momento de la descarga.

    La vela del día solo se guarda si se descarga después de su ``available_at`` (cierre + retraso del tipo de
    activo): una descarga a las 16:05 de Nueva York no trae aún la vela de hoy; aparecerá en la siguiente.
    """
    if retrieved_at is None:
        retrieved_at = datetime.now(UTC)
    raw = source.fetch(instrument, start, end)
    delay = config.delay_for(instrument.asset_class)
    # Solo se guarda una vela descargada después de su available_at: antes su cierre puede ser provisional.
    cleaned, report = clean(raw, retrieved_at=retrieved_at, max_abs_return=config.max_abs_return, settle=delay)
    bars = to_bars(cleaned, instrument, delay)
    written = store.write(bars)
    return IngestReport(instrument, source.name, retrieved_at, report, written)


def build_source(spec: str, config: DataConfig) -> DataSource:
    """``yahoo`` · ``ccxt:<exchange>[:<timeframe>]`` · ``csv:<ruta>``."""
    from data.sources import CcxtSource, CsvSource, YahooSource

    kind, _, rest = spec.partition(":")
    if kind == "yahoo":
        return YahooSource(config.sessions)
    if kind == "ccxt" and rest:
        exchange_id, _, timeframe = rest.partition(":")
        return CcxtSource(exchange_id, timeframe or "1d")
    if kind == "csv" and rest:
        return CsvSource(Path(rest))
    raise ValueError(f"fuente no reconocida: {spec!r} (usa yahoo, ccxt:<exchange> o csv:<ruta>)")


def _day(value: str) -> datetime:
    return datetime.combine(date.fromisoformat(value), time(0), tzinfo=UTC)


def _end_of_day(value: str) -> datetime:
    """Fin del día (UTC) incluido: ``--end 2024-12-31`` debe traer la vela que cierra ese día (21:00 UTC en NY)."""
    return datetime.combine(date.fromisoformat(value), time.max, tzinfo=UTC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Descarga y guarda velas point-in-time.")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--asset", required=True, choices=[a.value for a in AssetClass])
    parser.add_argument("--exchange", default=None)
    parser.add_argument("--currency", default="USD")
    parser.add_argument("--source", required=True, help="yahoo | ccxt:<exchange>[:<timeframe>] | csv:<ruta>")
    parser.add_argument("--start", required=True, type=_day, help="AAAA-MM-DD")
    parser.add_argument("--end", type=_end_of_day, default=None, help="AAAA-MM-DD incluido (por defecto: ahora)")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)

    config = load_data_config(args.config)
    instrument = Instrument(args.symbol, AssetClass(args.asset), args.currency, canonical_exchange(args.exchange))
    store = BarStore(ParquetBackend(config.store_path))
    end: datetime = args.end or datetime.now(UTC)
    report = ingest(build_source(args.source, config), instrument, args.start, end, store, config)
    print(report.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
