"""Estrategia 12 — pares / spread estadístico (``pairs_v1``, horizonte SHORT). Ficha 6 de ``docs/investigacion/I4``.

**APAGADA por defecto: necesita cortos.** Con ``allow_short: false`` (``config/risk_limits``) todo voto es FLAT con el
motivo "pares desactivado: requiere cortos". Una pata siempre es SHORT: sin cortos no se opera solo la otra.
Además hace falta aprobar las dos patas a la vez (``risk/`` aprueba cada propuesta suelta): queda como propuesta en el
PR de C22, no se toca ``core/``.

Lógica (parámetros PROVISIONALES en ``config/strategies.example.yaml``, sección ``pairs_v1``; la lista fija de pares,
en ``pairs_v1_lista``, sin búsqueda automática de pares para no multiplicar el data snooping):

- Cada pata lee las dos series con el ``BarReader`` y ``as_of=now`` (point-in-time) y las alinea por fecha. El voto
  de la pata A y el de la B salen del mismo cálculo y son opuestos.
- **Formación** cada ``refit_bars`` (≈ ``refit_bars × 7/5`` días naturales, bloques anclados al calendario para que el
  resultado no dependa de cuántas velas se pasen): con las ``formation`` velas ANTERIORES al bloque actual, β por
  mínimos cuadrados de ln(A) sobre ln(B). El par solo vale si el estadístico de Engle-Granger (Dickey-Fuller sin
  retardos sobre los residuos) es menor que ``eg_critical`` (−3,34 ≈ p < 0,05 para dos series con constante, valor
  asintótico de MacKinnon). Simplificación: sin retardos aumentados.
- Spread s = ln(A) − β·ln(B); z = (s − media(s, ``z_window``)) / σ(s, ``z_window``), con β fija durante el bloque.
- **Entrada:** ``enter_z`` <= |z| < ``stop_z``. z > 0 → A caro: A SHORT y B LONG; z < 0 al revés.
- **Salida:** |z| <= ``exit_z`` → FLAT. **Ruptura del par:** |z| >= ``stop_z`` o ``max_hold_bars`` velas sin converger →
  FLAT, y no se vuelve a entrar hasta que |z| baje de ``enter_z``.
- Sin guardar estado (misma entrada → mismo voto): se rehace la máquina de estados con las últimas
  ``2 × max_hold_bars`` velas.
- ``strength`` = 0,5 + 0,5 × clip((|z| − ``enter_z``) / ``z_span``, 0..1). ``confidence`` = 0,5; 0,25 si el estadístico
  está a menos de 0,5 del valor crítico (cerca de p = 0,05).
- COSTES: dos patas = el doble de comisiones; el coste de préstamo del corto no lo modela ``risk/costs.py``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from core.config import load_config
from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError, Signal
from core.interfaces import BarReader
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "pairs_v1"
PAIRS_KEY = "pairs_v1_lista"
DISABLED_REASON = "pares desactivado: requiere cortos"

Pair = tuple[Instrument, Instrument]


def load_pairs() -> list[Pair]:
    """Lista fija de pares de ``config/strategies`` (``pairs_v1_lista``: ``{a, b, asset, exchange, currency}``)."""
    raw = load_config("strategies").get(PAIRS_KEY, [])
    if not isinstance(raw, list):
        raise ValueError(f"{PAIRS_KEY} debe ser una lista de pares")
    pairs: list[Pair] = []
    for entry in raw:
        if not isinstance(entry, dict) or not {"a", "b"} <= entry.keys():
            raise ValueError(f"{PAIRS_KEY}: cada par necesita 'a' y 'b'")
        asset = AssetClass(str(entry.get("asset", "etf")))
        exchange = entry.get("exchange")
        currency = str(entry.get("currency", "USD"))
        pairs.append(
            (
                Instrument(str(entry["a"]), asset, currency, None if exchange is None else str(exchange)),
                Instrument(str(entry["b"]), asset, currency, None if exchange is None else str(exchange)),
            )
        )
    return pairs


def ols(y: Sequence[float], x: Sequence[float]) -> tuple[float, float, list[float]]:
    """Mínimos cuadrados ``y = alfa + beta x``: devuelve ``(alfa, beta, residuos)``."""
    n = len(y)
    mx, my = sum(x) / n, sum(y) / n
    var = sum((v - mx) ** 2 for v in x)
    if var <= 0:
        raise ValueError("la serie B es constante: no hay regresión")
    beta = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True)) / var
    alpha = my - beta * mx
    return alpha, beta, [b - alpha - beta * a for a, b in zip(x, y, strict=True)]


def dickey_fuller_t(series: Sequence[float]) -> float:
    """Estadístico t de Dickey-Fuller sin retardos: Δe_t = γ e_(t-1) + ruido. Más negativo = más estacionaria."""
    lag, diff = series[:-1], [b - a for a, b in zip(series[:-1], series[1:], strict=True)]
    sxx = sum(v * v for v in lag)
    if sxx <= 0:
        return math.nan
    gamma = sum(a * d for a, d in zip(lag, diff, strict=True)) / sxx
    resid = [d - gamma * a for a, d in zip(lag, diff, strict=True)]
    dof = len(diff) - 1
    if dof < 1:
        return math.nan
    sigma2 = sum(r * r for r in resid) / dof
    if sigma2 <= 0:
        return -math.inf  # ajuste perfecto
    return gamma / math.sqrt(sigma2 / sxx)


@dataclass(frozen=True, slots=True)
class _PairState:
    """Resultado del cálculo de un par en ``now``."""

    direction_a: Direction
    z: float
    t_stat: float
    reason: str


class PairsStrategy(BaseStrategy):
    """Compra la pata barata y vende la cara cuando el spread de un par fijo se separa; APAGADA sin cortos."""

    def __init__(
        self,
        reader: BarReader,
        pairs: Sequence[Pair] | None = None,
        params: Mapping[str, float] | None = None,
        allow_short: bool | None = None,
    ) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "formation", "refit_bars", "z_window", "max_hold_bars")
        require_positive(p, "enter_z", "stop_z", "z_span")
        if not 0 <= p["exit_z"] < p["enter_z"] < p["stop_z"]:
            raise ValueError("hace falta 0 <= exit_z < enter_z < stop_z")
        if p["eg_critical"] >= 0:
            raise ValueError("eg_critical debe ser negativo (p. ej. -3.34)")
        if p["z_window"] < 5:
            raise ValueError("z_window debe ser al menos 5")
        self.reader = reader
        self.pairs = tuple(load_pairs() if pairs is None else pairs)
        for a, b in self.pairs:
            if a == b:
                raise ValueError("un par necesita dos activos distintos")
        if allow_short is None:
            from risk.limits import load_risk_limits  # import tardío: solo si no se indica

            allow_short = load_risk_limits().allow_short
        self.allow_short = allow_short
        self.formation = int(p["formation"])
        self.refit_days = max(1, round(p["refit_bars"] * 7 / 5))
        self.z_window = int(p["z_window"])
        self.max_hold = int(p["max_hold_bars"])
        self.enter_z, self.exit_z, self.stop_z = p["enter_z"], p["exit_z"], p["stop_z"]
        self.z_span = p["z_span"]
        self.eg_critical = p["eg_critical"]
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="relativo",
                horizon=Horizon.SHORT,
                description="Pares: spread de dos activos fijos; SHORT al caro y LONG al barato (requiere cortos)",
                params=p,
                min_history=1,
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if not self.allow_short:
            return self._flat(instrument, now, DISABLED_REASON)
        pair = next((p for p in self.pairs if instrument in p), None)
        if pair is None:
            return self._flat(instrument, now, "abstención: el activo no está en ningún par configurado")
        is_a = instrument == pair[0]
        state = self._pair_state(pair, now)
        if isinstance(state, str):
            return self._flat(instrument, now, state)
        direction = state.direction_a if is_a else _opposite(state.direction_a)
        strength = 0.5 + 0.5 * clip01((abs(state.z) - self.enter_z) / self.z_span)
        near = abs(state.t_stat - self.eg_critical) < 0.5
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=strength,
            confidence=0.25 if near else 0.5,
            horizon=self.metadata.horizon,
            reason=f"{state.reason} (z {state.z:+.2f}, t {state.t_stat:.2f}; {pair[0].symbol}/{pair[1].symbol})",
        )

    # ------------------------------------------------------------------------------------------ cálculo

    def _closes(self, pair: Pair, now: datetime) -> tuple[list[datetime], list[float], list[float]] | str:
        count = self.formation + self.refit_days + self.z_window + 2 * self.max_hold + 10
        series: list[dict[datetime, float]] = []
        for leg in pair:
            leg_bars = self.reader.latest(leg, as_of=now, count=count)
            if any(b.available_at > now for b in leg_bars):
                raise LookAheadError(f"{self.strategy_id}: el lector devolvió velas de {leg.symbol} del futuro")
            series.append({b.timestamp: b.close for b in leg_bars})
        times = sorted(series[0].keys() & series[1].keys())
        if not times:
            return "abstención: las dos patas no comparten fechas"
        return times, [math.log(series[0][t]) for t in times], [math.log(series[1][t]) for t in times]

    def _pair_state(self, pair: Pair, now: datetime) -> _PairState | str:
        data = self._closes(pair, now)
        if isinstance(data, str):
            return data
        times, la, lb = data
        newest = max(
            (b.timestamp for leg in pair for b in self.reader.latest(leg, as_of=now, count=1)), default=times[-1]
        )
        if times[-1] != newest:
            return "abstención: las patas no tienen la última vela en la misma fecha"
        block_start = date.fromordinal((times[-1].date().toordinal() // self.refit_days) * self.refit_days)
        idx = [i for i, t in enumerate(times) if t.date() < block_start]
        if len(idx) < self.formation or len(times) < self.formation + self.z_window:
            return f"historia insuficiente para formar el par ({len(idx)}/{self.formation} velas)"
        sel = idx[-self.formation :]
        try:
            _, beta, resid = ols([la[i] for i in sel], [lb[i] for i in sel])
        except ValueError as exc:
            return f"abstención: {exc}"
        t_stat = dickey_fuller_t(resid)
        if not t_stat < self.eg_critical:
            return f"par no válido: Engle-Granger t {t_stat:.2f} no supera {self.eg_critical:.2f}"
        spread = [a - beta * b for a, b in zip(la, lb, strict=True)]
        return self._replay(spread, t_stat)

    def _z_at(self, spread: Sequence[float], end: int) -> float:
        window = spread[end - self.z_window + 1 : end + 1]
        mean = sum(window) / len(window)
        sd = math.sqrt(sum((v - mean) ** 2 for v in window) / len(window))
        return 0.0 if sd == 0 else (spread[end] - mean) / sd

    def _replay(self, spread: Sequence[float], t_stat: float) -> _PairState | str:
        """Rehace la máquina de estados con las últimas ``2 × max_hold`` velas (sin estado guardado)."""
        last = len(spread) - 1
        first = max(self.z_window - 1, last - 2 * self.max_hold)
        position = 0  # +1 = A caro (A corto), -1 = A barato; 0 = fuera
        entered = first
        cooldown = False  # tras un plazo agotado o una ruptura: esperar a que |z| baje de enter_z
        why = "sin señal"
        z = 0.0
        for i in range(first, last + 1):
            z = self._z_at(spread, i)
            if position:
                if abs(z) <= self.exit_z or (z > 0) != (position > 0):
                    position, why = 0, "spread convergido"
                elif abs(z) >= self.stop_z:
                    position, cooldown, why = 0, True, "ruptura del par"
                elif i - entered >= self.max_hold:
                    position, cooldown, why = 0, True, "plazo agotado sin converger"
            if not position:
                if cooldown and abs(z) < self.enter_z:
                    cooldown = False
                if not cooldown and self.enter_z <= abs(z) < self.stop_z:
                    position, entered, why = (1 if z > 0 else -1), i, "spread separado"
                elif abs(z) >= self.stop_z:
                    cooldown, why = True, "ruptura del par"
        if not position:
            return f"{why}: sin posición (z {z:+.2f})"
        direction_a = Direction.SHORT if position > 0 else Direction.LONG
        return _PairState(
            direction_a, z, t_stat, f"{'A caro' if position > 0 else 'A barato'}: pata A {direction_a.value}"
        )


def _opposite(direction: Direction) -> Direction:
    return Direction.LONG if direction is Direction.SHORT else Direction.SHORT
