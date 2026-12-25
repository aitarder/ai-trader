"""Velas de 15 min, 30 min y 1 h hechas en directo con las operaciones de Finnhub; Yahoo, de respaldo automático.

Una vela de Yahoo se da por buena 5 min después de cerrar (``intraday.availability_margin_minutes``) y hay que bajarlas
valor a valor. Con las operaciones en directo, la vela está hecha segundos después de cerrar y se decide ya.

Una vela en directo solo se usa si se cumple TODO; si no, ese valor sigue con Yahoo como siempre, sin hacer nada:

1. **Entera**: suscrito antes de que empezara, sin ningún corte en medio, y ya han llegado operaciones posteriores a su
   cierre (de cualquier valor), que es la prueba de que no falta nada por el camino.
2. **Sin hueco**: el almacén ya tiene la vela anterior. Tras un corte, las que faltan las trae Yahoo.
3. **De fiar**: las últimas velas en directo de ese valor cuadran con las de Yahoo en apertura, máximo, mínimo y cierre
   (``tolerance_pct``). Hasta tener ``min_checks`` iguales no se usa ninguna, y a la primera que no cuadre se vuelve a
   Yahoo y se empieza de cero. Se sigue comprobando cada ``check_minutes``, después de decidir.

La última vela del día (la de la subasta de cierre) es siempre de Yahoo: su cierre oficial llega más tarde.

**Volumen.** El canal gratuito puede traer solo una parte de las operaciones del mercado. Mezclar ese volumen con el de
Yahoo rompería a las estrategias que lo comparan con el de otros días, así que se divide por la parte que ha venido
trayendo ese valor (mediana de sus comprobaciones). Es una ESTIMACIÓN; los precios no se tocan nunca.

Point-in-time: ``available_at`` es el cierre + ``settle_seconds`` y nunca se entrega antes. Lo guardado no se cambia
cuando después llega la de Yahoo: es lo que vio el motor al decidir.
"""

from __future__ import annotations

import contextlib
import json
import math
import threading
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Protocol

from core.contracts import AssetClass, Bar, Instrument
from core.files import read_text, write_text
from core.market_calendar import NEW_YORK, UsMarketCalendar
from data.intraday import SESSION_TIMEFRAMES
from data.models import RawBar
from data.sessions import SessionCalendar
from data.sources.base import DataSource
from execution.finnhub_stream import MAX_SYMBOLS, FinnhubStream, Trade

KEEP = timedelta(hours=3)  # minutos guardados: más que la vela más larga
KEEP_BUILT = timedelta(days=1)
LEAD = timedelta(minutes=10)  # se conecta un poco antes de abrir, para tener entera la primera vela
CHECKS_KEPT = 12
MEMORY = timedelta(days=14)  # lo comprobado hace más ya no dice nada de cómo llega hoy ese valor
OUTAGE = timedelta(minutes=5)  # un corte más corto no se avisa
SPIKE = 0.003  # una operación suelta así de lejos de la anterior y la siguiente es un precio atrasado o un error


