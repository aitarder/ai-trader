"""Almacén de velas y lector point-in-time.

Dos piezas:
- ``BarStore``: guarda velas por instrumento. Es **solo de añadir**: una vela ya guardada no se sobrescribe.
  Si el proveedor la "revisa" después, se cuenta como conflicto y se conserva la original, porque es la que
  se conocía en su momento (única excepción: ``rescale``, tras un split en vivo). El formato en disco lo decide un
  *backend* (memoria para tests, Parquet para uso real).
- ``PointInTimeReader``: la ÚNICA forma prevista de leer velas para investigar o simular. Exige un ``as_of``
  (el "ahora" de la simulación), da error si se pide un rango que termina después de ``as_of`` y nunca
  devuelve velas con ``available_at > as_of``. Con ``adjusted=True`` aplica splits y dividendos conocidos en
  ``as_of`` (``data/corporate_actions.py``).
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import re
import sys
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from core.contracts import AssetClass, Bar, Instrument, LookAheadError
from core.files import publish, replace_file, temporary_for
from data.corporate_actions import ADJUSTABLE_CLASSES, CorporateActionSource, adjust_bars, applicable_actions

# Tope de velas en memoria de ``ParquetBackend`` (~300 bytes cada una → ~120 MB como mucho). Cabe de sobra el universo
# del motor en vivo (100 valores x ~3.500 velas de 1 h); una investigación con miles de valores va rotando (LRU).
DEFAULT_CACHE_BARS = 400_000

_Only = Literal["first", "last"]


@dataclass(frozen=True, slots=True)
class WriteResult:
    """Resultado de guardar un lote de velas."""

    added: int
    unchanged: int
    conflicts: int  # misma vela con valores distintos: se conserva la guardada
    moved: int = 0  # de esos conflictos, en cuántos cambia algún precio más de ``RETOUCH`` (no es un retoque normal)


# Lo que puede cambiar un precio cuando el proveedor retoca una vela ya cerrada sin que sea noticia. Medido con la vela
# de 1 día del 28-12-2026 de 442 valores de Yahoo, esa noche y al día siguiente: cambió el volumen en todas, la
# apertura, el máximo o el mínimo en 2 de cada 3 (como mucho un 0,85 %) y el cierre en ninguna.
RETOUCH = 0.01


def _moved(old: Bar, new: Bar) -> bool:
    """¿Cambia algún precio más de ``RETOUCH``?"""
    prices = ((old.open, new.open), (old.high, new.high), (old.low, new.low), (old.close, new.close))
    return any(abs(after - before) > RETOUCH * before for before, after in prices)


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
    archivos a medias si se corta la luz o el proceso. Si aun así un archivo no se puede leer, se aparta (``.roto``) y
    el activo cuenta como si no tuviera velas: se vuelven a bajar. Antes un solo archivo dañado paraba el motor entero.
    """

    _COLUMNS = ("timestamp", "available_at", "open", "high", "low", "close", "volume")

    def __init__(self, root: Path, *, cache_bars: int = DEFAULT_CACHE_BARS) -> None:
        self._root = root
        # Velas ya leídas, por archivo, con la firma del archivo (mtime + tamaño) para notar si otro proceso lo cambia.
        # Sin esto el motor releía y decodificaba el mismo Parquet miles de veces por paso (momentum mira a todos los
        # demás valores): con 99 valores, minutos por paso. Tope ``cache_bars`` (LRU) para cuidar la RAM; 0 = sin caché.
        self._cache_bars = cache_bars
        self._cache: OrderedDict[Path, tuple[tuple[int, int], tuple[Bar, ...]]] = OrderedDict()
        self._cached = 0
        self._lock = threading.Lock()  # las descargas en paralelo escriben archivos distintos a la vez

    @staticmethod
    def _signature(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except FileNotFoundError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _remember(self, path: Path, signature: tuple[int, int], bars: tuple[Bar, ...]) -> None:
        if self._cache_bars <= 0:
            return
        with self._lock:
            old = self._cache.pop(path, None)
            if old is not None:
                self._cached -= len(old[1])
            if len(bars) > self._cache_bars:
                return
            self._cache[path] = (signature, bars)
            self._cached += len(bars)
            while self._cached > self._cache_bars and self._cache:
                _, (_, dropped) = self._cache.popitem(last=False)
                self._cached -= len(dropped)

    def _recall(self, path: Path, signature: tuple[int, int]) -> tuple[Bar, ...] | None:
        with self._lock:
            hit = self._cache.get(path)
            if hit is None or hit[0] != signature:
                return None
            self._cache.move_to_end(path)
            return hit[1]

    def _path(self, instrument: Instrument) -> Path:
        return self._root / instrument.asset_class.value / f"{instrument_file_stem(instrument)}.parquet"

    def load(self, instrument: Instrument) -> list[Bar]:
        path = self._path(instrument)
        signature = self._signature(path)
        if signature is None:
            return []
        cached = self._recall(path, signature)
        if cached is not None:
            return list(cached)
        bars = self._read(path, instrument)
        self._remember(path, signature, tuple(bars))
        return bars

    def last(self, instrument: Instrument) -> Bar | None:
        """Su última vela, sin convertir las demás: la app la pide de cientos de activos a la vez."""
        path = self._path(instrument)
        signature = self._signature(path)
        if signature is None:
            return None
        cached = self._recall(path, signature)
        bars = cached if cached is not None else self._read(path, instrument, only="last")
        return bars[-1] if bars else None

    def _read(self, path: Path, instrument: Instrument, only: _Only | None = None) -> list[Bar]:
        rows = _read_rows(path, self._COLUMNS, only=only)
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
        tmp = temporary_for(path)
        pq.write_table(table, tmp)
        publish(tmp, path)
        signature = self._signature(path)
        if signature is not None:
            self._remember(path, signature, tuple(bars))

    def instruments(self) -> list[Instrument]:
        if not self._root.exists():
            return []
        out: list[Instrument] = []
        for path in sorted(self._root.glob("*/*.parquet")):
            rows = _read_rows(path, ("symbol", "asset_class", "currency", "exchange"), only="first")
            if rows:
                r = rows[0]
                out.append(
                    Instrument(str(r["symbol"]), AssetClass(r["asset_class"]), str(r["currency"]), r["exchange"])
                )
        return out


def _read_rows(path: Path, columns: Sequence[str], *, only: _Only | None = None) -> list[dict[str, Any]]:
    """Filas de un Parquet (o solo la primera o la última). Si está dañado se aparta (``<nombre>.roto``), se avisa y
    cuenta como vacío."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    try:
        table = pq.read_table(path, columns=list(columns))
        if only is not None:
            table = table.slice(0 if only == "first" else max(table.num_rows - 1, 0), 1)
        rows: list[dict[str, Any]] = table.to_pylist()
        return rows
    except (pa.ArrowException, OSError, UnicodeDecodeError) as exc:
        if isinstance(exc, OSError) and exc.errno is not None:
            raise  # no se ha podido abrir (bloqueado por otro programa, permisos): el archivo está bien
        broken = path.with_name(f"{path.name}.roto")
        print(
            f"AVISO: velas dañadas en {path} ({exc}): se apartan en {broken.name} y se vuelven a bajar.",
            file=sys.stderr,
        )
        with contextlib.suppress(OSError):
            replace_file(path, broken)
        return []


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:  # no debería pasar: guardamos siempre con zona UTC
        raise ValueError("fecha sin zona horaria en el almacén")
    return value.astimezone(UTC)


class BarStore:
    """Almacén de solo-añadir sobre un backend."""

    def __init__(self, backend: StorageBackend) -> None:
        self._backend = backend
        self._generation = 0  # sube con cada escritura: el lector sabe que sus velas recordadas ya no valen

    @property
    def generation(self) -> int:
        """Contador de escrituras de este almacén (para cachés de lectura)."""
        return self._generation

    def write(self, bars: Sequence[Bar]) -> WriteResult:
        """Añade velas nuevas; nunca sobrescribe las ya guardadas."""
        by_instrument: dict[Instrument, list[Bar]] = {}
        for bar in bars:
            by_instrument.setdefault(bar.instrument, []).append(bar)

        added = unchanged = conflicts = moved = 0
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
                    moved += _moved(old, bar)
            if changed:
                self._backend.save(instrument, sorted(existing.values(), key=lambda b: b.timestamp))
                self._generation += 1
        return WriteResult(added=added, unchanged=unchanged, conflicts=conflicts, moved=moved)

    def rescale(self, instrument: Instrument, ratio: float, *, before: datetime | None = None) -> int:
        """Pasa las velas guardadas anteriores a ``before`` (``None`` = todas) a las acciones de después de un split:
        precios ÷ ``ratio`` y volumen × ``ratio``. Devuelve cuántas.

        Es la ÚNICA excepción a "solo añadir", y solo para velas en vivo cuya fuente ya ha reescalado su pasado
        (``engine/live_splits.py``). No añade información del futuro: los rendimientos no cambian."""
        if not (math.isfinite(ratio) and ratio > 0):
            raise ValueError(f"ratio de split inválido: {ratio}")
        bars = self._backend.load(instrument)
        old = [b for b in bars if before is None or b.timestamp < before]
        if not old:
            return 0
        scaled = [
            replace(
                b,
                open=b.open / ratio,
                high=b.high / ratio,
                low=b.low / ratio,
                close=b.close / ratio,
                volume=b.volume * ratio,
            )
            for b in old
        ]
        self._backend.save(instrument, [*scaled, *bars[len(old) :]])
        self._generation += 1
        return len(scaled)

    def instruments(self) -> list[Instrument]:
        return self._backend.instruments()

    def last_timestamp(self, instrument: Instrument) -> datetime | None:
        """Cierre de la última vela guardada (sin filtro temporal: para decidir si hay que descargar), o ``None``."""
        bars = self._backend.load(instrument)
        return bars[-1].timestamp if bars else None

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
    ``remember=False``: no guarda en memoria lo leído (para recorrer cientos de activos una vez cada uno).
    """

    def __init__(
        self,
        store: BarStore,
        *,
        adjusted: bool = False,
        actions: CorporateActionSource | None = None,
        remember: bool = True,
    ) -> None:
        if adjusted and actions is None:
            raise ValueError("adjusted=True necesita una fuente de acciones corporativas (actions)")
        if not adjusted and actions is not None:
            raise ValueError("se han pasado acciones corporativas con adjusted=False: no se aplicarían")
        self._store = store
        self._adjusted = adjusted
        self._actions = actions
        self._remember = remember
        # Último resultado de ``_known`` por activo: en un paso se pide el mismo activo con el mismo ``as_of`` muchas
        # veces (momentum compara cada valor con todos los demás). Vale mientras no cambien ``as_of`` ni el almacén.
        self._memo: dict[Instrument, tuple[datetime, int, list[Bar]]] = {}

    @property
    def adjusted(self) -> bool:
        """True si este lector devuelve precios ajustados."""
        return self._adjusted

    def _known(self, instrument: Instrument, as_of: datetime) -> list[Bar]:
        """Velas conocidas en ``as_of`` (ordenadas por cierre), ajustadas si toca. No modificar la lista devuelta."""
        if self._actions is not None:  # con ajustes no se recuerda: las acciones corporativas pueden llegar en el paso
            known = [b for b in self._store._all_bars(instrument) if b.available_at <= as_of]
            if instrument.asset_class not in ADJUSTABLE_CLASSES:
                return known
            return adjust_bars(known, applicable_actions(self._actions, instrument, as_of=as_of))
        generation = self._store.generation
        memo = self._memo.get(instrument)
        if memo is not None and memo[0] == as_of and memo[1] == generation:
            return memo[2]
        known = [b for b in self._store._all_bars(instrument) if b.available_at <= as_of]
        if self._remember:
            self._memo[instrument] = (as_of, generation, known)
        return known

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
