"""Un día de bolsa entero con los ajustes de la Surface: el motor de verdad con un Yahoo y un IBKR de mentira.

``python -m tests.helpers_dia_completo`` hace vivir ``engine.live.main --bucle`` desde antes de la apertura del lunes
21-12-2026 hasta un rato después de la del martes, con TODO encendido a la vez: lista del día del escáner con rotación,
velas de 15, 30 y 60 minutos, precios en directo entre velas, noticias de IBKR, calendario, informes, banquillo, pesos
por estrategia, tipo de mercado y ML. A media sesión del lunes el motor se cierra y se vuelve a abrir.

Va en un proceso aparte (lo lanza ``test_e2e_dia_completo.py``) porque la carpeta de datos (``AI_TRADER_HOME``) se lee
al importar, igual que en la app. Solo son de mentira la red (``yfinance``, IBKR) y el reloj: la configuración, el
almacén, el diario y el estado son archivos de verdad dentro de esa carpeta. Al acabar deja en ``ibkr.json`` lo que
tendría IBKR: órdenes, ejecuciones y posiciones.

``python -m tests.helpers_dia_completo 1d`` vive el paso a velas de 1 día (decisión #56) en la Navidad de 2026: el
jueves 24, con cierre a las 13:00 de Nueva York, el bot opera aún con las de antes; el viernes, festivo, se cambia la
configuración y se abre; el sábado se reinicia con las órdenes en cola, y el lunes 28 abre la bolsa y vuelve a decidir.
"""

from __future__ import annotations

import json
import math
import os
import random
import shutil
import subprocess
import sys
import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from core.config import load_config
from core.contracts import AssetClass, Bar, Instrument
from core.market_calendar import UsMarketCalendar
from core.paths import project_root
from execution.ibkr_client import BrokerPosition, ContractSpec, OrderRequest, SecType
from tests.helpers_execution import ACCOUNT
from tests.helpers_yahoo import Table, Tables
from tools.simulacro import SimIbkrClient

ROOT = Path(__file__).resolve().parents[1]
NY = ZoneInfo("America/New_York")
MINUTE = timedelta(minutes=1)
START = datetime(2026, 12, 21, 13, 0, tzinfo=UTC)  # lunes, 8:00 en Nueva York
RESTART = datetime(2026, 12, 21, 17, 2, tzinfo=UTC)
END = datetime(2026, 12, 22, 15, 20, tzinfo=UTC)
FIRST_DAY = date(2025, 9, 1)  # velas diarias desde aquí...
FIRST_INTRADAY = date(2026, 10, 5)  # ...y de 15 minutos desde aquí
SESSION = 390  # minutos de una sesión normal

FIXED = ["AAPL", "MSFT", "AMZN", "GOOGL", "META", "JPM", "XOM", "UNH", "COST", "AVGO"]
SCANNED = ["AMD", "NFLX", "ORCL", "CRM", "INTC", "QCOM", "MU", "CSCO", "SHOP", "UBER", "COIN", "PLTR", "RBLX", "RDDT"]
SCANNED += ["GIS", "HII", "XPEV", "DIS", "BAC", "SLB", "BMY", "NKE", "CAT", "BA"]
FOREIGN = "NVDA"  # 1.000 acciones que ya estaban en la cuenta y no son del bot (IBKR_IGNORAR)
UNKNOWN = "MMC"  # sigue en la lista del escáner, pero Yahoo ya no la conoce
JUMP = ("AAPL", datetime(2026, 12, 21, 16, 7, tzinfo=UTC), 1.03)
NEWS = ("JPM", datetime(2026, 12, 21, 15, 40, tzinfo=UTC), "SEC charges JPM over accounting irregularities")
EARNINGS = ("COST", date(2026, 12, 21))

SWITCH = datetime(2026, 12, 25, 16, 50, tzinfo=UTC)  # Navidad: se cierra el motor y se pasa a velas de 1 día
QUEUED_RESTART = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
MONDAY_OPEN = datetime(2026, 12, 28, 14, 30, tzinfo=UTC)
DAILY_END = datetime(2026, 12, 28, 22, 45, tzinfo=UTC)
DAILY_EARNINGS = ("GOOGL", date(2026, 12, 29))  # el martes: el viernes faltan dos días de bolsa; el lunes, uno