@dataclass(frozen=True, slots=True)
class LiveBarsConfig:
    """Sección ``live_bars`` de ``config/live``. Sin ``FINNHUB_API_KEY`` no hace nada aunque esté encendida."""

    enabled: bool = True
    max_symbols: int = MAX_SYMBOLS
    settle_seconds: float = 12.0
    tolerance_pct: float = 0.0015
    min_checks: int = 3
    check_minutes: float = 60.0
    min_trades: int = 20

    def __post_init__(self) -> None:
        if not 1 <= self.max_symbols <= MAX_SYMBOLS:
            raise ValueError(f"live.live_bars: max_symbols debe estar entre 1 y {MAX_SYMBOLS} (plan gratis de Finnhub)")
        if not 1 <= self.settle_seconds <= 300:
            raise ValueError("live.live_bars: settle_seconds debe estar entre 1 y 300")
        if not 0 < self.tolerance_pct <= 0.02:
            raise ValueError("live.live_bars: tolerance_pct debe ser mayor que 0 y como mucho 0.02")
        if not 1 <= self.min_checks <= CHECKS_KEPT:
            raise ValueError(f"live.live_bars: min_checks debe estar entre 1 y {CHECKS_KEPT}")
        if self.check_minutes < 0 or self.min_trades < 1:
            raise ValueError("live.live_bars: check_minutes no puede ser negativo y min_trades debe ser al menos 1")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> LiveBarsConfig:
        if data is None:
            return cls()
        if not isinstance(data, Mapping):
            raise ValueError("live.live_bars debe ser un bloque de claves")
        base = cls()
        enabled = data.get("enabled", base.enabled)
        if not isinstance(enabled, bool):
            raise ValueError(f"live.live_bars.enabled debe ser true o false, recibido {enabled!r}")
        return cls(
            enabled=enabled,
            max_symbols=int(data.get("max_symbols", base.max_symbols)),
            settle_seconds=float(data.get("settle_seconds", base.settle_seconds)),
            tolerance_pct=float(data.get("tolerance_pct", base.tolerance_pct)),
            min_checks=int(data.get("min_checks", base.min_checks)),
            check_minutes=float(data.get("check_minutes", base.check_minutes)),
            min_trades=int(data.get("min_trades", base.min_trades)),
        )


def wire(instrument: Instrument) -> str:
    """Símbolo como lo escribe Finnhub: las clases de acción llevan punto (``BRK-B`` y ``BRK B`` → ``BRK.B``)."""
    return instrument.symbol.replace("-", ".").replace(" ", ".")


@dataclass(slots=True)
class _Minute:
    """Resumen de un minuto de un valor (guardar cada operación llenaría la memoria de la Surface)."""

    open: float
    high: float
    low: float
    close: float
    first: float
    last: float
    volume: float = 0.0
    trades: int = 0

    def add(self, price: float, at: float) -> None:
        self.high, self.low = max(self.high, price), min(self.low, price)
        if at < self.first:
            self.open, self.first = price, at
        if at >= self.last:
            self.close, self.last = price, at


@dataclass(slots=True)
class _Symbol:
    since: datetime | None = None  # suscrito sin cortes desde entonces
    minutes: dict[int, _Minute] = field(default_factory=dict)
    good: float | None = None  # última operación aceptada
    pending: Trade | None = None  # la siguiente dirá si es un precio suelto
    built: dict[datetime, RawBar] = field(default_factory=dict)  # cierre → vela sin ajustar el volumen
    compared: set[datetime] = field(default_factory=set)
    coverage: deque[float] = field(default_factory=lambda: deque(maxlen=CHECKS_KEPT))
    matches: int = 0  # seguidas
    asked: datetime | None = None  # última comprobación con Yahoo


class Stream(Protocol):
    error: str | None

    def set_symbols(self, symbols: Iterable[str]) -> None: ...

    def start(self) -> None: ...

    def close(self) -> None: ...


