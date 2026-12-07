"""Tests del ajuste de riesgo por eventos (bloque S11, reglas R1–R6 de I5)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from core.contracts import AssetClass, Direction, Instrument, LookAheadError, MarketEvent
from portfolio.director import VotingDirector
from portfolio.event_overlay import EventOverlay, OverlayRule, load_event_overlay
from tests.helpers_portfolio import NOW, FakeCosts, params, position, sig, state
from tests.helpers_strategies import FakeReader, geometric, make_bars, stock

AAA = stock("AAA")
BBB = stock("BBB")
SPY = Instrument("SPY", AssetClass.ETF)
BTC = Instrument("BTC/USD", AssetClass.CRYPTO)
OVERLAY = load_event_overlay()


def ev(
    event_id: str, category: str, impact: float = 0.5, instruments: tuple[Instrument, ...] = (), age_days: float = 0
) -> MarketEvent:
    return MarketEvent(
        event_id, NOW - timedelta(days=age_days), category, instruments, impact, Direction.FLAT, 0.5, 0.5, "test"
    )


VIX = ev("miedo:^VIX:2026-01-01", "miedo", impact=1.0)


def mult(events: list[MarketEvent], instrument: Instrument) -> float:
    return OVERLAY.evaluate(events, instrument, NOW).multiplier


def test_example_config_has_r1_to_r6() -> None:
    assert [r.name.split()[0] for r in OVERLAY.rules] == ["R1", "R2", "R3", "R4", "R5", "R6"]


def test_no_events_is_one() -> None:
    assert mult([], AAA) == 1.0


def test_r1_vix_scales_with_impact_and_skips_crypto() -> None:
    assert mult([VIX], AAA) == pytest.approx(0.5)
    assert mult([replace(VIX, impact=0.0)], SPY) == pytest.approx(1.0)
    assert mult([replace(VIX, impact=0.4)], SPY) == pytest.approx(0.8)
    assert mult([VIX], BTC) == 1.0  # el VIX no frena cripto


def test_r2_put_call() -> None:
    assert mult([ev("put_call:2026-01-01", "miedo")], AAA) == pytest.approx(0.75)


def test_r3_earnings_only_that_stock() -> None:
    earn = ev("resultados:AAA", "resultados", instruments=(AAA,))
    assert mult([earn], AAA) == 0.0
    assert mult([earn], BBB) == 1.0


def test_r4_severe_news_threshold_and_expiry() -> None:
    assert mult([ev("n1", "noticias", 0.7, (AAA,))], AAA) == 0.0
    assert mult([ev("n1", "noticias", 0.69, (AAA,))], AAA) == 1.0
    assert mult([ev("n1", "noticias", 0.9, (AAA,), age_days=6)], AAA) == 1.0  # ya pasó (5 días)


def test_r5_and_r6_only_crypto() -> None:
    fear = ev("crypto_fear:2026-01-01", "miedo", instruments=(BTC,))
    assert mult([fear], BTC) == pytest.approx(0.5)
    assert mult([fear], AAA) == 1.0
    hack = ev("hack", "noticias_cripto", 0.8)
    assert mult([hack], BTC) == 0.0 and mult([hack], AAA) == 1.0


def test_minimum_not_product_and_never_above_one() -> None:
    both = [VIX, ev("put_call:x", "miedo")]
    assert mult(both, AAA) == pytest.approx(0.5)  # mín(0,5, 0,75), no 0,375
    out = OVERLAY.evaluate(both, AAA, NOW)
    assert len(out.reasons) == 2 and all("×" in r for r in out.reasons)
    for impact in (0.0, 0.3, 1.0):
        assert 0 <= mult([replace(VIX, impact=impact)], AAA) <= 1


def test_future_event_raises_and_disabled_is_one() -> None:
    with pytest.raises(LookAheadError):
        OVERLAY.evaluate([ev("x", "miedo", age_days=-1)], AAA, NOW)
    assert EventOverlay.from_dict(None).evaluate([VIX], AAA, NOW).multiplier == 1.0


def test_bad_rules_fail() -> None:
    with pytest.raises(ValueError):
        OverlayRule("x", "miedo", frozenset({AssetClass.STOCK}), multiplier=1.5)
    with pytest.raises(ValueError):
        OverlayRule("x", "miedo", frozenset({AssetClass.STOCK}), multiplier=0.5, impact_reduction=0.5)
    with pytest.raises(ValueError):
        OverlayRule("x", "miedo", frozenset({AssetClass.STOCK}), scope="todo", multiplier=0.5)


# --- en el director --------------------------------------------------------------------------------------------


def reader() -> FakeReader:
    return FakeReader({AAA: make_bars(AAA, geometric(100.0, 0.01, 300), NOW - timedelta(days=299))})


SIGNALS = [sig("trend_v1", AAA, Direction.LONG), sig("momentum_v1", AAA, Direction.LONG)]


def test_director_scales_entry_and_explains() -> None:
    d = VotingDirector(reader(), FakeCosts(), params())
    base = d.propose(AAA, SIGNALS, [], state(), NOW)
    scaled = VotingDirector(reader(), FakeCosts(), params()).propose(AAA, SIGNALS, [VIX], state(), NOW)
    assert base is not None and scaled is not None
    assert scaled.proposed_fraction == pytest.approx(base.proposed_fraction * 0.5)
    assert "R1 miedo VIX" in scaled.reason


def test_director_blocks_entry_with_zero_but_never_touches_flat() -> None:
    earn = ev("resultados:AAA", "resultados", instruments=(AAA,))
    d = VotingDirector(reader(), FakeCosts(), params())
    assert d.propose(AAA, SIGNALS, [earn], state(), NOW) is None
    assert d.last_overlay.multiplier == 0.0 and "R3" in d.last_overlay.reasons[0]
    against = [sig("trend_v1", AAA, Direction.SHORT), sig("momentum_v1", AAA, Direction.SHORT)]
    out = d.propose(AAA, against, [earn], state(position(AAA, 10)), NOW)
    assert out is not None and out.direction is Direction.FLAT
