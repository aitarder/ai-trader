"""Volatilidad objetivo de la cartera (bloque S10, ficha 10 de I4). Determinista: sin IA ni azar.

Cada operación ya arriesga lo mismo en dinero (stop por ATR). Esto limita el riesgo de la cartera ENTERA: si todo
se vuelve volátil a la vez, una entrada nueva se recorta para que la volatilidad anualizada de la cartera que
quedaría no pase de ``target_vol``. Nunca aumenta una posición (sin apalancamiento) y no toca las abiertas
(reducirlas necesitaría órdenes que el contrato no tiene): solo frena entradas nuevas.

Cálculo (point-in-time, con el ``BarReader`` y ``as_of = now``):
- Fechas = las de los últimos ``window`` retornos diarios del activo nuevo (cierre a cierre). Con velas intradía
  (1 h, 30 o 15 min) se toma la última vela de cada día como su cierre y se leen las velas que hagan falta para
  cubrir ``window`` días (antes se trataba cada vela como un día: con velas de 1 h casi nunca había historia
  suficiente y la entrada no se limitaba).
- Peso de cada posición = cantidad × último precio / capital asignado (con signo; el activo nuevo suma su posición
  actual y la entrada). Retorno de la cartera en cada fecha = Σ peso × retorno del activo esa fecha (sin vela esa
  fecha, p. ej. bolsa en fin de semana, cuenta 0).
- Varianza muestral × ``periods_per_year`` (365 si el activo nuevo es cripto, si no 252) → volatilidad anualizada.
- La entrada se escala por s ∈ [0, 1], el mayor con vol(s) <= ``target_vol`` (vol(s)² es un polinomio de grado 2 en
  s). Si ya la cartera sin la entrada está por encima y la entrada no la baja → s = 0.
- Si el activo nuevo no tiene ``min_returns`` retornos, no se limita (el director tampoco propone sin historia).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Bar, Instrument, LookAheadError, PortfolioState
from core.interfaces import BarReader


@dataclass(frozen=True, slots=True)
class VolTargetParams:
    """Sección ``vol_target`` de ``config/risk_limits``."""

    enabled: bool = True
    target_vol: float = 0.10  # volatilidad anual de la cartera (PROVISIONAL, ficha 10 de I4)
    window: int = 20  # retornos diarios para medirla
    min_returns: int = 10

    def __post_init__(self) -> None:
        if not 0 < self.target_vol <= 2:
            raise ValueError("vol_target.target_vol debe estar en (0, 2]")
        if not 2 <= self.min_returns <= self.window:
            raise ValueError("vol_target: hace falta 2 <= min_returns <= window")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> VolTargetParams:
        if not data:
            return cls(enabled=False)
        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("vol_target.enabled debe ser true o false")
        values: dict[str, Any] = {}
        for key, kind in (("target_vol", float), ("window", int), ("min_returns", int)):
            if key in data:
                raw = data[key]
                if isinstance(raw, bool) or not isinstance(raw, int | float) or (kind is int and raw != int(raw)):
                    raise ValueError(f"vol_target.{key} debe ser un número{' entero' if kind is int else ''}")
                values[key] = kind(raw)
        return cls(enabled=enabled, **values)


def load_vol_target_params() -> VolTargetParams:
    return VolTargetParams.from_dict(load_config("risk_limits").get("vol_target"))


@dataclass(frozen=True, slots=True)
class VolLimit:
    """Resultado: escala permitida de la entrada y volatilidades anualizadas (None si no se pudo medir)."""

    scale: float
    before: float | None = None
    after: float | None = None


def _daily_returns(bars: Sequence[Bar]) -> dict[date, float]:
    """Retornos cierre a cierre por día; con velas intradía, el cierre de un día es su última vela."""
    closes: dict[date, float] = {}
    for bar in bars:
        closes[bar.timestamp.date()] = bar.close  # en orden: la última vela del día se queda
    days = sorted(closes)
    return {cur: closes[cur] / closes[prev] - 1 for prev, cur in zip(days, days[1:], strict=False)}


_DAY = timedelta(days=1)
_INTRADAY = timedelta(hours=20)


def _var(xs: Sequence[float]) -> float:
    m = sum(xs) / len(xs)
    return sum((x - m) ** 2 for x in xs) / (len(xs) - 1)


def _cov(xs: Sequence[float], ys: Sequence[float]) -> float:
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / (len(xs) - 1)


class PortfolioVolTarget:
    """Calcula cuánto de una entrada cabe sin pasar la volatilidad objetivo de la cartera."""

    def __init__(self, reader: BarReader, params: VolTargetParams | None = None) -> None:
        self.reader = reader
        self.params = params if params is not None else load_vol_target_params()

    def _bars(self, instrument: Instrument, now: datetime) -> list[Bar]:
        count = self.params.window + 1
        bars = self.reader.latest(instrument, as_of=now, count=count)
        if len(bars) >= 2:
            spacing = bars[-1].timestamp - bars[-2].timestamp
            if timedelta(0) < spacing < _INTRADAY:  # velas intradía: las de ``window`` días (24 h por día de sobra)
                bars = self.reader.latest(instrument, as_of=now, count=count * math.ceil(_DAY / spacing) + 1)
        if any(b.available_at > now for b in bars):
            raise LookAheadError(f"el lector devolvió velas de {instrument.symbol} posteriores a {now.isoformat()}")
        return bars

    def limit(
        self, state: PortfolioState, instrument: Instrument, signed_quantity: float, price: float, now: datetime
    ) -> VolLimit:
        """Escala máxima (0..1) de una entrada de ``signed_quantity`` unidades (+ compra, − venta) a ``price``."""
        p = self.params
        if not p.enabled or signed_quantity == 0:
            return VolLimit(1.0)
        new = _daily_returns(self._bars(instrument, now))
        dates = sorted(new)[-p.window :]
        if len(dates) < p.min_returns:
            return VolLimit(1.0)
        capital = state.allocated_capital
        base = [0.0] * len(dates)
        for pos in state.positions:
            if pos.quantity == 0:
                continue
            rets = new if pos.instrument == instrument else _daily_returns(self._bars(pos.instrument, now))
            weight = pos.quantity * pos.last_price / capital
            for k, d in enumerate(dates):
                base[k] += weight * rets.get(d, 0.0)
        dw = signed_quantity * price / capital
        cand = [dw * new[d] for d in dates]
        periods = 365 if instrument.asset_class is AssetClass.CRYPTO else 252
        target_var = p.target_vol**2 / periods
        v_b, c_bc, v_c = _var(base), _cov(base, cand), _var(cand)

        def annual(s: float) -> float:
            return math.sqrt(max(0.0, v_b + 2 * s * c_bc + s * s * v_c) * periods)

        if v_b + 2 * c_bc + v_c <= target_var:
            scale = 1.0
        elif v_c <= 0:
            scale = 0.0
        else:  # mayor s en [0, 1] con v_c·s² + 2·c·s + (v_b − T) <= 0
            disc = c_bc * c_bc - v_c * (v_b - target_var)
            if disc < 0:
                scale = 0.0
            else:
                lo = (-c_bc - math.sqrt(disc)) / v_c
                hi = (-c_bc + math.sqrt(disc)) / v_c
                scale = min(1.0, hi) if hi >= max(0.0, lo) else 0.0
                scale = max(0.0, scale)
        return VolLimit(scale, annual(0.0), annual(scale))
