"""Bolsa sintética para los tests de la competición de bots: precios inventados con el horario real de Nueva York."""

from __future__ import annotations

import json
import math
import random
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from core.contracts import AssetClass, Instrument
from core.market_calendar import UsMarketCalendar
from data.config import DataConfig, load_data_config
from data.intraday import SESSION_TIMEFRAMES
from data.models import RawBar

CALENDAR = UsMarketCalendar()
CONFIG = load_data_config()
FIRST = date(2025, 1, 2)
SYMBOLS = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")


class FakeMarket:
    """Precios por tramos de 15 minutos de cada valor. ``splits``: símbolo → (ex-date, ratio), como los da Yahoo."""

    def __init__(self, until: date = date(2026, 12, 24)) -> None:
        self.splits: dict[str, list[tuple[date, float]]] = {}
        self.down: set[str] = set()  # valores sin respuesta
        self.asked: list[tuple[str, str]] = []
        self.sessions = [
            d for n in range((until - FIRST).days + 1) if CALENDAR.is_trading_day(d := FIRST + timedelta(n))
        ]
        self._path: dict[str, dict[date, list[float]]] = {}

    def _prices(self, symbol: str) -> dict[date, list[float]]:
        if symbol not in self._path:
            rng = random.Random(symbol)
            price, drift = 100.0, 0.0
            days: dict[date, list[float]] = {}
            for n, day in enumerate(self.sessions):
                if n % 25 == 0:
                    drift = rng.choice((-1, 1)) * 0.0004  # tendencias de unas semanas, para que haya señales
                points = [price]
                for _ in range(26):
                    price *= math.exp(drift + 0.003 * rng.gauss(0, 1))
                    points.append(price)
                days[day] = points
            self._path[symbol] = days
        return self._path[symbol]

    def bars(self, instrument: Instrument, frame: str, start: datetime, end: datetime, now: datetime) -> list[RawBar]:
        """Velas cerradas en ``[start, end]``, con toda la historia en la escala de hoy (como Yahoo)."""
        session = CONFIG.sessions.close_for(instrument)
        step = {"15m": 1, "30m": 2, "1h": 4, "1d": 26}[frame]
        scale = math.prod(r for ex, r in self.splits.get(instrument.symbol, []) if ex <= now.date())
        out = []
        for day, points in self._prices(instrument.symbol).items():
            if not start.date() - timedelta(days=1) <= day <= end.date():
                continue
            closes = [c for _, c in session.hour_bars(day, SESSION_TIMEFRAMES.get(frame, timedelta(hours=1)))]
            if frame == "1d":
                closes = closes[-1:]
            for k, close in enumerate(closes):
                if start <= close <= end:
                    part = [p / scale for p in points[k * step : (k + 1) * step + 1]]
                    out.append(RawBar(close, part[0], max(part) * 1.0005, min(part) * 0.9995, part[-1], 1e6))
        return out

    def factory(self, now: datetime) -> object:
        market = self

        class Source:
            name = "yahoo"
            dropped_off_session = 0

            def __init__(self, spec: str) -> None:
                self.frame = spec.partition(":")[2] or "1d"
                if self.frame != "1d":
                    self.session_timeframe = self.frame

            def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
                market.asked.append((instrument.symbol, self.frame))
                if instrument.symbol in market.down:
                    raise ConnectionError("sin respuesta")
                return market.bars(instrument, self.frame, start, end, now)

        def make(spec: str, config: DataConfig) -> Source:
            return Source(spec)

        return make


def write_record(path: Path, day: date, symbols: Sequence[str] = SYMBOLS, frame: str = "1h") -> None:
    """La lista del día tal como la escribe el motor (``engine.realtime``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    assets = [{"symbol": s, "asset_class": AssetClass.STOCK.value, "source": f"yahoo:{frame}"} for s in symbols]
    path.write_text(json.dumps({"session": day.isoformat(), "assets": assets}), encoding="utf-8")


def night(day: date) -> datetime:
    """Las 22:30 UTC (17:30 en Nueva York en invierno): todas las velas de ``day`` ya están."""
    return datetime(day.year, day.month, day.day, 22, 30, tzinfo=UTC)
