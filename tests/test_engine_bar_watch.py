"""Si dejan de llegar velas con la bolsa abierta, el motor lo dice (yfinance no da error: devuelve una tabla vacía)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Instrument
from core.market_calendar import UsMarketCalendar
from data.config import DataConfig, load_data_config
from data.models import RawBar
from data.store import BarStore, MemoryBackend
from engine.bar_watch import PATIENCE, BarWatch, bar_late
from engine.journal import MemoryJournal
from engine.live import LiveAsset, LiveConfig, LiveSession, build_session
from engine.runner import EngineConfig
from product_api.notificaciones import messages_from_entries
from tests.helpers_execution import FakeIbkrClient, make_settings

QUARTER = timedelta(minutes=15)
HOUR = timedelta(hours=1)
GRACE = timedelta(minutes=20)
SESSIONS = load_data_config().sessions
AAPL = Instrument("AAPL", AssetClass.STOCK)
OPEN = datetime(2026, 12, 21, 14, 30, tzinfo=UTC)  # lunes, 9:30 en Nueva York
SYMBOLS = ("AAPL", "MSFT", "AMZN", "JPM", "XOM")


@pytest.mark.parametrize(
    ("spacing", "last", "minutes", "expected"),
    [
        (QUARTER, None, 35, None),  # recién abierta: la primera vela aún puede estar llegando
        (QUARTER, OPEN - 17 * HOUR, 36, True),  # la última es del viernes
        (QUARTER, OPEN + QUARTER, 36, False),
        (QUARTER, OPEN + QUARTER, 51, True),
        (HOUR, OPEN - 17 * HOUR, 60, None),
        (HOUR, OPEN + HOUR, 135, False),
        (HOUR, OPEN + HOUR, 141, True),
        (timedelta(days=1), None, 300, None),  # diaria sin saber cuál le toca
        (None, None, 300, None),
        (QUARTER, OPEN, 390, None),  # cerrada
        (QUARTER, OPEN, -60, None),
    ],
)
def test_cuando_le_falta_una_vela(
    spacing: timedelta | None, last: datetime | None, minutes: int, expected: bool | None
) -> None:
    now = OPEN + timedelta(minutes=minutes)
    assert bar_late(AAPL, spacing, last, now, SESSIONS, GRACE) is expected


def test_festivos_cierres_anticipados_y_otros_mercados() -> None:
    def late(instrument: Instrument, last: datetime, now: datetime) -> bool | None:
        return bar_late(instrument, QUARTER, last, now, SESSIONS, GRACE)

    christmas_eve = datetime(2026, 12, 24, 18, 0, tzinfo=UTC)  # cierra a las 13:00 de Nueva York
    assert late(AAPL, christmas_eve - 2 * HOUR, christmas_eve - QUARTER) is True
    assert late(AAPL, christmas_eve, christmas_eve + HOUR) is None
    assert late(AAPL, christmas_eve, christmas_eve + timedelta(days=1)) is None  # Navidad
    coin = Instrument("BTC/USD", AssetClass.CRYPTO)
    assert late(coin, christmas_eve, christmas_eve + timedelta(days=1)) is True  # cripto no cierra
    assert late(coin, christmas_eve, christmas_eve + QUARTER) is False
    london = Instrument("VOD", AssetClass.STOCK, "GBP", "LSE")
    assert late(london, christmas_eve - 2 * HOUR, christmas_eve - 7 * HOUR) is None  # sin calendario de festivos


def test_un_aviso_por_corte_y_otro_al_volver() -> None:
    watch = BarWatch()
    down, up = dict.fromkeys(SYMBOLS, True), dict.fromkeys(SYMBOLS, False)
    assert watch.check(down, OPEN) is None  # puede ser un corte de un momento
    assert watch.check(up, OPEN + timedelta(minutes=5)) is None
    assert watch.check(down, OPEN + timedelta(minutes=10)) is None  # la cuenta empieza de nuevo
    assert watch.check(down, OPEN + PATIENCE) is None
    text = watch.check(down, OPEN + timedelta(minutes=10) + PATIENCE)
    assert text is not None and "de 5 de 5 activos" in text and "(AAPL, MSFT, AMZN y 2 más)" in text
    assert watch.check(down, OPEN + 3 * HOUR) is None  # ya está dicho
    assert watch.check({}, OPEN + timedelta(days=1)) is None  # al abrir al día siguiente aún no se sabe
    back = watch.check(up, OPEN + timedelta(days=1, hours=1))
    assert back is not None and "vuelven a llegar" in back
    assert watch.check(up, OPEN + timedelta(days=1, hours=2)) is None


def test_un_valor_suspendido_no_es_un_fallo_de_la_fuente() -> None:
    watch = BarWatch()
    late = {f"V{k}": k == 0 for k in range(10)}
    assert [watch.check(late, OPEN + k * HOUR) for k in range(5)] == [None] * 5


class FakeYahoo:
    """Velas de 15 minutos o de 1 día. ``down``: símbolos que Yahoo deja de dar (tabla vacía, sin error)."""

    name = "yahoo"

    def __init__(self, *, daily: bool = False) -> None:
        self.session_timeframe = None if daily else "15m"
        self.down: set[str] = set()

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
        if instrument.symbol in self.down:
            return []
        out: list[RawBar] = []
        for back in range(12, -1, -1):
            day = (end - timedelta(days=back)).date()
            if not UsMarketCalendar().is_trading_day(day):
                continue
            hours = SESSIONS.close_for(instrument)
            daily = self.session_timeframe is None
            for close in [hours.close_utc(day)] if daily else [c for _, c in hours.hour_bars(day, QUARTER)]:
                if start <= close <= end:
                    out.append(RawBar(close, 100.0, 100.5, 99.5, 100.0, 1e6))
        return out


def live_session(tmp_path: Path, source: FakeYahoo, spec: str = "yahoo:15m") -> tuple[LiveSession, MemoryJournal]:
    def factory(_: str, config: DataConfig) -> FakeYahoo:
        return source

    journal = MemoryJournal()
    session = build_session(
        client=FakeIbkrClient(),
        config=LiveConfig(
            assets=tuple(LiveAsset(Instrument(s, AssetClass.STOCK), spec) for s in SYMBOLS),
            history_start=OPEN - timedelta(days=10),
            lock_path=tmp_path / "l.lock",
        ),
        store=BarStore(MemoryBackend()),
        data_config=load_data_config(),
        journal=journal,
        settings=make_settings(tmp_path),
        engine_config=EngineConfig(lookback_bars=300, state_path=tmp_path / "state.json"),
        capital=10_000.0,
        source_factory=factory,
    )
    return session, journal


def test_yahoo_deja_de_dar_velas_a_media_sesion(tmp_path: Path) -> None:
    source = FakeYahoo()
    session, journal = live_session(tmp_path, source)
    down_at, up_at = OPEN + timedelta(hours=2), OPEN + timedelta(hours=5)
    now = OPEN
    while now < OPEN + timedelta(days=1, hours=1):
        source.down = set(SYMBOLS) if down_at <= now < up_at else set()
        if now < OPEN + timedelta(hours=6.5) or now >= OPEN + timedelta(days=1):
            session.run_once(now + timedelta(seconds=20))
        now += timedelta(minutes=5)
    notes = [(n.at, n.message) for n in journal.notes if n.message.startswith("datos: ")]
    assert [text.partition(" (")[0].partition(",")[0] for _, text in notes] == [
        "datos: no se pudo bajar ninguna vela nueva de 5 de 5 activos con la bolsa abierta",
        "datos: se acabó el fallo de las velas",
    ]
    assert down_at + PATIENCE < notes[0][0] < down_at + timedelta(minutes=75)
    assert up_at < notes[1][0] < up_at + timedelta(minutes=10)
    # Los dos llegan al móvil: sin velas el bot está parado aunque el programa siga en marcha.
    entries = [{"tipo": "note", "at": at.isoformat(), "mensaje": text} for at, text in notes]
    assert [m.title for m in messages_from_entries(entries)] == ["Aviso del motor"] * 2


def test_un_dia_normal_no_avisa(tmp_path: Path) -> None:
    session, journal = live_session(tmp_path, FakeYahoo())
    for k in range(78):
        session.run_once(OPEN + timedelta(minutes=5 * k, seconds=20))
    assert [n.message for n in journal.notes if n.message.startswith("datos")] == []


def test_vela_diaria_que_no_llega_se_avisa_en_la_sesion_siguiente(tmp_path: Path) -> None:
    source = FakeYahoo(daily=True)
    session, journal = live_session(tmp_path, source, "yahoo:1d")
    session.run_once(OPEN)
    source.down = set(SYMBOLS)  # tras el cierre del lunes, Yahoo no da la vela
    closed, tuesday = OPEN + timedelta(hours=6.5), OPEN + timedelta(days=1)
    for now in (*(closed + timedelta(minutes=m) for m in (60, 65, 70)), *(tuesday + QUARTER * k for k in range(8))):
        session.run_once(now + timedelta(seconds=20))
    source.down = set()
    session.run_once(tuesday + 2 * HOUR)
    notes = [(n.at, n.message) for n in journal.notes if n.message.startswith("datos")]
    assert ["de 5 de 5 activos" in notes[0][1], "vuelven a llegar" in notes[-1][1], len(notes)] == [True, True, 2]
    assert tuesday + PATIENCE <= notes[0][0] < tuesday + PATIENCE + QUARTER, "antes, a los 4 días y sin llegar al móvil"


def test_tras_un_puente_la_vela_diaria_no_es_vieja(tmp_path: Path) -> None:
    source = FakeYahoo(daily=True)
    session, journal = live_session(tmp_path, source, "yahoo:1d")
    monday = datetime(2027, 1, 4, 21, 30, tzinfo=UTC)  # la última es del jueves 31: el viernes fue festivo
    session.run_once(monday)
    assert [n.message for n in journal.notes if "datos" in n.message] == [], "más de 96 h, pero es la que toca"
    source.down = set(SYMBOLS)
    session.run_once(monday + timedelta(hours=1))
    assert [n.message for n in journal.notes if n.message.startswith("datos viejos")], "la del lunes ya debería estar"
