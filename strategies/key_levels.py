"""Niveles clave — soportes, resistencias y zonas de volumen (``key_levels_v1``, horizonte SHORT). Bloque C30.

Dos fuentes de niveles, ambas point-in-time (solo velas hasta ``now``):

- **Pivotes.** Un pivote es el máximo (o mínimo) de una vela frente a las ``pivot_width`` de cada lado; se confirma
  ``pivot_width`` velas DESPUÉS, así que nunca usa la vela actual ni el futuro. Los pivotes a menos de
  ``cluster_atr`` x ATR entre sí forman un nivel (precio medio, ``touches`` = nº de pivotes, zona = de su mínimo a su
  máximo). Una zona de volumen a menos de esa tolerancia de un nivel de pivotes lo confirma y no cuenta
  como nivel aparte.
- **Zonas de volumen.** Perfil de volumen de las ``lookback`` velas en ``volume_bins`` franjas de precio (el volumen de
  cada vela va a la franja de su precio típico); una franja es zona si es máximo local y tiene >= ``hvn_mult`` x el
  volumen medio por franja. Sin volumen (índices, VIX) no hay zonas.

Un nivel de pivotes vale con >= ``min_touches`` toques; si además cae dentro de una zona de volumen se marca como
confirmado por volumen. Las zonas de volumen solas también valen (con ``min_touches`` toques de solidez).

Estrategia: en un SOPORTE (nivel por debajo o igual al cierre) a menos de ``entry_atr`` x ATR → LONG; en una
RESISTENCIA (por encima) a menos de ``entry_atr`` x ATR → SHORT (el riesgo bloquea cortos si ``allow_short: false``).
Con ``confirm_bounce`` = 1 hace falta además que el cierre ya rebote (sube en soporte, baja en resistencia). Si hay
las dos, gana la más cercana. **Stop al otro lado:** ``stop_atr`` x ATR más allá del extremo de la zona del nivel
(``KeyLevelsStrategy.stop_price``); la señal no lleva el stop (``Signal`` no tiene ese campo): va en ``reason`` y lo
decide ``portfolio/``. Sin memoria: vota solo mientras el precio está en la zona de entrada; la salida la hacen
el stop y
el director. ``strength`` = solidez (toques / ``full_touches``, +0,25 si hay volumen); ``confidence`` = 0,5.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from core.contracts import Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "key_levels_v1"


@dataclass(frozen=True, slots=True)
class Level:
    """Un nivel clave: ``kind`` es ``"pivot"`` o ``"volume"``."""

    price: float
    zone_low: float
    zone_high: float
    kind: str
    touches: int
    volume_confirmed: bool = False


def atr(bars: Sequence[Bar], period: int) -> float:
    """ATR simple: media de los rangos verdaderos de las últimas ``period`` velas (necesita ``period + 1`` velas)."""
    if len(bars) < period + 1:
        raise ValueError(f"ATR({period}) necesita {period + 1} velas y hay {len(bars)}")
    tail = bars[-period - 1 :]
    trs = [
        max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)) for p, c in zip(tail, tail[1:], strict=False)
    ]
    return sum(trs) / period


def swing_pivots(bars: Sequence[Bar], width: int) -> list[tuple[int, str, float]]:
    """Pivotes ``(índice, "high"|"low", precio)`` ya confirmados: la vela ``i`` es pivote si su máximo (mínimo) es el
    mayor (menor) de las ``width`` velas anteriores y posteriores. Los últimos ``width`` índices no pueden serlo."""
    out: list[tuple[int, str, float]] = []
    for i in range(width, len(bars) - width):
        left, right = bars[i - width : i], bars[i + 1 : i + width + 1]
        # en una meseta (empate) cuenta solo la primera vela: estrictamente mayor que las de la izquierda
        if all(bars[i].high > b.high for b in left) and all(bars[i].high >= b.high for b in right):
            out.append((i, "high", bars[i].high))
        if all(bars[i].low < b.low for b in left) and all(bars[i].low <= b.low for b in right):
            out.append((i, "low", bars[i].low))
    return out


def cluster_prices(prices: Sequence[float], tolerance: float) -> list[list[float]]:
    """Agrupa precios ordenados: un precio entra en el grupo si dista <= ``tolerance`` de la media del grupo."""
    groups: list[list[float]] = []
    for price in sorted(prices):
        if groups and price - sum(groups[-1]) / len(groups[-1]) <= tolerance:
            groups[-1].append(price)
        else:
            groups.append([price])
    return groups


def volume_zones(bars: Sequence[Bar], bins: int, hvn_mult: float) -> list[Level]:
    """Zonas de volumen (máximos locales del perfil de volumen con >= ``hvn_mult`` x el volumen medio por franja)."""
    low = min(b.low for b in bars)
    high = max(b.high for b in bars)
    total = sum(b.volume for b in bars)
    if high <= low or total <= 0:
        return []
    width = (high - low) / bins
    profile = [0.0] * bins
    for b in bars:
        typical = (b.high + b.low + b.close) / 3
        profile[min(bins - 1, int((typical - low) / width))] += b.volume
    mean = total / bins
    zones: list[Level] = []
    for i, vol in enumerate(profile):
        left = profile[i - 1] if i > 0 else -1.0
        right = profile[i + 1] if i < bins - 1 else -1.0
        if vol >= hvn_mult * mean and vol >= left and vol > right:
            lo, hi = low + i * width, low + (i + 1) * width
            zones.append(Level((lo + hi) / 2, lo, hi, "volume", 0, True))
    return zones


def find_levels(
    bars: Sequence[Bar],
    *,
    pivot_width: int,
    cluster_tol: float,
    min_touches: int,
    volume_bins: int,
    hvn_mult: float,
) -> list[Level]:
    """Niveles de pivotes (con >= ``min_touches`` toques) y zonas de volumen, ordenados por precio."""
    spread = max(b.high for b in bars) - min(b.low for b in bars)
    # con un rango menor que 4 tolerancias (~2 ATR) el precio no se ha movido: el perfil de volumen no distingue zonas
    zones = volume_zones(bars, volume_bins, hvn_mult) if spread >= 4 * cluster_tol else []
    levels: list[Level] = []
    for group in cluster_prices([p for _, _, p in swing_pivots(bars, pivot_width)], cluster_tol):
        if len(group) < min_touches:
            continue
        lo, hi = min(group), max(group)
        confirmed = any(z.zone_low <= hi + cluster_tol and z.zone_high >= lo - cluster_tol for z in zones)
        levels.append(Level(sum(group) / len(group), lo, hi, "pivot", len(group), confirmed))
    for z in zones:  # una zona que ya cubre un nivel de pivotes (a menos de una tolerancia) no se duplica
        if not any(
            lv.volume_confirmed
            and z.zone_low <= lv.zone_high + cluster_tol
            and z.zone_high >= lv.zone_low - cluster_tol
            for lv in levels
        ):
            levels.append(z)
    return sorted(levels, key=lambda lv: lv.price)


class KeyLevelsStrategy(BaseStrategy):
    """Entra cerca de un soporte (LONG) o una resistencia (SHORT) con el stop al otro lado del nivel."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "lookback", "pivot_width", "atr_period", "min_touches", "full_touches", "volume_bins")
        require_positive(p, "cluster_atr", "entry_atr", "stop_atr", "hvn_mult")
        if p["full_touches"] < p["min_touches"]:
            raise ValueError("full_touches no puede ser menor que min_touches")
        if p["confirm_bounce"] not in (0.0, 1.0):
            raise ValueError("confirm_bounce debe ser 0 o 1")
        if p["lookback"] < 4 * p["pivot_width"] + 1:
            raise ValueError("lookback es demasiado corto para pivot_width")
        self.lookback = int(p["lookback"])
        self.width = int(p["pivot_width"])
        self.atr_period = int(p["atr_period"])
        self.cluster_atr = p["cluster_atr"]
        self.min_touches = int(p["min_touches"])
        self.full_touches = int(p["full_touches"])
        self.entry_atr = p["entry_atr"]
        self.stop_atr = p["stop_atr"]
        self.bins = int(p["volume_bins"])
        self.hvn_mult = p["hvn_mult"]
        self.confirm = p["confirm_bounce"] == 1.0
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="niveles",
                horizon=Horizon.SHORT,
                description="Niveles clave: entra cerca de soportes/resistencias y zonas de volumen, stop al otro lado",
                params=p,
                min_history=self.atr_period + 2 * self.width + 1,
            )
        )

    def levels(self, bars: Sequence[Bar]) -> list[Level]:
        """Niveles vigentes con las velas dadas (solo las últimas ``lookback``)."""
        window = list(bars[-self.lookback :])
        return find_levels(
            window,
            pivot_width=self.width,
            cluster_tol=self.cluster_atr * atr(window, self.atr_period),
            min_touches=self.min_touches,
            volume_bins=self.bins,
            hvn_mult=self.hvn_mult,
        )

    def stop_price(self, level: Level, direction: Direction, bars: Sequence[Bar]) -> float:
        """Stop al otro lado del nivel: debajo de la zona en LONG, encima en SHORT."""
        a = atr(bars[-self.lookback :], self.atr_period)
        if direction is Direction.LONG:
            return level.zone_low - self.stop_atr * a
        return level.zone_high + self.stop_atr * a

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        levels = self.levels(bars)
        if not levels:
            return self._flat(instrument, now, "sin niveles clave fiables en la ventana")
        close = bars[-1].close
        reach = self.entry_atr * atr(bars[-self.lookback :], self.atr_period)
        rising = close > bars[-2].close
        supports = [lv for lv in levels if lv.price <= close and close - lv.price <= reach]
        resistances = [lv for lv in levels if lv.price > close and lv.price - close <= reach]
        near_support = max(supports, key=lambda lv: lv.price, default=None)
        near_resist = min(resistances, key=lambda lv: lv.price, default=None)
        pick: tuple[Level, Direction] | None = None
        if near_support and (not self.confirm or rising):
            pick = (near_support, Direction.LONG)
        if near_resist and (not self.confirm or not rising):
            d_res = near_resist.price - close
            if pick is None or d_res < close - pick[0].price:
                pick = (near_resist, Direction.SHORT)
        if pick is None:
            return self._flat(instrument, now, f"lejos de los niveles clave ({len(levels)} niveles) o sin rebote")
        level, direction = pick
        touches = level.touches if level.touches else self.min_touches
        strength = clip01(
            min(touches, self.full_touches) / self.full_touches + (0.25 if level.volume_confirmed else 0.0)
        )
        stop = self.stop_price(level, direction, bars)
        role = "soporte" if direction is Direction.LONG else "resistencia"
        origin = "pivotes" if level.kind == "pivot" else "zona de volumen"
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=strength,
            confidence=0.5,
            horizon=self.metadata.horizon,
            reason=(
                f"cerca de {role} {level.price:.2f} ({origin}, {level.touches} toques"
                f"{', con volumen' if level.volume_confirmed else ''}); "
                f"stop sugerido {stop:.2f} ({stop / close - 1:+.1%})"
            ),
            suggested_stop=stop,  # S33: el mismo nivel, como dato (el texto se queda para el diario)
        )
