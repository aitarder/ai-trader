"""Motor en tiempo real multiactivo (bloque S29): universo del día = escáner + fijos + posiciones abiertas.

El motor en vivo (``engine.live``, S19/S24) ya decide al cierre de cada vela de cada activo con el mismo
``Engine.step`` del backtest y el mismo ``risk/``. Este módulo añade lo que faltaba para operar la lista del escáner:

1. **Lista del día** (``RealtimeUniverse``): cada sesión de Nueva York pide al escáner (C25, ``ScannerSource``) su
   lista ordenada y monta el universo con prioridad **posiciones abiertas → universo fijo de ``config/live`` →
   escáner por puesto**, sin pasar nunca de las líneas de datos permitidas (``max_lines``, IBKR gratis: 100, con
   Cboe One + IEX). Cripto y divisas no gastan línea de IBKR (sus precios vienen de fuentes públicas, decisión #34).
   Un activo con posición abierta NUNCA sale del universo aunque el escáner lo quite: el motor tiene que poder
   decidir su salida. Qué entró, qué se quedó fuera y por qué se guarda en ``realtime_universe.json`` (lo lee la app).
2. **Velas sin trampas**: ``core.market_calendar`` da festivos y cierres anticipados reales; con el motor en
   tiempo real encendido el bucle no da pasos en festivos y la vela de un cierre anticipado se espera a las 13:00.
   Las velas a medias nunca entran en el almacén (``data/cleaning`` solo acepta velas cerradas y asentadas), así que
   cada decisión se toma con la vela completa.

Apagado por defecto (``realtime.enabled: false``): apagado, el motor es exactamente el de S36.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from core.contracts import AssetClass, Instrument
from core.files import write_text
from core.market_calendar import UsMarketCalendar
from engine.timeframes import parse_timeframes, scanner_source_for

# Activos que no ocupan línea de datos de IBKR (precio de fuentes públicas o 24/7).
NO_LINE_CLASSES = frozenset({AssetClass.CRYPTO, AssetClass.FOREX})

HELD = "posición abierta"
FIXED = "universo fijo"
SCANNER = "escáner"


class Pick(Protocol):
    """Lo mínimo que el motor lee de cada elegido del escáner (``scanner.ScannerPick`` lo cumple)."""

    @property
    def instrument(self) -> Instrument: ...

    @property
    def reason(self) -> str: ...


class WatchlistSource(Protocol):
    """Contrato con el escáner (C25): ``today(now)`` = lista del día de mejor a peor, sin lanzar por fallos."""

    def today(self, now: datetime) -> Sequence[Pick]: ...


@dataclass(frozen=True, slots=True)
class RealtimeConfig:
    """Sección ``realtime`` de ``config/live``."""

    enabled: bool = False
    max_lines: int = 100  # líneas de datos simultáneas de IBKR (gratis: 100)
    scanner_source: str = "ibkr:1h"  # de dónde se bajan las velas de los activos que trae el escáner
    # Decisión #47: marcos entre los que se reparten los valores del escáner (cada símbolo, siempre el mismo).
    # Vacío = todos con el marco de ``scanner_source``.
    scanner_timeframes: tuple[str, ...] = ()
    record_path: Path = field(default=Path("engine_state/realtime_universe.json"))

    def __post_init__(self) -> None:
        if not 1 <= self.max_lines <= 1000:
            raise ValueError("live.realtime: max_lines debe estar entre 1 y 1000")
        if not self.scanner_source:
            raise ValueError("live.realtime: scanner_source no puede estar vacío")
        parse_timeframes(list(self.scanner_timeframes))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> RealtimeConfig:
        if not data:
            return cls()
        if not isinstance(data, Mapping):
            raise ValueError("live.realtime debe ser un bloque de claves")
        enabled = data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError(f"live.realtime.enabled debe ser true o false, recibido {enabled!r}")
        lines = data.get("max_lines", 100)
        if isinstance(lines, bool) or not isinstance(lines, int):
            raise ValueError(f"live.realtime.max_lines debe ser un entero, recibido {lines!r}")
        return cls(
            enabled=enabled,
            max_lines=lines,
            scanner_source=str(data.get("scanner_source") or "ibkr:1h"),
            scanner_timeframes=parse_timeframes(data.get("scanner_timeframes")),
            record_path=Path(str(data.get("record_path") or "engine_state/realtime_universe.json")),
        )


@dataclass(frozen=True, slots=True)
class PlannedAsset:
    instrument: Instrument
    source: str
    why: str  # HELD / FIXED / SCANNER (+ motivo del escáner)


@dataclass(frozen=True, slots=True)
class LinePlan:
    """Universo del día y lo que se quedó fuera (sin líneas libres o ajeno al sistema)."""

    assets: tuple[PlannedAsset, ...]
    lines_used: int
    left_out: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def instruments(self) -> tuple[Instrument, ...]:
        return tuple(a.instrument for a in self.assets)


def needs_line(instrument: Instrument) -> bool:
    return instrument.asset_class not in NO_LINE_CLASSES


def plan_lines(
    *,
    fixed: Sequence[tuple[Instrument, str]],
    held: Iterable[Instrument],
    picks: Sequence[Pick],
    max_lines: int,
    scanner_source: str,
    ignore: frozenset[str] = frozenset(),
    scanner_timeframes: Sequence[str] = (),
) -> LinePlan:
    """Reparte las líneas: posiciones abiertas, luego fijos, luego el escáner por orden. Nunca pasa de ``max_lines``.

    Las posiciones abiertas entran siempre (si no, el motor no podría decidir su salida); si solas ya superan el
    tope se avisa (los stops siguen vivos en IBKR igualmente).

    ``ignore`` son los símbolos ajenos al sistema (``IBKR_IGNORAR``): el escáner no los mete, porque el broker se
    niega a operar un activo que también se declara ajeno y el universo del día entero se rechazaría.

    ``scanner_timeframes`` (decisión #47): cada valor del escáner (y cada posición abierta fuera del universo fijo)
    recibe su marco fijo con :func:`engine.timeframes.scanner_source_for`.
    """
    fixed_source = {instrument: source for instrument, source in fixed}

    def scanner_for(instrument: Instrument) -> str:
        return scanner_source_for(instrument, scanner_source, scanner_timeframes)

    out: list[PlannedAsset] = []
    seen: set[str] = set()  # por símbolo: el escáner trae el activo con su bolsa y el fijo sin ella (no son ==)
    used = 0
    left_out: list[str] = []
    warnings: list[str] = []

    def add(instrument: Instrument, source: str, why: str, *, force: bool = False) -> None:
        nonlocal used
        if instrument.symbol.upper() in seen:
            return
        line = needs_line(instrument)
        if line and used >= max_lines and not force:
            left_out.append(f"{instrument.symbol} ({why}): sin líneas libres ({max_lines})")
            return
        seen.add(instrument.symbol.upper())
        used += int(line)
        out.append(PlannedAsset(instrument, source, why))

    for instrument in sorted(set(held), key=lambda i: i.symbol):
        add(instrument, fixed_source.get(instrument) or scanner_for(instrument), HELD, force=True)
    if used > max_lines:
        warnings.append(
            f"las posiciones abiertas ocupan {used} líneas y el tope es {max_lines}: no entra nada nuevo del escáner"
        )
    for instrument, source in fixed:
        add(instrument, source, FIXED)
    for pick in picks:
        if pick.instrument.symbol.upper() in ignore:
            left_out.append(f"{pick.instrument.symbol} ({SCANNER}): ajeno al sistema (IBKR_IGNORAR)")
            continue
        add(pick.instrument, scanner_for(pick.instrument), f"{SCANNER}: {pick.reason}" if pick.reason else SCANNER)
    return LinePlan(tuple(out), used, tuple(left_out), tuple(warnings))


ASK_EVERY = timedelta(minutes=30)  # cada cuánto se le pregunta al escáner si toca rotar o si ya tiene la lista de hoy
MIN_SESSION_LEFT = timedelta(hours=1)  # con menos sesión por delante no se cambia la lista
# ``ScannerPick.kind`` de lo que no sale del escaneo de hoy: PICK_STALE y PICK_HELD de scanner/model.
NOT_TODAY = frozenset({"stale", "held"})
MISSING_LIST = "hoy no se ha podido hacer la lista del escáner: sigue la de otro día, si la hay, y se vuelve a intentar"


class RealtimeUniverse:
    """Universo del día. Se recalcula al empezar cada sesión de Nueva York, si aparece una posición fuera de él, cuando
    el escáner consigue la lista de hoy que no pudo hacer antes o, con la rotación encendida, cuando la cambia."""

    def __init__(
        self,
        config: RealtimeConfig,
        fixed: Sequence[tuple[Instrument, str]],
        scanner: WatchlistSource | None,
        *,
        calendar: UsMarketCalendar | None = None,
        ignore: Iterable[str] = (),
    ) -> None:
        self.config = config
        self.ignore = frozenset(s.upper() for s in ignore)
        self.fixed = tuple(fixed)
        self.scanner = scanner
        exclude = getattr(scanner, "exclude", None)
        if callable(exclude):  # que no gasten un puesto de la lista del día (``plan_lines`` los quitaría después)
            exclude(self.ignore)
        self.calendar = calendar or UsMarketCalendar()
        self._day: str | None = None
        self._plan: LinePlan | None = None
        self._asked_at: datetime | None = None
        self._missing = False  # el escáner no ha podido hacer la lista de hoy

    @property
    def plan(self) -> LinePlan | None:
        return self._plan

    def _ask_again(self, now: datetime) -> bool:
        """¿Se le vuelve a preguntar hoy al escáner? Para rotar, en sesión; si falta la lista de hoy, también antes."""
        rotates = getattr(self.scanner, "rotates", False)
        if not (rotates or self._missing) or (self._asked_at is not None and now - self._asked_at < ASK_EVERY):
            return False
        opens, closes = self.calendar.next_session(now)
        if now > closes - MIN_SESSION_LEFT:
            return False
        return opens <= now or (self._missing and self.calendar.local_day(opens) == self.calendar.local_day(now))

    def assets(self, now: datetime, held: Iterable[Instrument], *, busy: bool = False) -> LinePlan:
        """Plan vigente en ``now``. Pide la lista al escáner una vez por sesión, si hay posiciones nuevas, si falta la
        de hoy o si puede haber rotación. ``busy`` (hay órdenes en curso) deja estas dos para el siguiente paso."""
        held_set = frozenset(held)
        day = self.calendar.local_day(now).isoformat()
        current = self._plan
        same_day = current is not None and self._day == day and held_set <= set(current.instruments)
        if current is not None and same_day and (busy or not self._ask_again(now)):
            return current
        self._asked_at = now
        picks: Sequence[Pick] = ()
        warnings: list[str] = []
        if self.scanner is not None:
            try:
                picks = self.scanner.today(now)
            except Exception as exc:  # el escáner no debería lanzar; si lo hace, se opera con el universo fijo
                warnings.append(f"escáner: {type(exc).__name__}: {exc}; se usa el universo fijo")
            self._missing = all(getattr(pick, "kind", "") in NOT_TODAY for pick in picks)
            if self._missing and not warnings:
                warnings.append(MISSING_LIST)
        if current is not None and same_day and not picks:
            return current  # la rotación falló: sigue la lista que había, no el universo fijo
        plan = plan_lines(
            fixed=self.fixed,
            held=held_set,
            picks=picks,
            max_lines=self.config.max_lines,
            scanner_source=self.config.scanner_source,
            ignore=self.ignore,
            scanner_timeframes=self.config.scanner_timeframes,
        )
        if warnings:
            plan = LinePlan(plan.assets, plan.lines_used, plan.left_out, plan.warnings + tuple(warnings))
        if (
            current is not None
            and same_day
            and set(plan.instruments) == set(current.instruments)
            and plan.warnings == current.warnings
        ):
            return current  # el escáner no ha cambiado nada: ni se registra ni se reabre la sesión
        self._day, self._plan = day, plan
        self._record(now, plan)
        return plan

    def _record(self, now: datetime, plan: LinePlan) -> None:
        """Guarda qué entró y por qué (escritura atómica: la app nunca lee un archivo a medias)."""
        path = self.config.record_path
        payload = {
            "at": now.isoformat(timespec="seconds"),
            "session": self._day,
            "max_lines": self.config.max_lines,
            "lines_used": plan.lines_used,
            "assets": [
                {
                    "symbol": a.instrument.symbol,
                    "asset_class": a.instrument.asset_class.value,
                    "why": a.why,
                    "source": a.source,
                }
                for a in plan.assets
            ],
            "left_out": list(plan.left_out),
            "warnings": list(plan.warnings),
        }
        with contextlib.suppress(OSError):  # el registro es informativo: nunca para el motor
            write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def us_market_open(calendar: UsMarketCalendar, now: datetime, *, after_close: Callable[[datetime], datetime]) -> bool:
    """True si hay sesión de EE. UU. en curso o acaba de cerrar (``after_close(cierre)`` >= ``now``).

    Usa el calendario real: festivos fuera y cierre anticipado a las 13:00.
    """
    opens, closes = calendar.next_session(now)
    if opens <= now:
        return True
    last = calendar.last_closed_bar(now)
    return last is not None and now <= after_close(last[1])
