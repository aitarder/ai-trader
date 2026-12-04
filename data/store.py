"""Almacén de velas y lector point-in-time.

Dos piezas:
- ``BarStore``: guarda velas por instrumento. Es **solo de añadir**: una vela ya guardada no se sobrescribe.
  Si el proveedor la "revisa" después, se cuenta como conflicto y se conserva la original, porque es la que
  se conocía en su momento. El formato en disco lo decide un *backend* (memoria para tests, Parquet para uso real).
- ``PointInTimeReader``: la ÚNICA forma prevista de leer velas para investigar o simular. Exige un ``as_of``
  (el "ahora" de la simulación), da error si se pide un rango que termina después de ``as_of`` y nunca
  devuelve velas con ``available_at > as_of``. Con ``adjusted=True`` aplica splits y dividendos conocidos en
  ``as_of`` (``data/corporate_actions.py``).
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from core.contracts import AssetClass, Bar, Instrument, LookAheadError
from data.corporate_actions import ADJUSTABLE_CLASSES, CorporateActionSource, adjust_bars, applicable_actions


@dataclass(frozen=True, slots=True)
class WriteResult:
    """Resultado de guardar un lote de velas."""

    added: int
    unchanged: int
    conflicts: int  # misma vela con valores distintos: se conserva la guardada


class StorageBackend(Protocol):
    """Lee y escribe todas las velas de un instrumento."""

    def load(self, instrument: Instrument) -> list[Bar]: ...

    def save(self, instrument: Instrument, bars: Sequence[Bar]) -> None: ...

    def instruments(self) -> list[Instrument]: ...


class MemoryBackend:
    """Backend en memoria (tests y prototipos)."""

    def __init__(self) -> None:
        self._data: dict[Instrument, list[Bar]] = {}

    def load(self, instrument: Instrument) -> list[Bar]:
        return list(self._data.get(instrument, []))

    def save(self, instrument: Instrument, bars: Sequence[Bar]) -> None:
        self._data[instrument] = list(bars)

    def instruments(self) -> list[Instrument]:
        return list(self._data)


def instrument_file_stem(instrument: Instrument) -> str:
    """Nombre de archivo seguro y único: ``BTC/USDT`` → ``BTC_USDT__<hash>``.

    El hash evita que dos instrumentos distintos (``BTC/USDT`` y ``BTC_USDT``, o el mismo símbolo en dos
    mercados) acaben en el mismo archivo.
    """
    key = "|".join((instrument.symbol, instrument.asset_class.value, instrument.currency, instrument.exchange or ""))
    digest = hashlib.sha256(key.encode()).hexdigest()[:10]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", instrument.symbol)
    return f"{safe}__{digest}"


class ParquetBackend:
    """Un archivo Parquet por instrumento: ``<raíz>/<tipo_de_activo>/<símbolo>__<hash>.parquet``.

    Parquet se lee directamente desde DuckDB o Polars para análisis. Necesita ``pyarrow``
    (``pip install -e ".[data]"``). La escritura es atómica (archivo temporal + renombrado) para no dejar
    archivos a medias si se corta la luz o el proceso.
    """

    _COLUMNS = ("timestamp", "available_at", "open", "high", "low", "close", "volume")

    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, instrument: Instrument) -> Path:
        return self._root / instrument.asset_class.value / f"{instrument_file_stem(instrument)}.parquet"

    def load(self, instrument: Instrument) -> list[Bar]:
        path = self._path(instrument)
        if not path.exists():
            return []
        import pyarrow.parquet as pq

        rows: list[dict[str, Any]] = pq.read_table(path, columns=list(self._COLUMNS)).to_pylist()
        return [
            Bar(
                instrument=instrument,
                timestamp=_as_utc(r["timestamp"]),
                available_at=_as_utc(r["available_at"]),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
            )
            for r in rows
        ]

    def save(self, instrument: Instrument, bars: Sequence[Bar]) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        ts_type = pa.timestamp("us", tz="UTC")
        n = len(bars)
        table = pa.table(
            {
                "timestamp": pa.array([b.timestamp for b in bars], type=ts_type),
                "available_at": pa.array([b.available_at for b in bars], type=ts_type),
                "open": pa.array([b.open for b in bars], type=pa.float64()),
                "high": pa.array([b.high for b in bars], type=pa.float64()),
                "low": pa.array([b.low for b in bars], type=pa.float64()),
                "close": pa.array([b.close for b in bars], type=pa.float64()),
                "volume": pa.array([b.volume for b in bars], type=pa.float64()),
                "symbol": pa.array([instrument.symbol] * n, type=pa.string()),
                "asset_class": pa.array([instrument.asset_class.value] * n, type=pa.string()),
                "currency": pa.array([instrument.currency] * n, type=pa.string()),
                "exchange": pa.array([instrument.exchange] * n, type=pa.string()),
            }
        )
        path = self._path(instrument)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".parquet.tmp")
        pq.write_table(table, tmp)
        os.replace(tmp, path)

    def instruments(self) -> list[Instrument]:
        if not self._root.exists():
            return []
        import pyarrow.parquet as pq

        out: list[Instrument] = []
        for path in sorted(self._root.glob("*/*.parquet")):
            meta = pq.read_table(path, columns=["symbol", "asset_class", "currency", "exchange"]).slice(0, 1)
            rows: list[dict[str, Any]] = meta.to_pylist()
            if rows:
                r = rows[0]
                out.append(
                    Instrument(str(r["symbol"]), AssetClass(r["asset_class"]), str(r["currency"]), r["exchange"])
                )
        return out


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:  # no debería pasar: guardamos siempre con zona UTC
        raise ValueError("fecha sin zona horaria en el almacén")
    return value.astimezone(UTC)


class BarStore:
    """Almacén de solo-añadir sobre un backend."""

    def __init__(self, backend: StorageBackend) -> None:
        self._backend = backend

    def write(self, bars: Sequence[Bar]) -> WriteResult:
        """Añade velas nuevas; nunca sobrescribe las ya guardadas."""
        by_instrument: dict[Instrument, list[Bar]] = {}
        for bar in bars:
            by_instrument.setdefault(bar.instrument, []).append(bar)

        added = unchanged = conflicts = 0
        for instrument, new_bars in by_instrument.items():
            existing = {b.timestamp: b for b in self._backend.load(instrument)}
            changed = False
            for bar in new_bars:
                old = existing.get(bar.timestamp)
                if old is None:
                    existing[bar.timestamp] = bar
                    added += 1
                    changed = True
                elif old == bar:
                    unchanged += 1
                else:
                    conflicts += 1
            if changed:
                self._backend.save(instrument, sorted(existing.values(), key=lambda b: b.timestamp))
        return WriteResult(added=added, unchanged=unchanged, conflicts=conflicts)

    def instruments(self) -> list[Instrument]:
        return self._backend.instruments()

    def _all_bars(self, instrument: Instrument) -> list[Bar]:
        """Acceso sin filtro temporal. Solo para ``PointInTimeReader`` y tareas de mantenimiento."""
        return self._backend.load(instrument)


class PointInTimeReader:
    """Lectura con reloj: solo devuelve lo que se conocía en ``as_of``.

    ``adjusted=False`` (por defecto): precios reales, sin ajustar. Es lo que debe usar el broker/simulador para
    ejecutar y valorar posiciones.
    ``adjusted=True``: precios ajustados por splits y dividendos con la información conocida en ``as_of``
    (necesita ``actions``). Es lo que deben ver estrategias y director: sin esto un split parece un desplome.
    La vela más reciente sale con su precio real; solo cambian las anteriores a cada ex-date (detalles y la única
    excepción en ``data/corporate_actions.py``).
    """

    def __init__(
        self, store: BarStore, *, adjusted: bool = False, actions: CorporateActionSource | None = None
    ) -> None:
        if adjusted and actions is None:
            raise ValueError("adjusted=True necesita una fuente de acciones corporativas (actions)")
        if not adjusted and actions is not None:
            raise ValueError("se han pasado acciones corporativas con adjusted=False: no se aplicarían")
        self._store = store
        self._adjusted = adjusted
        self._actions = actions

    @property
    def adjusted(self) -> bool:
        """True si este lector devuelve precios ajustados."""
        return self._adjusted

    def _known(self, instrument: Instrument, as_of: datetime) -> list[Bar]:
        """Velas conocidas en ``as_of`` (ordenadas por cierre), ajustadas si toca."""
        known = [b for b in self._store._all_bars(instrument) if b.available_at <= as_of]
        if self._actions is None or instrument.asset_class not in ADJUSTABLE_CLASSES:
            return known
        return adjust_bars(known, applicable_actions(self._actions, instrument, as_of=as_of))

    def bars(self, instrument: Instrument, start: datetime, end: datetime, *, as_of: datetime) -> list[Bar]:
        """Velas con cierre en ``[start, end]`` y ``available_at <= as_of``, ordenadas por cierre.

        Lanza ``LookAheadError`` si ``end > as_of``: pedir datos posteriores al "ahora" es un error de
        programación, no algo que se deba ignorar en silencio. Con ``adjusted=True`` el ajuste usa lo conocido
        en ``as_of`` (no en ``end``).
        """
        for name, value in (("start", start), ("end", end), ("as_of", as_of)):
            if value.tzinfo is None:
                raise ValueError(f"{name} debe llevar zona horaria")
        if start > end:
            raise ValueError("start no puede ser posterior a end")
        if end > as_of:
            raise LookAheadError(f"se piden velas hasta {end.isoformat()} pero el ahora es {as_of.isoformat()}")
        return [b for b in self._known(instrument, as_of) if start <= b.timestamp <= end]

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        """Las ``count`` últimas velas conocidas en ``as_of`` (para alimentar a las estrategias)."""
        if count <= 0:
            raise ValueError("count debe ser positivo")
        if as_of.tzinfo is None:
            raise ValueError("as_of debe llevar zona horaria")
        return self._known(instrument, as_of)[-count:]
