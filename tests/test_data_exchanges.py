"""Tests de las sesiones de bolsas europeas y de los alias de códigos de IBKR (bloque C19)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from core.contracts import AssetClass, Instrument
from data.config import EXAMPLE_CONFIG, load_data_config
from data.exchanges import IBKR_EXCHANGE_ALIASES, canonical_exchange


def inst(exchange: str | None) -> Instrument:
    return Instrument("X", AssetClass.STOCK, "EUR", exchange)


@pytest.mark.parametrize(
    ("exchange", "zone", "winter_utc", "summer_utc"),
    [
        ("SBF", "Europe/Paris", 16, 15),
        ("BVME", "Europe/Rome", 16, 15),
        ("BME", "Europe/Madrid", 16, 15),
        ("XETRA", "Europe/Berlin", 16, 15),
        ("LSE", "Europe/London", 16, 15),  # 16:30 local: 16:30 UTC en invierno y 15:30 en verano
    ],
)
def test_european_sessions_close_at_local_time(exchange: str, zone: str, winter_utc: int, summer_utc: int) -> None:
    session = load_data_config(EXAMPLE_CONFIG).sessions.close_for(inst(exchange))
    assert session.timezone == zone
    winter = session.close_utc(date(2025, 1, 15))
    summer = session.close_utc(date(2025, 7, 15))
    minute = 30  # todas cierran a y media
    assert winter == datetime(2025, 1, 15, winter_utc, minute, tzinfo=UTC)
    assert summer == datetime(2025, 7, 15, summer_utc, minute, tzinfo=UTC)


def test_sbf_and_bvme_are_not_the_default_session() -> None:
    sessions = load_data_config(EXAMPLE_CONFIG).sessions
    for exchange in ("SBF", "BVME"):
        assert sessions.close_for(inst(exchange)) is not sessions.default


def test_ibkr_aliases_translate_to_our_codes() -> None:
    assert canonical_exchange("IBIS") == "XETRA"
    assert canonical_exchange("ibis2") == "XETRA"
    assert canonical_exchange("BM") == "BME"
    assert canonical_exchange("BVME.ETF") == "BVME"
    assert canonical_exchange("LSEETF") == "LSE"
    assert canonical_exchange(" SBF ") == "SBF"  # ya es nuestro código: se deja
    assert canonical_exchange("NYSE") == "NYSE"
    assert canonical_exchange(None) is None and canonical_exchange("  ") is None


def test_aliases_point_to_codes_that_have_a_session() -> None:
    sessions = load_data_config(EXAMPLE_CONFIG).sessions
    for ours in set(IBKR_EXCHANGE_ALIASES.values()):
        assert ours in sessions.by_exchange


def test_calendar_accepts_ibkr_codes() -> None:
    sessions = load_data_config(EXAMPLE_CONFIG).sessions
    assert sessions.close_for(inst("IBIS")) is sessions.by_exchange["XETRA"]
    assert sessions.close_for(inst("BM")) is sessions.by_exchange["BME"]
    assert sessions.close_for(inst("LSEETF")) is sessions.by_exchange["LSE"]
    assert sessions.close_for(inst("UNKNOWN")) is sessions.default
    assert sessions.close_for(inst(None)) is sessions.default
