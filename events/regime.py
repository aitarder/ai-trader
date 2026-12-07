"""Régimen de mercado risk-on / risk-off (bloque C13, Ficha 12 de ``docs/investigacion/I4``).

``RegimeEventSource`` cumple ``core.interfaces.EventSource``. NO vota ni opera: solo informa del "tiempo" del mercado
(tranquilo y alcista = risk-on; turbulento y bajista = risk-off) para que el director ajuste pesos y riesgo.

Tres indicadores entre −1 y +1 (parámetros PROVISIONALES en ``config/events.example.yaml``, sección ``regime_v1``):

1. **Tendencia:** SPY cierra por encima (+1) o por debajo (−1) de su media de ``trend_ma`` velas (0 si es igual).
2. **Miedo:** percentil del VIX en ``rank_window`` velas: < ``fear_low`` → +1; > ``fear_high`` → −1; lineal
   entre medias.
3. **Volatilidad:** desviación típica de las rentabilidades de ``vol_short`` velas de SPY entre la de ``vol_long``:
   < ``vol_low`` → +1; > ``vol_high`` → −1; lineal entre medias.

**Puntuación** = media de los tres ∈ [−1, 1]. Risk-on si > ``on_level``; risk-off si < ``off_level``; neutral en medio.
**Histéresis** (como ``events/fear.py``): se entra en un régimen al cruzar su umbral y se sale solo al retroceder
``hysteresis`` más allá (risk-on acaba por debajo de ``on_level − hysteresis``; risk-off, por encima de
``off_level + hysteresis``). Sin estado interno: se reconstruye recorriendo las últimas ``lookback_bars`` sesiones de
SPY (empieza en neutral), así que la misma ``as_of`` da siempre el mismo resultado.

**Salida:** un ``MarketEvent`` de categoría ``"regimen"`` (siempre uno si hay datos, también en neutral):
``expected_direction`` LONG (risk-on), SHORT (risk-off) o FLAT (neutral); ``impact`` = |puntuación|;
``urgency`` = 0 (el régimen cambia en semanas, no hay prisa); ``instruments`` = () (todo el mercado);
``confidence`` de la config. ``event_id`` = ``"regimen:SPY:<fecha de la vela>"``.

Point-in-time: se lee con ``as_of``; si el lector devuelve una vela con ``available_at > as_of`` →
``LookAheadError``. El VIX además respeta el cierre oficial (``FearEventSource.known_at``) y su plausibilidad
(parámetros de ``fear_v1``): aquí no se duplica esa lógica. SPY y VIX se alinean por fecha de la vela. Si falta algún
dato (SPY o VIX sin historia suficiente, o última vela con más de ``max_staleness_days`` días) → sin evento.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from statistics import fmean, stdev
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Bar, Direction, Instrument, LookAheadError, MarketEvent
from core.interfaces import BarReader
from events.fear import VIX, FearEventSource, FearParams, _integer, _number

SOURCE_ID = "regime_v1"
CATEGORY = "regimen"
SPY = Instrument("SPY", AssetClass.STOCK, exchange="NYSE")

RISK_ON = "risk-on"
RISK_OFF = "risk-off"
NEUTRAL = "neutral"


@dataclass(frozen=True, slots=True)
class RegimeParams:
    """Parámetros validados de ``regime_v1`` (ver ``config/events.example.yaml``)."""

    trend_ma: int
    rank_window: int
    fear_low: float
    fear_high: float
    vol_short: int
    vol_long: int
    vol_low: float
    vol_high: float
    on_level: float
    off_level: float
    hysteresis: float
    lookback_bars: int
    max_staleness_days: float
    confidence: float

    def __post_init__(self) -> None:
        for name in ("trend_ma", "rank_window", "lookback_bars"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} debe ser al menos 1")
        if not 2 <= self.vol_short < self.vol_long:
            raise ValueError("hace falta 2 <= vol_short < vol_long")
        if not 0 <= self.fear_low < self.fear_high <= 1:
            raise ValueError("hace falta 0 <= fear_low < fear_high <= 1")
        if not 0 < self.vol_low < self.vol_high:
            raise ValueError("hace falta 0 < vol_low < vol_high")
        if not -1 <= self.off_level < self.on_level <= 1:
            raise ValueError("hace falta -1 <= off_level < on_level <= 1")
        if self.hysteresis < 0 or self.on_level - self.hysteresis < self.off_level + self.hysteresis:
            raise ValueError("hysteresis debe ser >= 0 y no solapar las zonas de risk-on y risk-off")
        if self.max_staleness_days <= 0:
            raise ValueError("max_staleness_days debe ser positivo")
        if not 0 <= self.confidence <= 1:
            raise ValueError("confidence debe estar entre 0 y 1")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> RegimeParams:
        keys = {f: raw[f] for f in cls.__dataclass_fields__ if f in raw}
        missing = [f for f in cls.__dataclass_fields__ if f not in raw]
        if missing:
            raise ValueError(f"{SOURCE_ID}: faltan parámetros {', '.join(missing)}")
        ints = ("trend_ma", "rank_window", "vol_short", "vol_long", "lookback_bars")
        values: dict[str, Any] = {k: (_integer(keys, k) if k in ints else _number(keys, k)) for k in keys}
        return cls(**values)


def load_regime_params() -> RegimeParams:
    """Lee la sección ``regime_v1`` de ``config/events.yaml`` (o del ejemplo)."""
    section = load_config("events").get(SOURCE_ID)
    if not isinstance(section, Mapping):
        raise ValueError(f"config/events: falta la sección {SOURCE_ID}")
    return RegimeParams.from_mapping(section)


def _ramp(value: float, good: float, bad: float) -> float:
    """+1 en ``good`` o antes, −1 en ``bad`` o después, lineal en medio (sirve con good < bad)."""
    if value <= good:
        return 1.0
    if value >= bad:
        return -1.0
    return 1.0 - 2.0 * (value - good) / (bad - good)


def _day(bar: Bar) -> date:
    return bar.timestamp.astimezone(UTC).date()


class RegimeEventSource:
    """Evento de régimen risk-on/off a partir de SPY y el VIX. Cumple ``EventSource``."""

    def __init__(
        self,
        reader: BarReader,
        params: RegimeParams | Mapping[str, Any] | None = None,
        *,
        fear_params: FearParams | Mapping[str, Any] | None = None,
        market: Instrument = SPY,
        vix: Instrument = VIX,
    ) -> None:
        if params is None:
            params = load_regime_params()
        elif not isinstance(params, RegimeParams):
            params = RegimeParams.from_mapping(params)
        self._reader = reader
        self.params = params
        self.market = market
        self.vix = vix
        self._fear = FearEventSource(reader, fear_params, vix)  # solo para known_at y plausibilidad del VIX

    # --- lectura ---------------------------------------------------------------------------------------------

    def _read(self, instrument: Instrument, as_of: datetime, count: int) -> list[Bar]:
        bars = list(self._reader.latest(instrument, as_of=as_of, count=count))
        if any(b.available_at > as_of for b in bars):
            raise LookAheadError(f"{SOURCE_ID}: el lector devolvió velas futuras de {instrument.symbol}")
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def _vix_bars(self, as_of: datetime, count: int) -> list[Bar]:
        fp = self._fear.params
        return [
            b
            for b in self._read(self.vix, as_of, count)
            if self._fear.known_at(b) <= as_of and fp.min_plausible_level <= b.close <= fp.max_plausible_level
        ]

    # --- indicadores -----------------------------------------------------------------------------------------

    def _score(self, closes: Sequence[float], vix_window: Sequence[float]) -> tuple[float, float, float, float] | None:
        """(puntuación, tendencia, miedo, volatilidad) con ``closes`` de SPY hasta hoy, o ``None`` si falta historia."""
        p = self.params
        if len(closes) < max(p.trend_ma, p.vol_long + 1) or len(vix_window) < p.rank_window:
            return None
        window = closes[-p.trend_ma :]
        ma = fmean(window)
        trend = 1.0 if closes[-1] > ma else -1.0 if closes[-1] < ma else 0.0

        pct = sum(1 for c in vix_window[-p.rank_window :] if c <= vix_window[-1]) / p.rank_window
        fear = _ramp(pct, p.fear_low, p.fear_high)

        returns = [b / a - 1.0 for a, b in zip(closes[-p.vol_long - 1 : -1], closes[-p.vol_long :], strict=True)]
        long_vol = stdev(returns)
        if long_vol <= 0:
            return None
        vol = _ramp(stdev(returns[-p.vol_short :]) / long_vol, p.vol_low, p.vol_high)
        return (trend + fear + vol) / 3.0, trend, fear, vol

    def _next_state(self, state: str, score: float) -> str:
        p = self.params
        leaves_on = state == RISK_ON and score < p.on_level - p.hysteresis
        leaves_off = state == RISK_OFF and score > p.off_level + p.hysteresis
        if leaves_on or leaves_off:
            state = NEUTRAL
        if state == NEUTRAL:
            if score > p.on_level:
                return RISK_ON
            if score < p.off_level:
                return RISK_OFF
        return state

    # --- evento ----------------------------------------------------------------------------------------------

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        """Régimen conocido en ``as_of`` (lista con uno) o lista vacía si faltan datos."""
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of debe llevar zona horaria (UTC)")
        p = self.params
        spy = self._read(self.market, as_of, p.lookback_bars + p.vol_long)
        vix = self._vix_bars(as_of, p.rank_window + p.lookback_bars)
        if not spy or not vix:
            return []
        limit = timedelta(days=p.max_staleness_days)
        if as_of - spy[-1].timestamp > limit or as_of - vix[-1].timestamp > limit:
            return []

        closes = [b.close for b in spy]
        vix_days = [_day(b) for b in vix]
        vix_closes = [b.close for b in vix]
        state = NEUTRAL
        last: tuple[float, float, float, float] | None = None
        last_vix: Bar = vix[-1]
        first = max(p.trend_ma, p.vol_long + 1) - 1
        for i in range(max(first, len(spy) - p.lookback_bars), len(spy)):
            n_vix = sum(1 for d in vix_days if d <= _day(spy[i]))  # velas del VIX con fecha <= la de esta sesión
            result = self._score(closes[: i + 1], vix_closes[:n_vix])
            last = result
            if result is None:
                continue
            state = self._next_state(state, result[0])
            last_vix = vix[n_vix - 1]
        if last is None:
            return []
        score, trend, fear, vol = last

        day = _day(spy[-1]).isoformat()
        direction = {RISK_ON: Direction.LONG, RISK_OFF: Direction.SHORT}.get(state, Direction.FLAT)
        summary = (
            f"Régimen {state} al cierre del {day}: puntuación {score:+.2f} "
            f"(tendencia {trend:+.2f}, miedo VIX {fear:+.2f}, volatilidad {vol:+.2f}). "
            "Solo informa: sirve para ponderar estrategias y ajustar riesgo."
        )
        return [
            MarketEvent(
                event_id=f"{CATEGORY}:{self.market.symbol}:{day}",
                detected_at=max(spy[-1].available_at, self._fear.known_at(last_vix)),
                category=CATEGORY,
                instruments=(),
                impact=min(1.0, abs(score)),
                expected_direction=direction,
                urgency=0.0,
                confidence=p.confidence,
                summary=summary,
            )
        ]
