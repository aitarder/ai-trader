"""Contexto de mercado (VIX, dólar, tipos) y fuerza relativa por sectores (``sector_strength_v1``). Bloque C30.

**Contexto** (``read_macro_context``): lee con el ``BarReader`` y ``as_of=now`` (point-in-time; velas futuras →
``LookAheadError``) tres datos gratis y cuenta cuántos "vientos en contra" hay para comprar riesgo:

- **VIX:** percentil de su último cierre en ``vix_rank_window`` velas; en contra si >= ``vix_high_pct``.
- **Dólar** (opcional; p. ej. ``DX-Y.NYB`` de Yahoo, que hoy NO está en el universo de validación): en contra si cierra
  más de ``dollar_band`` por encima de su media de ``context_ma`` velas.
- **Tipos** (por defecto TLT, ETF de bonos largos, que ya está en el universo; también vale un índice de rendimiento
  como ``^TNX`` con ``rates_is_price=False``): en contra si suben más de ``rates_band`` en ``rates_window`` velas (con
  TLT, subir los tipos = bajar su precio).

Un dato que falta o es más viejo que ``max_staleness_days`` NO cuenta (ni a favor ni en contra) y se anota.

**Estrategia** ``sector_strength_v1`` (horizonte MEDIUM): fuerza relativa = rentabilidad del sector en ``rs_window``
velas menos la de SPY en las mismas fechas. Entre los sectores del universo con datos (>= ``min_sectors``), el
``top_fraction`` más fuerte con fuerza > ``min_rs`` → LONG; el ``bottom_fraction`` más débil con fuerza
< −``min_rs`` → SHORT;
el resto FLAT. ``strength`` = |fuerza| / ``rs_span``. ``confidence`` = 0,5 con ``full_sectors`` sectores (menos si hay
menos) menos ``headwind_penalty`` por cada viento en contra (mínimo 0,1). El contexto solo baja la confianza.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import fmean

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError, Signal
from core.interfaces import BarReader
from events.fear import VIX
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "sector_strength_v1"
SPY_ETF = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
TLT = Instrument("TLT", AssetClass.ETF, exchange="ARCA")
DOLLAR_INDEX = Instrument("DX-Y.NYB", AssetClass.INDEX)
SPDR_SECTORS = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")


@dataclass(frozen=True, slots=True)
class MacroContext:
    """Lectura del contexto. ``None`` = sin dato; ``headwinds`` cuenta solo los datos disponibles."""

    vix_percentile: float | None
    dollar_rising: bool | None
    rates_rising: bool | None
    notes: tuple[str, ...]

    @property
    def headwinds(self) -> int:
        return int(self.vix_high) + int(bool(self.dollar_rising)) + int(bool(self.rates_rising))

    vix_high: bool = False

    def describe(self) -> str:
        return "; ".join(self.notes)


def _fresh(
    reader: BarReader, instrument: Instrument, now: datetime, count: int, max_age: timedelta
) -> list[Bar] | None:
    bars = reader.latest(instrument, as_of=now, count=count)
    if any(b.available_at > now for b in bars):
        raise LookAheadError(f"contexto: el lector devolvió velas futuras de {instrument.symbol}")
    if not bars or now - bars[-1].timestamp > max_age:
        return None
    return bars


def read_macro_context(
    reader: BarReader,
    now: datetime,
    *,
    vix: Instrument = VIX,
    dollar: Instrument | None = None,
    rates: Instrument | None = TLT,
    rates_is_price: bool = True,
    vix_rank_window: int = 252,
    vix_high_pct: float = 0.85,
    context_ma: int = 50,
    dollar_band: float = 0.02,
    rates_window: int = 63,
    rates_band: float = 0.03,
    max_staleness_days: float = 5.0,
) -> MacroContext:
    """Lee VIX, dólar y tipos hasta ``now``. Lo que falte queda en ``None`` y se anota."""
    age = timedelta(days=max_staleness_days)
    notes: list[str] = []

    pct: float | None = None
    vbars = _fresh(reader, vix, now, vix_rank_window, age)
    if vbars is None or len(vbars) < vix_rank_window:
        notes.append("VIX sin datos suficientes")
    else:
        closes = [b.close for b in vbars]
        pct = sum(1 for c in closes if c <= closes[-1]) / len(closes)
        notes.append(f"VIX {closes[-1]:.1f} (percentil {pct:.0%})")

    dollar_up: bool | None = None
    if dollar is not None:
        dbars = _fresh(reader, dollar, now, context_ma, age)
        if dbars is None or len(dbars) < context_ma:
            notes.append("dólar sin datos")
        else:
            ma = fmean(b.close for b in dbars)
            dollar_up = dbars[-1].close > ma * (1 + dollar_band)
            notes.append(
                f"dólar {'subiendo' if dollar_up else 'sin subida fuerte'} "
                f"({dbars[-1].close / ma - 1:+.1%} vs MA{context_ma})"
            )
    else:
        notes.append("dólar sin datos")

    rates_up: bool | None = None
    if rates is not None:
        rbars = _fresh(reader, rates, now, rates_window + 1, age)
        if rbars is None or len(rbars) < rates_window + 1:
            notes.append("tipos sin datos")
        else:
            change = rbars[-1].close / rbars[0].close - 1
            rates_up = (-change if rates_is_price else change) > rates_band
            notes.append(
                f"tipos {'subiendo' if rates_up else 'sin subida fuerte'} "
                f"({rates.symbol} {change:+.1%} en {rates_window} velas)"
            )
    else:
        notes.append("tipos sin datos")

    return MacroContext(pct, dollar_up, rates_up, tuple(notes), vix_high=pct is not None and pct >= vix_high_pct)


def _close_at(bars: Sequence[Bar], ts: datetime) -> float | None:
    """Cierre de la última vela con ``timestamp <= ts`` (``None`` si no hay)."""
    close: float | None = None
    for b in bars:
        if b.timestamp > ts:
            break
        close = b.close
    return close


def relative_strength(sector: Sequence[Bar], benchmark: Sequence[Bar], window: int) -> float | None:
    """Rentabilidad del sector en ``window`` velas menos la del ``benchmark`` entre las mismas fechas."""
    if len(sector) < window + 1:
        return None
    t0, t1 = sector[-1 - window].timestamp, sector[-1].timestamp
    b0, b1 = _close_at(benchmark, t0), _close_at(benchmark, t1)
    if b0 is None or b1 is None:
        return None
    return (sector[-1].close / sector[-1 - window].close - 1) - (b1 / b0 - 1)


class SectorStrengthStrategy(BaseStrategy):
    """Compra los sectores más fuertes frente a SPY (y vende los más débiles); el contexto ajusta la confianza."""

    def __init__(
        self,
        reader: BarReader,
        universe: Sequence[Instrument],
        params: Mapping[str, float] | None = None,
        *,
        benchmark: Instrument = SPY_ETF,
        sectors: Sequence[str] = SPDR_SECTORS,
        vix: Instrument = VIX,
        dollar: Instrument | None = None,
        rates: Instrument | None = TLT,
        rates_is_price: bool = True,
    ) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "rs_window", "min_sectors", "full_sectors", "vix_rank_window", "context_ma", "rates_window")
        require_positive(p, "rs_span", "dollar_band", "rates_band", "max_staleness_days")
        for name in ("top_fraction", "bottom_fraction"):
            if not 0 < p[name] < 1:
                raise ValueError(f"{name} debe estar entre 0 y 1")
        if p["top_fraction"] + p["bottom_fraction"] > 1:
            raise ValueError("top_fraction + bottom_fraction no puede pasar de 1")
        if p["min_sectors"] < 2:
            raise ValueError("min_sectors debe ser al menos 2")
        if p["min_rs"] < 0 or not 0 < p["vix_high_pct"] <= 1 or not 0 <= p["headwind_penalty"] <= 0.3:
            raise ValueError("min_rs >= 0, 0 < vix_high_pct <= 1 y 0 <= headwind_penalty <= 0,3")
        self.reader = reader
        self.benchmark = benchmark
        self.sectors = tuple(
            dict.fromkeys(i for i in universe if i.symbol in set(sectors) and i != benchmark and i != vix)
        )
        self.vix, self.dollar, self.rates, self.rates_is_price = vix, dollar, rates, rates_is_price
        self.p = p
        self.window = int(p["rs_window"])
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="relativo",
                horizon=Horizon.MEDIUM,
                description="Fuerza relativa por sectores frente a SPY, con contexto (VIX, dólar, tipos)",
                params=p,
                min_history=self.window + 1,
            )
        )

    def _peer_bars(self, peer: Instrument, now: datetime, count: int) -> list[Bar]:
        bars = self.reader.latest(peer, as_of=now, count=count)
        if any(b.available_at > now for b in bars):
            raise LookAheadError(f"{self.strategy_id}: el lector devolvió velas futuras de {peer.symbol}")
        return bars

    def _context(self, now: datetime) -> MacroContext:
        p = self.p
        return read_macro_context(
            self.reader,
            now,
            vix=self.vix,
            dollar=self.dollar,
            rates=self.rates,
            rates_is_price=self.rates_is_price,
            vix_rank_window=int(p["vix_rank_window"]),
            vix_high_pct=p["vix_high_pct"],
            context_ma=int(p["context_ma"]),
            dollar_band=p["dollar_band"],
            rates_window=int(p["rates_window"]),
            rates_band=p["rates_band"],
            max_staleness_days=p["max_staleness_days"],
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        p = self.p
        if instrument not in self.sectors:
            return self._flat(instrument, now, f"{instrument.symbol} no es un sector del universo")
        count = self.window + 10
        bench = self._peer_bars(self.benchmark, now, count)
        if not bench:
            return self._flat(instrument, now, f"sin datos de {self.benchmark.symbol}: no hay con qué comparar")
        own = relative_strength(bars, bench, self.window)
        if own is None:
            return self._flat(instrument, now, "fuerza relativa no calculable (historia insuficiente)")
        stale = timedelta(days=p["max_staleness_days"])
        scores = [own]
        for peer in self.sectors:
            if peer == instrument:
                continue
            pb = self._peer_bars(peer, now, count)
            if pb and bars[-1].timestamp - pb[-1].timestamp <= stale:
                rs = relative_strength(pb, bench, self.window)
                if rs is not None:
                    scores.append(rs)
        n = len(scores)
        if n < p["min_sectors"]:
            return self._flat(instrument, now, f"solo {n} sectores con datos ({int(p['min_sectors'])} mínimo)")
        rank = sum(1 for s in scores if s > own)  # 0 = el más fuerte
        top_n = max(1, round(p["top_fraction"] * n))
        bottom_n = max(1, round(p["bottom_fraction"] * n))
        if rank < top_n and own > p["min_rs"]:
            direction = Direction.LONG
        elif rank >= n - bottom_n and own < -p["min_rs"]:
            direction = Direction.SHORT
        else:
            return self._flat(instrument, now, f"fuerza relativa {own:+.1%} (puesto {rank + 1}/{n}): sin ventaja clara")
        ctx = self._context(now)
        base = 0.5 * min(1.0, n / p["full_sectors"])
        confidence = max(0.1, base - p["headwind_penalty"] * ctx.headwinds) if direction is Direction.LONG else base
        confidence = min(base, confidence)
        word = "fuerte" if direction is Direction.LONG else "débil"
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=clip01(abs(own) / p["rs_span"]),
            confidence=confidence,
            horizon=self.metadata.horizon,
            reason=(
                f"sector {word}: {own:+.1%} frente a {self.benchmark.symbol} en {self.window} velas "
                f"(puesto {rank + 1}/{n}); contexto: {ctx.describe()}; vientos en contra: {ctx.headwinds}"
            ),
        )