@dataclass(frozen=True)
class Stretch:
    """Un rato con el motor abierto: en qué velas opera y hasta cuándo."""

    frames: tuple[str, ...]
    until: datetime


@dataclass(frozen=True)
class Scenario:
    """Los días que se viven. Entre tramo y tramo, el motor se cierra y se vuelve a abrir a los 7 minutos."""

    start: datetime
    stretches: tuple[Stretch, ...]
    earnings: tuple[str, date]
    seed: int


INTRADAY, DAILY = ("15m", "30m", "1h"), ("1d",)
SCENARIOS = {
    "intradia": Scenario(START, (Stretch(INTRADAY, RESTART), Stretch(INTRADAY, END)), EARNINGS, seed=2026),
    "1d": Scenario(
        datetime(2026, 12, 24, 13, 0, tzinfo=UTC),
        (Stretch(INTRADAY, SWITCH), Stretch(DAILY, QUEUED_RESTART), Stretch(DAILY, DAILY_END)),
        DAILY_EARNINGS,
        seed=450,  # con este mercado hay de todo: entradas el jueves, órdenes en cola, un stop y una venta parcial
    ),
}

Candle = tuple[datetime, datetime, dict[str, float]]  # apertura, cierre y columnas de Yahoo


class Clock:
    """La hora simulada: solo avanza cuando el motor duerme."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


class TurnedOffError(Exception):
    """Alguien cierra el motor (o acaba la simulación)."""


# ------------------------------------------------------------------------------------------------------- mercado


class Market:
    """Precios inventados con semilla fija: minuto a minuto los días que se viven; los anteriores, más gruesos."""

    def __init__(self, scenario: Scenario) -> None:
        calendar = UsMarketCalendar()
        start, end = scenario.start, scenario.stretches[-1].until
        self.start = start
        self.earnings = scenario.earnings
        days = [FIRST_DAY + timedelta(days=i) for i in range((end.date() - FIRST_DAY).days + 1)]
        self.sessions = {day: hours for day in days if (hours := calendar.session(day)) is not None}
        self.past: dict[str, list[Candle]] = {}
        self.live: dict[str, list[Candle]] = {}
        self._past_candles: dict[tuple[str, int], list[tuple[datetime, dict[str, float]]]] = {}
        for k, symbol in enumerate([*FIXED, *SCANNED, FOREIGN, "SPY", "^VIX"]):
            path = self._path(symbol, random.Random(scenario.seed + k), trend=(k % 5 - 1.5) * 0.0012)
            self.past[symbol] = [c for c in path if c[0] < start]
            self.live[symbol] = [c for c in path if c[0] >= start]

    def _path(self, symbol: str, rng: random.Random, trend: float) -> list[Candle]:
        price = 20.0 if symbol == "^VIX" else rng.uniform(30, 300)
        out: list[Candle] = []
        for day, (opens, closes) in self.sessions.items():
            width = MINUTE if day >= self.start.date() else 15 * MINUTE if day >= FIRST_INTRADAY else closes - opens
            pieces = int((closes - opens) / width)
            wick = 1 + 0.004 / math.sqrt(pieces)
            price *= math.exp(rng.gauss(0, 0.01))  # hueco de apertura
            for k in range(pieces):
                at, first = opens + width * k, price
                price *= math.exp(rng.gauss(trend / pieces, 0.018 / math.sqrt(pieces)))
                if (symbol, at + width) == JUMP[:2]:
                    price *= JUMP[2]
                row = {"Open": first, "High": max(first, price) * wick, "Low": min(first, price) / wick}
                row |= {"Close": price, "Volume": 1.6e6 / pieces * rng.uniform(0.9, 1.1)}
                out.append((at, at + width, row))
        return out

    def _grouped(self, pieces: Sequence[Candle], minutes: int) -> list[tuple[datetime, dict[str, float]]]:
        groups: dict[datetime, list[dict[str, float]]] = {}
        for at, _, row in pieces:
            opens, _ = self.sessions[at.date()]
            if minutes == SESSION or at.date() >= FIRST_INTRADAY:
                groups.setdefault(at - (at - opens) % timedelta(minutes=minutes), []).append(row)
        return [
            (
                at.astimezone(NY),
                {
                    "Open": rows[0]["Open"],
                    "High": max(r["High"] for r in rows),
                    "Low": min(r["Low"] for r in rows),
                    "Close": rows[-1]["Close"],
                    "Volume": sum(r["Volume"] for r in rows),
                },
            )
            for at, rows in groups.items()
        ]

    def candles(self, symbol: str, minutes: int, now: datetime) -> list[tuple[datetime, dict[str, float]]]:
        """Velas por su hora de apertura, incluida la que está a medias (Yahoo también la devuelve)."""
        key = (symbol, minutes)
        if key not in self._past_candles:
            self._past_candles[key] = self._grouped(self.past.get(symbol, []), minutes)
        return self._past_candles[key] + self._grouped([c for c in self.live.get(symbol, []) if c[1] <= now], minutes)

    def last_session(self, symbol: str, now: datetime) -> list[Candle]:
        """Lo que va de sesión o, si hoy aún no hay ninguna vela, la anterior entera (como Yahoo con ``period=1d``)."""
        done = [c for c in [*self.past.get(symbol, [])[-26:], *self.live.get(symbol, [])] if c[1] <= now]
        return [c for c in done if c[0].date() == done[-1][0].date()]

    def price(self, symbol: str, now: datetime) -> float:
        return self.last_session(symbol, now)[-1][2]["Close"]

    def is_open(self, now: datetime) -> bool:
        opens, closes = self.sessions.get(now.date(), (now, now))
        return opens <= now < closes

    def opening(self, symbol: str, day: date) -> float:
        """El precio de la subasta de apertura: al que salen las órdenes que esperaban en cola."""
        return next(row["Open"] for at, _, row in self.live[symbol] if at.date() == day)


# --------------------------------------------------------------------------------------------------- Yahoo e IBKR


def fake_yfinance(market: Market, clock: Clock) -> types.ModuleType:
    minutes_of = {"15m": 15, "30m": 30, "1h": 60, "1d": SESSION}

    class Ticker:
        def __init__(self, symbol: str) -> None:
            self.symbol = symbol

        @property
        def calendar(self) -> dict[str, list[date]]:
            symbol, day = market.earnings
            return {"Earnings Date": [day if self.symbol == symbol else date(2027, 2, 4)]}

        def get_earnings_dates(self, limit: int) -> None:
            return None

        def history(self, *, start: date, end: date, interval: str, **_: object) -> Table:
            rows = market.candles(self.symbol, minutes_of[interval], clock())
            return Table((at, row) for at, row in rows if start <= at.date() < end)

    def download(symbols: Sequence[str], *, period: str, interval: str, **_: object) -> Tables:
        now = clock()
        known = [s for s in symbols if s in market.live]
        if interval == "1m":
            return Tables({s: Table((at, row) for at, _, row in market.last_session(s, now)) for s in known})
        assert (period, interval) == ("3mo", "1d")
        since = now - timedelta(days=92)
        return Tables({s: Table(r for r in market.candles(s, SESSION, now) if r[0] >= since) for s in known})

    module = types.ModuleType("yfinance")
    module.__dict__.update(Ticker=Ticker, download=download)
    return module


class Gateway(SimIbkrClient):
    """El IBKR falso con los precios del mercado inventado y sus noticias.

    Las órdenes a mercado salen al momento con la bolsa abierta; con la bolsa cerrada esperan en cola a que abra."""

    def __init__(self, market: Market, clock: Clock) -> None:
        super().__init__()
        self._market = market
        self._clock = clock
        self._checked = clock()
        self._placed: dict[str, datetime] = {}
        held = ContractSpec(SecType.STOCK, FOREIGN, "USD", "SMART")
        self.broker_positions[held.key] = BrokerPosition(ACCOUNT, held, 1000.0, 150.0)

    def market_price(self, contract: ContractSpec) -> float | None:
        self._need()
        return self._market.price(contract.symbol, self._clock())

    def place_order(self, request: OrderRequest) -> int:
        number = super().place_order(request)
        self._placed[request.order_ref] = self._clock()
        return number

    def _waiting(self) -> list[tuple[str, str]]:
        """(referencia, símbolo) de las órdenes a mercado sin ejecutar."""
        orders = self.orders.items()
        return [
            (ref, o.request.contract.symbol)
            for ref, o in orders
            if o.request.order_type == "MKT" and not o.status.is_terminal
        ]

    def pump(self) -> None:
        super().pump()
        now = self._clock()
        if self._market.is_open(now):
            for ref, symbol in self._waiting():
                self._fill(ref, self._market.price(symbol, now), now)

    def pass_time(self) -> None:
        """Las órdenes en cola al abrir la bolsa y los stops vivos contra cada minuto que ha pasado, esté o no conectado
        el motor."""
        since, self._checked = self._checked, self._clock()
        for opens, _ in self._market.sessions.values():
            if since < opens <= self._checked:
                for ref, symbol in self._waiting():
                    self._fill(ref, self._market.opening(symbol, opens.date()), opens)
        alive = {o.request.contract.symbol for o in self.orders.values() if not o.status.is_terminal}
        minutes: dict[datetime, dict[str, Bar]] = {}
        for symbol in sorted(alive):
            for _, closes, row in self._market.live[symbol]:
                if since < closes <= self._checked:
                    prices = (row["Open"], row["High"], row["Low"], row["Close"], row["Volume"])
                    bar = Bar(Instrument(symbol, AssetClass.STOCK), closes, closes, *prices)
                    minutes.setdefault(closes, {})[symbol] = bar
        for at in sorted(minutes):
            self.process_bar(minutes[at], at)

    def news_providers(self) -> list[str]:
        self._need()
        return ["BRFG", "BRFUPDN", "DJNL"]

    def historical_news(
        self, contract: ContractSpec, provider_codes: Sequence[str], count: int
    ) -> list[tuple[datetime, str, str, str]]:
        self._need()
        symbol, at, text = NEWS
        published = contract.symbol == symbol and at <= self._clock()
        return [(at, provider_codes[0], "BRFG$1", text)] if published else []

    def summary(self) -> dict[str, Any]:
        orders = [
            {
                "symbol": o.request.contract.symbol,
                "type": o.request.order_type,
                "side": o.request.action.value,
                "quantity": o.request.quantity,
                "alive": not o.status.is_terminal,
                "placed": self._placed[ref].isoformat(),
            }
            for ref, o in self.orders.items()
        ]
        fills = [
            {"symbol": e.symbol, "type": e.order_type, "quantity": e.signed_qty, "at": e.time.isoformat()}
            for e in self.log
        ]
        positions = {p.contract.symbol: p.quantity for p in self.broker_positions.values()}
        return {"orders": orders, "fills": fills, "positions": positions}


# ------------------------------------------------------------------------------------------------------ la jornada


@dataclass(frozen=True)
class Day:
    """Lo que deja una jornada: la salida del motor, el diario y lo que tendría IBKR."""

    home: Path
    out: str
    err: str
    journal: list[dict[str, Any]]
    ibkr: dict[str, Any]

    def notes(self, text: str) -> list[tuple[datetime, str | None, str]]:
        """(hora, símbolo, texto) de las notas del diario que contienen ``text``."""
        rows = [r for r in self.journal if r["type"] == "note" and text in r["message"]]
        return [(datetime.fromisoformat(r["at"]), (r["instrument"] or {}).get("symbol"), r["message"]) for r in rows]

    def check_clean(self) -> None:
        """Ni un error, ni un aviso, ni un descuadre."""
        assert not [x for x in self.err.splitlines() if "rror" in x or "AVISO" in x or "Traceback" in x]
        for bad in ("rror", "fallid", "no se pudo", "descuadre", "AVISO", "sin stop"):
            assert self.notes(bad) == []


def live_through(home: Path, scenario: str) -> Day:
    """Vive ``scenario`` en un proceso aparte, con ``home`` como carpeta de datos, y lee lo que ha dejado."""
    (home / "config").mkdir()
    for example in (ROOT / "config").glob("*.example.yaml"):
        shutil.copy(example, home / "config")
    keys = ("IBKR_", "ANTHROPIC_", "FINNHUB_", "NTFY_")  # las de quien lanza los tests no pintan nada aquí
    env = {k: v for k, v in os.environ.items() if not k.startswith(keys)}
    env |= {"AI_TRADER_HOME": str(home), "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}
    done = subprocess.run(
        [sys.executable, "-m", "tests.helpers_dia_completo", scenario],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=600,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    journal = (home / "engine_state" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    ibkr = json.loads((home / "ibkr.json").read_text(encoding="utf-8"))
    return Day(home, done.stdout, done.stderr, [json.loads(line) for line in journal], ibkr)


def change_settings(home: Path, name: str, changes: Mapping[str, Any]) -> None:
    data = load_config(name)
    for key, value in changes.items():
        data[key] = {**data[key], **value} if isinstance(value, dict) else value
    (home / "config" / f"{name}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def set_frames(home: Path, frames: Sequence[str]) -> None:
    """En qué velas opera: las de los valores del escáner y las de la lista fija (1 h, o 1 día si todo va en 1 día)."""
    source = "yahoo:1d" if tuple(frames) == DAILY else "yahoo:1h"
    stock = {"asset_class": "stock", "currency": "USD", "source": source}
    universe = [{"symbol": symbol, **stock} for symbol in FIXED]
    change_settings(home, "live", {"universe": universe, "realtime": {"scanner_timeframes": list(frames)}})


def write_settings(home: Path) -> None:
    """Los ajustes locales de la Surface (mandan sobre los de ejemplo), y encendido también lo que allí está apagado."""
    change = partial(change_settings, home)
    change(
        "live",
        {
            "live_analysis": {"enabled": True},
            "live_pro": {"calendar": True, "news": True, "ibkr_news": True, "briefings": True},
            "realtime": {"enabled": True, "scanner_source": "yahoo:1h"},
        },
    )
    change(
        "scanner",
        {
            "enabled": True,
            "max_picks": 12,
            "rotation": {"enabled": True},
            "ibkr": {"instruments": ["STK"]},
            "fallback": {"stocks": [*SCANNED, FOREIGN, UNKNOWN], "etfs": []},
        },
    )
    # Aquí una orden se ejecuta al enviarla o espera a la apertura: aguardar 5 s de reloj por cada una no sirve.
    change("execution", {"ibkr": {"entry_fill_wait_s": 0.25}})
    change("portfolio", {"market_type": {"enabled": True}})
    change("strategy_selection", {"enabled": True})
    # El .env es el que copia la app al instalarse, con sus comentarios al lado de cada ajuste vacío, y tres cambios.
    mine = {"IBKR_PORT": "4002", "IBKR_ACCOUNT": ACCOUNT, "IBKR_IGNORAR": FOREIGN}
    factory = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    lines = [f"{name}={mine[name]}" if (name := line.split("=")[0]) in mine else line for line in factory]
    (home / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(name: str = "intradia") -> int:
    scenario = SCENARIOS[name]
    home = project_root()
    write_settings(home)
    clock, market = Clock(scenario.start), Market(scenario)
    gateway = Gateway(market, clock)
    sys.modules["yfinance"] = fake_yfinance(market, clock)
    sys.modules["ib_async"] = None  # type: ignore[assignment]  # el escáner de IBKR no responde: usa su lista

    import data.sources.yahoo as yahoo
    import execution.yahoo_quotes as quotes
    from engine import live

    class SimulatedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return clock().astimezone(tz)

    yahoo.__dict__["datetime"] = SimulatedDatetime
    real_feed = quotes.YahooQuoteFeed
    quotes.YahooQuoteFeed = partial(real_feed, monotonic=lambda: clock().timestamp())  # type: ignore[misc,assignment]

    def sleep_until(end: datetime, seconds: float) -> None:
        clock.now += timedelta(seconds=seconds)
        gateway.pass_time()
        if clock.now >= end:
            raise TurnedOffError

    for stretch in scenario.stretches:
        if clock.now > scenario.start:
            clock.now += timedelta(minutes=7)  # lo que se tarda en volver a abrirlo
            gateway.pass_time()
        set_frames(home, stretch.frames)
        sleep = partial(sleep_until, stretch.until)
        try:
            code = live.main(["--bucle"], clock=clock, sleep=sleep, client_factory=lambda: gateway)
        except TurnedOffError:
            continue
        print(f"el motor se ha parado solo a las {clock():%d-%m %H:%M} (código {code})", file=sys.stderr)
        return 1
    (home / "ibkr.json").write_text(json.dumps(gateway.summary()), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
