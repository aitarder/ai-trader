"""Varios marcos temporales a la vez: velas de 15 min, 30 min, 1 h y 1 día en el mismo motor (decisión #47).

Cada activo opera en UN marco (el de su fuente: ``yahoo:15m``, ``yahoo:30m``, ``yahoo:1h``...): el motor ya decide
sobre cada activo cuando llega una vela NUEVA suya, así que un activo de 15 min decide cada 15 min y uno de 1 h cada
hora, con las mismas estrategias, el mismo director y el mismo ``risk/``. Un mismo activo nunca opera en dos marcos a
la vez (sería una sola posición con dos opiniones que se pisan).

Dos piezas:

1. :func:`scanner_source_for`: con ``realtime.scanner_timeframes`` (p. ej. ``[15m, 30m, 1h]``) cada valor del escáner
   recibe un marco FIJO según su símbolo (un resumen CRC32, igual en cada arranque y en cada máquina). Así un símbolo
   no cambia de marco de un día a otro y sus velas nunca se mezclan, y los marcos reciben un reparto parecido de
   valores para comparar su rendimiento con el diario. ``1d`` es opcional: con ``[1d]`` todo el escáner decide una vez
   al día, tras el cierre, y la orden entra en la apertura siguiente.
2. :class:`TimeframeRoutedBackend`: guarda las velas de cada marco en su propia carpeta. Las de 1 h siguen en la raíz
   del almacén de siempre; las demás van a ``<raíz>/marco_15m``, ``<raíz>/marco_30m`` y ``<raíz>/marco_1d``. Así un
   símbolo que ayer iba en 1 h y hoy va en 15 min no mezcla velas en el mismo archivo (las medias, el ATR y Monte
   Carlo cuentan velas: mezclarlas los rompería sin avisar). Un activo fijo con ``yahoo`` a secas también es diario,
   pero sigue en la raíz, donde siempre ha estado su historia.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Protocol

from core.contracts import Bar, Instrument
from data.intraday import SESSION_TIMEFRAMES
from data.store import DEFAULT_CACHE_BARS, BarStore, ParquetBackend, PointInTimeReader, StorageBackend

DAILY_FRAME = "1d"
SCANNER_TIMEFRAMES = (*SESSION_TIMEFRAMES, DAILY_FRAME)  # marcos que puede llevar un valor del escáner
# Marcos con carpeta propia. 1 h se queda en la raíz: es el almacén que ya tenía el motor (S24).
SUBFOLDER_TIMEFRAMES = ("15m", "30m", DAILY_FRAME)


def subfolder(root: Path, timeframe: str) -> Path:
    """Carpeta de las velas de ``timeframe`` dentro del almacén (``marco_15m``, ``marco_30m``, ``marco_1d``)."""
    return root / f"marco_{timeframe}"


def source_frame(spec: str) -> str | None:
    """Marco del escáner de una fuente (``yahoo:15m`` → ``15m``, ``yahoo:1d`` → ``1d``). ``None`` si es cripto, csv o
    ``yahoo`` a secas: velas diarias de un activo fijo, que no se reparten y se guardan en la raíz."""
    kind, _, rest = spec.partition(":")
    if kind == "yahoo":
        frame = rest
    elif kind == "ibkr":
        frame = rest or "1h"
    else:
        return None
    return frame if frame in SCANNER_TIMEFRAMES else None


def bar_frame(spec: str) -> str | None:
    """Velas de cualquier fuente, también diaria o cripto (``yahoo`` → ``1d``, ``ccxt:kraken:4h`` → ``4h``)."""
    kind, _, rest = spec.partition(":")
    if kind == "ccxt":
        return rest.partition(":")[2] or "1d"
    return rest or {"yahoo": "1d", "ibkr": "1h"}[kind] if kind in ("yahoo", "ibkr") else None


def parse_timeframes(raw: object) -> tuple[str, ...]:
    """Valida ``realtime.scanner_timeframes``: lista o texto con comas de ``15m``, ``30m``, ``1h`` y ``1d``."""
    if raw is None or raw == "" or raw == []:
        return ()
    items: list[str]
    if isinstance(raw, str):
        items = [p.strip() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, list | tuple):
        items = [str(p).strip() for p in raw]
    else:
        raise ValueError(f"live.realtime.scanner_timeframes debe ser una lista, recibido {raw!r}")
    for item in items:
        if item not in SCANNER_TIMEFRAMES:
            raise ValueError(
                f"live.realtime.scanner_timeframes: marco no soportado {item!r} (usa {sorted(SCANNER_TIMEFRAMES)})"
            )
    if len(set(items)) != len(items):
        raise ValueError("live.realtime.scanner_timeframes tiene marcos repetidos")
    return tuple(items)


def frame_for_symbol(symbol: str, timeframes: Sequence[str]) -> str:
    """Marco fijo de un símbolo: el mismo siempre (CRC32 del símbolo en mayúsculas), repartido entre ``timeframes``."""
    if not timeframes:
        raise ValueError("hace falta al menos un marco")
    return timeframes[zlib.crc32(symbol.upper().encode()) % len(timeframes)]


def scanner_source_for(instrument: Instrument, base_source: str, timeframes: Sequence[str]) -> str:
    """Fuente de un valor del escáner: ``base_source`` con el marco que le toca (sin marcos, ``base_source`` tal cual).

    ``yahoo:1h`` + ``[15m, 30m, 1h]`` → ``yahoo:15m``, ``yahoo:30m`` o ``yahoo:1h`` según el símbolo. Solo se reparte
    con fuentes de bolsa (``yahoo``/``ibkr``); cripto y divisas van con su fuente de siempre. Las velas diarias salen
    siempre de Yahoo: la fuente de IBKR solo da velas de dentro de la sesión.
    """
    kind = base_source.partition(":")[0]
    if not timeframes or kind not in ("yahoo", "ibkr") or source_frame(base_source) is None:
        return base_source
    frame = frame_for_symbol(instrument.symbol, timeframes)
    return f"{'yahoo' if frame == DAILY_FRAME else kind}:{frame}"


class _HasSource(Protocol):
    @property
    def instrument(self) -> Instrument: ...

    @property
    def source(self) -> str: ...


class TimeframeRoutedBackend:
    """``StorageBackend`` que manda cada activo a la carpeta de su marco (ver el docstring del módulo).

    El reparto sale del universo vigente (:meth:`set_assets`, el motor lo llama cada vez que cambia). Un activo fuera
    del universo (p. ej. el VIX de referencia) se lee y guarda en la raíz, como siempre.
    """

    def __init__(self, root: Path, *, backends: Mapping[str, StorageBackend] | None = None) -> None:
        self.root = root
        self._backends: dict[str, StorageBackend] = (
            dict(backends)
            if backends is not None
            else {
                "": ParquetBackend(root),
                **{tf: ParquetBackend(subfolder(root, tf)) for tf in SUBFOLDER_TIMEFRAMES},
            }
        )
        self._route: dict[Instrument, str] = {}

    def set_assets(self, assets: Iterable[_HasSource]) -> None:
        """Reparte el universo: cada activo a la carpeta del marco de su fuente."""
        route: dict[Instrument, str] = {}
        for asset in assets:
            frame = source_frame(asset.source)
            if frame in SUBFOLDER_TIMEFRAMES:
                route[asset.instrument] = frame
        self._route = route

    def frame_of(self, instrument: Instrument) -> str:
        """Carpeta del activo: ``"15m"``, ``"30m"``, ``"1d"`` o ``""`` (la raíz: 1 h y activos fijos diarios)."""
        return self._route.get(instrument, "")

    def _backend(self, instrument: Instrument) -> StorageBackend:
        return self._backends[self.frame_of(instrument)]

    def load(self, instrument: Instrument) -> list[Bar]:
        return self._backend(instrument).load(instrument)

    def save(self, instrument: Instrument, bars: Sequence[Bar]) -> None:
        self._backend(instrument).save(instrument, bars)

    def instruments(self) -> list[Instrument]:
        """Los activos con velas en SU carpeta (un activo de 15 min con velas viejas de 1 h en la raíz no cuenta)."""
        out: list[Instrument] = []
        for frame, backend in self._backends.items():
            out.extend(i for i in backend.instruments() if self.frame_of(i) == frame)
        return out


class AnyFrameBackend:
    """Solo lectura para la app: de las carpetas del almacén (la raíz y las ``marco_*``) da las velas de la que tenga la
    vela más reciente del activo (la del marco en que opera ahora).

    La app no sabe en qué marco opera hoy cada valor del escáner; así sus gráficos y su análisis siguen viendo las
    velas de todos los activos del motor.
    """

    def __init__(self, root: Path, *, cache_bars: int = DEFAULT_CACHE_BARS) -> None:
        self.root = root
        folders = [root, *(subfolder(root, tf) for tf in SUBFOLDER_TIMEFRAMES)]
        self._backends = [ParquetBackend(folder, cache_bars=cache_bars) for folder in folders]

    def load(self, instrument: Instrument) -> list[Bar]:
        best: list[Bar] = []
        for backend in self._backends:
            bars = backend.load(instrument)
            if bars and (not best or bars[-1].timestamp > best[-1].timestamp):
                best = bars
        return best

    def last(self, instrument: Instrument) -> Bar | None:
        """La última vela de :meth:`load`, sin leer las demás."""
        found = [bar for backend in self._backends if (bar := backend.last(instrument)) is not None]
        return max(found, key=lambda bar: bar.timestamp, default=None)

    def save(self, instrument: Instrument, bars: Sequence[Bar]) -> None:
        raise PermissionError("AnyFrameBackend es solo de lectura")

    def instruments(self) -> list[Instrument]:
        seen: dict[Instrument, None] = {}
        for backend in self._backends:
            for instrument in backend.instruments():
                seen.setdefault(instrument, None)
        return list(seen)


def journal_reader(root: Path) -> PointInTimeReader:
    """Velas de cualquier activo del diario, siga o no en la lista de hoy, en el marco en que operaba.

    Para aprender de decisiones pasadas: el lector del motor solo sabe la carpeta de los valores de HOY, y los de 15 y
    30 min que ya habían salido de la lista parecían no tener velas. No guarda nada en memoria entre un activo y otro:
    con el tiempo son cientos y a la Surface le sobra poca RAM."""
    return PointInTimeReader(BarStore(AnyFrameBackend(root, cache_bars=0)), remember=False)
