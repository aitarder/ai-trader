"""Miedo del mercado a partir del VIX (bloque C5).

``FearEventSource`` cumple ``core.interfaces.EventSource``: con el cierre diario de ``^VIX`` (fuente Yahoo de
``data/``, ``AssetClass.INDEX``) devuelve un ``MarketEvent`` de categoría ``"miedo"`` mientras dura un episodio de
miedo, y nada cuando el VIX está normal.

Reglas (parámetros en ``config/events.example.yaml``, sección ``fear_v1``, PROVISIONALES):

- **Episodio con histéresis.** Empieza cuando el VIX CIERRA en ``enter_level`` o más y sigue hasta que cierra por
  debajo de ``exit_level`` (< ``enter_level``). Así un VIX que oscila alrededor del umbral no enciende y apaga el
  evento cada día. El episodio se reconstruye en cada llamada recorriendo las últimas ``lookback_bars`` velas
  conocidas (sin estado interno): misma ``as_of`` → mismo resultado, en cualquier orden y tras reinicios.
- **impact** = (VIX − ``exit_level``) / (``extreme_level`` − ``exit_level``), recortado a 0..1: cuánto miedo hay.
- **urgency** = subida del VIX sobre la media de las ``spike_window`` velas anteriores / ``full_rise``, recortada a
  0..1: cuánto de rápido ha llegado el miedo. Sin velas anteriores no se puede medir y se usa ``impact``.
- **expected_direction** = ``FLAT``: el VIX alto anticipa más volatilidad, no una dirección fiable (tras los picos
  la bolsa suele rebotar; eso es la estrategia 9, no este evento). El evento sirve para AJUSTAR RIESGO.
- **instruments** = ``()``: el miedo afecta a todo el mercado, no a un activo concreto.
- **confidence** = valor fijo de la config (0,5 = normal, sin calibrar).
- ``event_id`` = ``"miedo:^VIX:<fecha de la vela>"``: uno por CIERRE diario (cambia cada sesión del episodio, porque
  cambian impacto y urgencia); es estable entre llamadas que ven el mismo cierre. El inicio del episodio va en
  ``summary``. ``detected_at`` = momento en que se pudo conocer ese cierre (nunca ``as_of`` ni antes del cierre).
- ``events(as_of)`` devuelve el estado ACTIVO en ``as_of`` (0 o 1 eventos), no el histórico de episodios.

Point-in-time (sin leer el futuro):

- Solo se leen velas con ``available_at <= as_of`` (lo garantiza el ``BarReader`` de ``data/``).
- Además, un cierre del VIX nunca se da por conocido antes de su cierre oficial (16:15 de Nueva York del día de la
  vela, con horario de verano). ``data/`` fecha las velas de índices a las 16:00 + 60 min, así que hoy esta
  protección no cambia nada; existe por si alguien cambia esa configuración. La fecha de la vela es la fecha UTC de
  su ``timestamp``: con cualquier convención razonable (cierre en NY, medianoche UTC o NY) el error cae siempre del
  lado seguro (más tarde, nunca antes).
- Para cripto (24/7) o Europa: el fin de semana, de madrugada o por la mañana en Europa se usa el último cierre del
  VIX ya publicado (el del día hábil anterior en EE. UU.).

Datos que faltan (todo cae del lado neutral, sin evento, como pide ARQUITECTURA si falla un módulo de eventos):

- Sin velas conocidas → ``[]``.
- Último cierre conocido con más de ``max_staleness_days`` días → ``[]`` (el fin de semana más un festivo de lunes
  son ~4 días, cabe en el valor por defecto 5).
- Cierres fuera de [``min_plausible_level``, ``max_plausible_level``] → dato corrupto, se ignora esa vela.
- Los festivos de EE. UU. no generan vela: no hace falta calendario, las velas se recorren en orden.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from statistics import fmean
from typing import Any
from zoneinfo import ZoneInfo

from core.config import load_config
from core.contracts import AssetClass, Bar, Direction, Instrument, MarketEvent
from core.interfaces import BarReader

SOURCE_ID = "fear_v1"
CATEGORY = "miedo"
VIX = Instrument("^VIX", AssetClass.INDEX)  # mismo instrumento que crea: python -m data.ingest --symbol ^VIX ...


@dataclass(frozen=True, slots=True)
class FearParams:
    """Parámetros validados de ``fear_v1`` (ver ``config/events.example.yaml``)."""

    enter_level: float
    exit_level: float
    extreme_level: float
    spike_window: int
    full_rise: float
    lookback_bars: int
    max_staleness_days: float
    confidence: float
    min_plausible_level: float
    max_plausible_level: float
    official_close_tz: str
    official_close_time: time

    def __post_init__(self) -> None:
        numbers = ("enter_level", "exit_level", "extreme_level", "full_rise", "max_staleness_days", "confidence")
        for name in (*numbers, "min_plausible_level", "max_plausible_level"):
            value = getattr(self, name)
            if not math.isfinite(value):  # nan/inf pasarían ``<= 0``; inf en max_staleness_days rompe timedelta
                raise ValueError(f"{name} debe ser un número finito, recibido {value}")
        if not 0 < self.exit_level <= self.enter_level < self.extreme_level:
            raise ValueError("hace falta 0 < exit_level <= enter_level < extreme_level")
        if self.spike_window < 1:
            raise ValueError("spike_window debe ser al menos 1")
        if self.full_rise <= 0:
            raise ValueError("full_rise debe ser positivo")
        if self.lookback_bars < self.spike_window + 1:
            raise ValueError("lookback_bars debe ser mayor que spike_window")
        if self.max_staleness_days <= 0:
            raise ValueError("max_staleness_days debe ser positivo")
        if not 0 <= self.confidence <= 1:
            raise ValueError("confidence debe estar entre 0 y 1")
        if not 0 < self.min_plausible_level < self.exit_level or not self.extreme_level < self.max_plausible_level:
            raise ValueError("hace falta 0 < min_plausible_level < exit_level y extreme_level < max_plausible_level")
        ZoneInfo(self.official_close_tz)  # falla pronto si la zona no existe

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> FearParams:
        """Crea los parámetros desde el diccionario de la config; falla con un mensaje claro si falta algo."""
        required = (
            "enter_level",
            "exit_level",
            "extreme_level",
            "spike_window",
            "full_rise",
            "lookback_bars",
            "max_staleness_days",
            "confidence",
            "min_plausible_level",
            "max_plausible_level",
            "official_close",
        )
        missing = [k for k in required if k not in raw]
        if missing:
            raise ValueError(f"{SOURCE_ID}: faltan parámetros {', '.join(missing)}")
        close = raw["official_close"]
        if not isinstance(close, Mapping) or "timezone" not in close or "time" not in close:
            raise ValueError(f"{SOURCE_ID}.official_close: necesita 'timezone' y 'time'")
        return cls(
            enter_level=_number(raw, "enter_level"),
            exit_level=_number(raw, "exit_level"),
            extreme_level=_number(raw, "extreme_level"),
            spike_window=_integer(raw, "spike_window"),
            full_rise=_number(raw, "full_rise"),
            lookback_bars=_integer(raw, "lookback_bars"),
            max_staleness_days=_number(raw, "max_staleness_days"),
            confidence=_number(raw, "confidence"),
            min_plausible_level=_number(raw, "min_plausible_level"),
            max_plausible_level=_number(raw, "max_plausible_level"),
            official_close_tz=str(close["timezone"]),
            official_close_time=time.fromisoformat(str(close["time"])),
        )


def _number(raw: Mapping[str, Any], key: str) -> float:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{SOURCE_ID}.{key} debe ser un número finito, recibido {value!r}")
    return float(value)


def _integer(raw: Mapping[str, Any], key: str) -> int:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{SOURCE_ID}.{key} debe ser un entero, recibido {value!r}")
    return value


def load_fear_params() -> FearParams:
    """Lee la sección ``fear_v1`` de ``config/events.yaml`` (o del ejemplo)."""
    section = load_config("events").get(SOURCE_ID)
    if not isinstance(section, Mapping):
        raise ValueError(f"config/events: falta la sección {SOURCE_ID}")
    return FearParams.from_mapping(section)


def _clip01(value: float) -> float:
    return min(1.0, max(0.0, value))


class FearEventSource:
    """Evento de miedo a partir del VIX. Cumple ``EventSource``.

    ``reader`` es el lector point-in-time de ``data/`` (``PointInTimeReader``) o cualquier ``BarReader``.
    ``params=None`` = leer ``config/events.example.yaml``.
    """

    def __init__(
        self, reader: BarReader, params: FearParams | Mapping[str, Any] | None = None, instrument: Instrument = VIX
    ) -> None:
        if params is None:
            params = load_fear_params()
        elif not isinstance(params, FearParams):
            params = FearParams.from_mapping(params)
        self._reader = reader
        self.params = params
        self.instrument = instrument
        self._close_tz = ZoneInfo(params.official_close_tz)

    def known_at(self, bar: Bar) -> datetime:
        """Momento a partir del cual el cierre de ``bar`` se puede usar: nunca antes del cierre oficial del VIX."""
        day = bar.timestamp.astimezone(UTC).date()
        official = datetime.combine(day, self.params.official_close_time, tzinfo=self._close_tz).astimezone(UTC)
        return max(bar.available_at, official)

    def _usable_bars(self, as_of: datetime) -> list[Bar]:
        p = self.params
        raw = self._reader.latest(self.instrument, as_of=as_of, count=p.lookback_bars)
        bars = [
            b
            for b in raw
            if self.known_at(b) <= as_of  # incluye available_at <= as_of aunque el lector fallara
            and p.min_plausible_level <= b.close <= p.max_plausible_level
        ]
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        """Evento de miedo activo en ``as_of`` (lista con uno) o lista vacía si el VIX está normal o faltan datos."""
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of debe llevar zona horaria (UTC)")
        p = self.params
        bars = self._usable_bars(as_of)
        if not bars:
            return []
        last = bars[-1]
        if as_of - last.timestamp > timedelta(days=p.max_staleness_days):
            return []

        in_fear = False
        start: Bar | None = None
        for bar in bars:
            if not in_fear and bar.close >= p.enter_level:
                in_fear, start = True, bar
            elif in_fear and bar.close < p.exit_level:
                in_fear, start = False, None
        if not in_fear or start is None:
            return []

        level = last.close
        impact = _clip01((level - p.exit_level) / (p.extreme_level - p.exit_level))
        previous = [b.close for b in bars[-1 - p.spike_window : -1]]
        if previous:
            reference = fmean(previous)
            rise = level / reference - 1.0
            urgency = _clip01(rise / p.full_rise)
            rise_note = f"{rise:+.0%} sobre la media de las {len(previous)} sesiones previas ({reference:.1f})"
        else:
            urgency = impact
            rise_note = "sin sesiones previas para medir la subida"

        day = last.timestamp.astimezone(UTC).date().isoformat()
        since = start.timestamp.astimezone(UTC).date().isoformat()
        grade = "extremo" if level >= p.extreme_level else "alto"
        summary = (
            f"Miedo {grade}: VIX {level:.2f} al cierre del {day} (entrada ≥ {p.enter_level:g}, "
            f"salida < {p.exit_level:g}); episodio desde el {since}; {rise_note}. Reducir riesgo, sin dirección."
        )
        return [
            MarketEvent(
                event_id=f"{CATEGORY}:{self.instrument.symbol}:{day}",
                detected_at=self.known_at(last),
                category=CATEGORY,
                instruments=(),
                impact=impact,
                expected_direction=Direction.FLAT,
                urgency=urgency,
                confidence=p.confidence,
                summary=summary,
            )
        ]