class LiveBars:
    """Hace las velas, lleva la cuenta de si son de fiar y se las da al motor. Segura entre hilos."""

    def __init__(
        self,
        config: LiveBarsConfig,
        sessions: SessionCalendar,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        calendar: UsMarketCalendar | None = None,
        path: Path | None = None,
    ) -> None:
        self.config = config
        self._path = path  # lo comprobado con Yahoo, para no empezar de cero en cada reinicio
        self.stream: Stream | None = None
        self._sessions = sessions
        self._clock = clock
        self._calendar = calendar or UsMarketCalendar()
        self._settle = timedelta(seconds=config.settle_seconds)
        self._lock = threading.RLock()
        self._symbols: dict[str, _Symbol] = {}
        self._frames: dict[Instrument, str] = {}
        self._latest = 0.0  # hora de la operación más reciente de cualquier valor
        self._down_since: datetime | None = None
        self._said_down = False
        self._said_active = False
        self._mismatches: list[str] = []
        self._load()

    # --- qué valores -------------------------------------------------------------------------------------------------

    def set_assets(self, assets: Iterable[tuple[Instrument, str | None]]) -> None:
        """``(activo, marco)`` del universo. Con más de los permitidos, primero los marcos cortos: 5 min de adelanto
        son un tercio de una vela de 15 min y una doceava parte de una de 1 h."""
        usable = [(i, f) for i, f in assets if f in SESSION_TIMEFRAMES and self._new_york_stock(i)]
        usable.sort(key=lambda item: SESSION_TIMEFRAMES[str(item[1])])  # estable: respeta el orden del universo
        with self._lock:
            self._frames = {i: str(f) for i, f in usable[: self.config.max_symbols]}
            names = [wire(i) for i in self._frames]
        if self.stream is not None:
            self.stream.set_symbols(names)

    def _new_york_stock(self, instrument: Instrument) -> bool:
        return (
            instrument.asset_class in (AssetClass.STOCK, AssetClass.ETF)
            and instrument.currency == "USD"
            and self._sessions.close_for(instrument).timezone == NEW_YORK
        )

    def session_near(self) -> bool:
        """¿Hace falta la conexión ahora? Desde un poco antes de abrir hasta el cierre."""
        now = self._clock()
        session = self._calendar.session(self._calendar.local_day(now))
        return session is not None and session[0] - LEAD <= now < session[1]

    # --- lo que llega del cable (hilo de Finnhub) --------------------------------------------------------------------

    def on_subscribed(self, symbol: str) -> None:
        with self._lock:
            state = self._symbols.setdefault(symbol, _Symbol())
            self._cut(state)
            state.since = self._clock()

    def on_down(self) -> None:
        with self._lock:
            for state in self._symbols.values():
                self._cut(state)

    @staticmethod
    def _cut(state: _Symbol) -> None:
        state.since = state.good = state.pending = None
        state.minutes.clear()

    def on_trades(self, trades: Sequence[Trade]) -> None:
        with self._lock:
            for trade in trades:
                state = self._symbols.get(trade.symbol)
                if state is None or state.since is None:
                    continue
                self._latest = max(self._latest, trade.at)
                minute = state.minutes.get(int(trade.at // 60))
                if minute is not None:
                    minute.volume += trade.volume
                    minute.trades += 1
                waiting, state.pending = state.pending, trade
                if waiting is not None:
                    self._accept(state, waiting, trade.price)
                if minute is None:
                    self._open_minute(state, trade)

    def _open_minute(self, state: _Symbol, trade: Trade) -> None:
        number = int(trade.at // 60)
        blank = _Minute(math.nan, -math.inf, math.inf, math.nan, math.inf, -math.inf, trade.volume, 1)
        state.minutes[number] = blank
        oldest = number - int(KEEP.total_seconds() // 60)
        for old in [m for m in state.minutes if m < oldest]:
            del state.minutes[old]

    @staticmethod
    def _accept(state: _Symbol, trade: Trade, following: float | None) -> None:
        """Mete el precio en su minuto, salvo que sea un salto suelto: lejos del anterior y del siguiente, que sí se
        parecen entre sí (operaciones a precio medio o comunicadas tarde). Su volumen sí cuenta."""
        before = state.good
        if before is not None and following is not None:
            away = min(abs(trade.price / before - 1), abs(trade.price / following - 1))
            if away > SPIKE and abs(following / before - 1) < SPIKE:
                return
        minute = state.minutes.get(int(trade.at // 60))
        if minute is not None:
            minute.add(trade.price, trade.at)
        state.good = trade.price

    # --- velas -------------------------------------------------------------------------------------------------------

    def _slots(self, instrument: Instrument, frame: str, now: datetime) -> list[tuple[datetime, datetime]]:
        """Velas ``(inicio, cierre)`` de la sesión de hoy ya cerradas y asentadas, sin la última del día."""
        day = self._calendar.local_day(now)
        session = self._calendar.session(day)
        if session is None:
            return []
        slots = self._sessions.close_for(instrument).hour_bars(day, SESSION_TIMEFRAMES[frame])
        return [(a, b) for a, b in slots if b + self._settle <= now and b < session[1]]

    def _build(self, state: _Symbol, start: datetime, close: datetime) -> RawBar | None:
        """La vela tal como la vio el canal, o ``None`` si pudo perderse algo."""
        done = state.built.get(close)
        if done is not None:
            return done
        if state.since is None or state.since > start or self._latest < close.timestamp():
            return None
        if state.pending is not None and state.pending.at < close.timestamp():
            self._accept(state, state.pending, None)
            state.pending = None
        span = range(int(start.timestamp() // 60), int(close.timestamp() // 60))
        parts = [state.minutes[m] for m in span if m in state.minutes]
        priced = [p for p in parts if p.first != math.inf]
        if not priced or sum(p.trades for p in parts) < self.config.min_trades:
            return None
        bar = RawBar(
            close,
            priced[0].open,
            max(p.high for p in priced),
            min(p.low for p in priced),
            priced[-1].close,
            sum(p.volume for p in parts),
        )
        state.built[close] = bar
        for old in [c for c in state.built if c < close - KEEP_BUILT]:
            del state.built[old]
            state.compared.discard(old)
        return bar

    def _follows(self, last: datetime, start: datetime) -> bool:
        """¿La vela que cierra en ``last`` es justo la anterior a la que empieza en ``start``?"""
        day = self._calendar.local_day(start)
        today = self._calendar.session(day)
        if today is None or start != today[0]:
            return last == start
        for back in range(1, 15):
            previous = self._calendar.session(day - timedelta(days=back))
            if previous is not None:
                return previous[1] <= last <= start
        return False

    def trusted(self, state: _Symbol) -> bool:
        return state.matches >= self.config.min_checks and bool(state.coverage)

    def ready(self, instrument: Instrument, last: datetime | None, now: datetime) -> list[Bar]:
        """Velas nuevas de ``instrument`` que ya se pueden usar, seguidas a la última guardada (cierre ``last``)."""
        with self._lock:
            frame, state = self._frames.get(instrument), self._symbols.get(wire(instrument))
            if frame is None or state is None:
                return []
            out: list[Bar] = []
            for start, close in self._slots(instrument, frame, now):
                raw = self._build(state, start, close)  # también sin confianza: hace falta para compararla
                if raw is None or last is None or not self.trusted(state) or not self._follows(last, start):
                    continue
                volume = raw.volume / median(state.coverage)
                out.append(Bar(instrument, close, close + self._settle, raw.open, raw.high, raw.low, raw.close, volume))
                last = close
            return out

    # --- comprobación con Yahoo --------------------------------------------------------------------------------------

    def wants_check(self, instrument: Instrument, now: datetime, margin: timedelta) -> bool:
        """¿Toca bajar las velas de Yahoo de un valor que ya va en directo, solo para compararlas?"""
        with self._lock:
            state = self._symbols.get(wire(instrument))
            if state is None or instrument not in self._frames:
                return False
            if state.asked is not None and now - state.asked < timedelta(minutes=self.config.check_minutes):
                return False
            return any(c not in state.compared and c + margin <= now for c in state.built)

    def compare(self, instrument: Instrument, bars: Iterable[RawBar], now: datetime, margin: timedelta) -> None:
        """Mira si las velas en directo cuadran con las de Yahoo recién bajadas (``margin``: cuándo son definitivas)."""
        with self._lock:
            state = self._symbols.get(wire(instrument))
            if state is None:
                return
            state.asked = now
            for theirs in sorted(bars, key=lambda b: b.timestamp):
                close = theirs.timestamp.astimezone(UTC)
                ours = state.built.get(close)
                if ours is None or close in state.compared or close + margin > now or theirs.problems():
                    continue
                state.compared.add(close)
                pairs = ((ours.open, theirs.open), (ours.high, theirs.high), (ours.low, theirs.low))
                gap = max(abs(a / b - 1) for a, b in (*pairs, (ours.close, theirs.close)))
                if gap > self.config.tolerance_pct or ours.volume <= 0 or theirs.volume <= 0:
                    if self.trusted(state):
                        self._mismatches.append(instrument.symbol)
                    state.matches = 0
                    state.coverage.clear()
                    continue
                state.matches += 1
                state.coverage.append(ours.volume / theirs.volume)
            self._save()

    def _save(self) -> None:
        if self._path is None:
            return
        known = {
            symbol: {"iguales": s.matches, "volumen": list(s.coverage), "visto": s.asked.isoformat()}
            for symbol, s in self._symbols.items()
            if s.asked is not None
        }
        with contextlib.suppress(OSError):  # sin él solo se tarda más en volver a fiarse tras un reinicio
            write_text(self._path, json.dumps(known, ensure_ascii=False))

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        now = self._clock()
        try:
            for symbol, row in json.loads(read_text(self._path)).items():
                seen = datetime.fromisoformat(row["visto"])
                if now - seen <= MEMORY:
                    coverage = deque((float(v) for v in row["volumen"] if float(v) > 0), maxlen=CHECKS_KEPT)
                    self._symbols[symbol] = _Symbol(matches=int(row["iguales"]), coverage=coverage, asked=seen)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._symbols.clear()  # archivo dañado: se vuelve a comprobar todo

    # --- diario ------------------------------------------------------------------------------------------------------

    def notes(self, now: datetime) -> list[str]:
        """Avisos para el diario: cuándo empieza a usarse, cuándo se corta y cuándo deja de cuadrar un valor."""
        out: list[str] = []
        with self._lock:
            live = [i for i in self._frames if (s := self._symbols.get(wire(i))) is not None and self.trusted(s)]
            if live and not self._said_active:
                self._said_active = True
                part = median(median(self._symbols[wire(i)].coverage) for i in live)
                out.append(
                    f"velas en directo de Finnhub en marcha en {len(live)} de {len(self._frames)} valores: cuadran con "
                    f"las de Yahoo (trae el {part:.0%} del volumen). El resto sigue con Yahoo"
                )
            if self._mismatches:
                names = ", ".join(sorted(set(self._mismatches)))
                self._mismatches.clear()
                out.append(f"velas en directo: las de {names} no cuadran con Yahoo; vuelven a Yahoo hasta que cuadren")
            connected = any(s.since is not None for s in self._symbols.values())
            if connected or not self._frames or not self.session_near():
                if connected and self._said_down:
                    out.append("velas en directo: Finnhub ha vuelto")
                    self._said_down = False
                self._down_since = None
            elif self._down_since is None:
                self._down_since = now
            elif not self._said_down and now - self._down_since >= OUTAGE:
                self._said_down = True
                why = f" ({self.stream.error})" if self.stream is not None and self.stream.error else ""
                out.append(f"velas en directo: sin conexión con Finnhub{why}; el bot sigue con las velas de Yahoo")
        return out

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()


class CheckedSource:
    """La fuente de Yahoo de siempre que, de paso, compara las velas en directo con las que baja.

    Quita de lo bajado las que ya están guardadas en directo (``stored``): su volumen nunca es idéntico y cada paso las
    contaría como velas retocadas por el proveedor."""

    def __init__(
        self, source: DataSource, live: LiveBars, stored: Sequence[Bar], now: datetime, margin: timedelta
    ) -> None:
        self.name = source.name
        self._source, self._live, self._now, self._margin = source, live, now, margin
        self._own = {b.timestamp for b in stored if b.available_at - b.timestamp < margin}

    def __getattr__(self, name: str) -> Any:  # session_timeframe, dropped_off_session...
        return getattr(self._source, name)

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        bars = list(self._source.fetch(instrument, start, end))
        self._live.compare(instrument, bars, self._now, self._margin)
        return [b for b in bars if b.timestamp not in self._own]


def start_live_bars(
    config: LiveBarsConfig, sessions: SessionCalendar, key: str, path: Path | None = None
) -> LiveBars | None:
    """Las velas en directo ya conectándose, o ``None`` si están apagadas o no hay clave de Finnhub."""
    if not config.enabled or not key.strip():
        return None
    bars = LiveBars(config, sessions, path=path)
    stream = FinnhubStream(
        key.strip(),
        on_trades=bars.on_trades,
        on_subscribed=bars.on_subscribed,
        on_down=bars.on_down,
        wanted=bars.session_near,
        max_symbols=config.max_symbols,
    )
    bars.stream = stream
    stream.start()
    return bars
