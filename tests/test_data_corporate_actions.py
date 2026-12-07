"""Tests de C3: acciones corporativas (splits, contra-splits, dividendos) aplicadas point-in-time al leer."""

from __future__ import annotations

import math
import random
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core.contracts import AssetClass, Bar, Instrument, LookAheadError
from data.config import load_data_config
from data.corporate_actions import (
    ActionKind,
    AdjustedReader,
    CorporateAction,
    CorporateActionError,
    MemoryCorporateActions,
    adjust_bars,
    adjustment_factors,
    applicable_actions,
    load_actions_csv,
    newly_applicable,
)
from data.sessions import SessionCalendar, SessionClose
from data.store import BarStore, MemoryBackend, PointInTimeReader

AAPL = Instrument("AAPL", AssetClass.STOCK, exchange="NASDAQ")
SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
BTC = Instrument("BTC/USDT", AssetClass.CRYPTO, "USDT", "kraken")
NY = ZoneInfo("America/New_York")
CAL = SessionCalendar(default=SessionClose("America/New_York", time(16, 0)))
DELAY = timedelta(hours=1)
T0 = datetime(2024, 1, 2, 21, 0, tzinfo=UTC)  # cierre de NY en invierno


def day(i: int) -> datetime:
    """Cierre de la vela ``i`` (una por día natural, para simplificar)."""
    return T0 + timedelta(days=i)


def ex(i: int) -> datetime:
    """Instante "ex" entre la vela ``i - 1`` y la vela ``i`` (antes de que abra el día de la vela ``i``)."""
    return day(i) - timedelta(hours=12)


def mkbar(i: int, close: float, instrument: Instrument = AAPL, volume: float = 1_000.0) -> Bar:
    ts = day(i)
    return Bar(instrument, ts, ts + DELAY, close, close * 1.01, close * 0.99, close, volume)


def known(i: int) -> datetime:
    """Instante en que ya se conoce la vela ``i``."""
    return day(i) + DELAY


def split(i: int, ratio: float, *, available: datetime | None = None, instrument: Instrument = AAPL) -> CorporateAction:
    return CorporateAction(instrument, ActionKind.SPLIT, ex(i), available or ex(i), ratio)


def dividend(i: int, amount: float, *, available: datetime | None = None) -> CorporateAction:
    return CorporateAction(AAPL, ActionKind.DIVIDEND, ex(i), available or ex(i), amount)


def readers(
    closes: list[float], actions: list[CorporateAction], instrument: Instrument = AAPL
) -> tuple[PointInTimeReader, PointInTimeReader]:
    store = BarStore(MemoryBackend())
    store.write([mkbar(i, c, instrument) for i, c in enumerate(closes)])
    source = MemoryCorporateActions(actions)
    return PointInTimeReader(store), PointInTimeReader(store, adjusted=True, actions=source)


def closes_of(bars: list[Bar]) -> list[float]:
    return [b.close for b in bars]


# --- el ejemplo de TAREAS: un split 4×1 ---------------------------------------------------------------------------


def test_split_4_for_1_removes_the_fake_crash() -> None:
    closes = [400.0, 404.0, 408.0, 103.0, 104.0]  # split 4×1 con efecto antes de la vela 3
    raw, adj = readers(closes, [split(3, 4.0)])
    got = closes_of(adj.latest(AAPL, as_of=known(4), count=10))
    assert got == pytest.approx([100.0, 101.0, 102.0, 103.0, 104.0])
    returns = [b / a - 1 for a, b in zip(got, got[1:], strict=False)]
    assert min(returns) > -0.05  # ya no hay "desplome" del 75 %
    # el lector sin ajustar (el del broker) sigue dando los precios reales
    assert closes_of(raw.latest(AAPL, as_of=known(4), count=10)) == closes


def test_last_bar_is_always_the_real_price() -> None:
    closes = [400.0, 404.0, 408.0, 103.0, 104.0]
    _, adj = readers(closes, [split(3, 4.0), dividend(4, 1.0)])
    for i in range(len(closes)):
        assert adj.latest(AAPL, as_of=known(i), count=10)[-1].close == closes[i]


def test_ohlc_and_volume_are_scaled_and_times_untouched() -> None:
    raw, adj = readers([400.0, 100.0], [split(1, 4.0)])
    before = raw.latest(AAPL, as_of=known(1), count=2)[0]
    after = adj.latest(AAPL, as_of=known(1), count=2)[0]
    assert (after.open, after.high, after.low, after.close) == pytest.approx(
        (before.open / 4, before.high / 4, before.low / 4, before.close / 4)
    )
    assert after.volume == pytest.approx(before.volume * 4)
    assert (after.timestamp, after.available_at, after.instrument) == (
        before.timestamp,
        before.available_at,
        before.instrument,
    )


# --- point-in-time: nada del futuro ---------------------------------------------------------------------------------


def test_split_not_applied_before_it_happens_even_if_announced() -> None:
    announced = known(0)  # anunciado con mucha antelación
    closes = [400.0, 404.0, 408.0, 103.0]
    _, adj = readers(closes, [split(3, 4.0, available=announced)])
    # antes del ex-date: precios reales aunque ya se sepa que habrá split
    assert closes_of(adj.latest(AAPL, as_of=known(2), count=10)) == closes[:3]
    assert closes_of(adj.latest(AAPL, as_of=ex(3) - timedelta(microseconds=1), count=10)) == closes[:3]
    # justo en el instante ex (antes de conocer la vela 3): ya se aplica, la serie va en unidades nuevas
    assert closes_of(adj.latest(AAPL, as_of=ex(3), count=10)) == pytest.approx([100.0, 101.0, 102.0])


def test_split_published_late_is_not_applied_until_known() -> None:
    late = known(4) + timedelta(hours=5)  # el proveedor avisa un día después del ex-date
    closes = [400.0, 404.0, 408.0, 103.0, 104.0, 105.0]
    _, adj = readers(closes, [split(3, 4.0, available=late)])
    # antes de saberlo vemos lo mismo que vio la realidad: el salto sin explicar
    assert closes_of(adj.latest(AAPL, as_of=known(4), count=10)) == closes[:5]
    assert closes_of(adj.latest(AAPL, as_of=late - timedelta(microseconds=1), count=10)) == closes[:5]
    assert closes_of(adj.latest(AAPL, as_of=late, count=10)) == pytest.approx([100.0, 101.0, 102.0, 103.0, 104.0])


def test_past_bars_are_adjusted_only_with_what_was_known_then() -> None:
    """La misma vela antigua vale distinto según desde cuándo se mire: cada día ve solo su pasado."""
    closes = [100.0, 101.0, 51.0, 52.0, 26.5, 27.0]  # 2×1 antes de la vela 2 y otro 2×1 antes de la 4
    _, adj = readers(closes, [split(2, 2.0), split(4, 2.0)])
    first_close = [adj.latest(AAPL, as_of=known(i), count=10)[0].close for i in range(6)]
    assert first_close == pytest.approx([100.0, 100.0, 50.0, 50.0, 25.0, 25.0])


def test_bars_range_adjusts_with_as_of_not_with_end() -> None:
    closes = [400.0, 404.0, 408.0, 103.0, 104.0]
    _, adj = readers(closes, [split(3, 4.0)])
    early = adj.bars(AAPL, day(0), day(1), as_of=known(1))
    late = adj.bars(AAPL, day(0), day(1), as_of=known(4))
    assert closes_of(early) == [400.0, 404.0]
    assert closes_of(late) == pytest.approx([100.0, 101.0])
    with pytest.raises(LookAheadError):
        adj.bars(AAPL, day(0), day(4), as_of=known(3))


def test_source_that_leaks_the_future_raises() -> None:
    class LeakySource:
        def actions(self, instrument: Instrument, *, as_of: datetime) -> list[CorporateAction]:
            return [split(3, 4.0, available=as_of + timedelta(seconds=1))]

    store = BarStore(MemoryBackend())
    store.write([mkbar(i, 100.0) for i in range(5)])
    reader = PointInTimeReader(store, adjusted=True, actions=LeakySource())
    with pytest.raises(LookAheadError):
        reader.latest(AAPL, as_of=known(4), count=5)


def test_source_returning_other_instrument_raises() -> None:
    class WrongSource:
        def actions(self, instrument: Instrument, *, as_of: datetime) -> list[CorporateAction]:
            return [split(1, 2.0, instrument=SPY)]

    with pytest.raises(ValueError, match="SPY"):
        applicable_actions(WrongSource(), AAPL, as_of=known(4))


def test_memory_source_hides_unknown_actions_but_shows_announced_ones() -> None:
    announced = split(5, 2.0, available=known(1))
    source = MemoryCorporateActions([announced, split(2, 3.0)])
    assert source.actions(AAPL, as_of=known(0)) == []
    assert source.actions(AAPL, as_of=known(1)) == [announced]  # conocido aunque aún no haya ocurrido
    assert applicable_actions(source, AAPL, as_of=known(1)) == []
    assert [a.value for a in applicable_actions(source, AAPL, as_of=known(5))] == [3.0, 2.0]


# --- contra-splits, varios splits y dividendos --------------------------------------------------------------------


def test_reverse_split_1_for_10() -> None:
    closes = [1.0, 1.1, 0.9, 9.5, 9.8]  # contra-split 1×10 (ratio 0,1) antes de la vela 3
    raw, adj = readers(closes, [split(3, 0.1)])
    got = adj.latest(AAPL, as_of=known(4), count=10)
    assert closes_of(got) == pytest.approx([10.0, 11.0, 9.0, 9.5, 9.8])
    assert got[0].volume == pytest.approx(100.0)  # 1000 acciones antiguas = 100 nuevas
    assert closes_of(raw.latest(AAPL, as_of=known(4), count=10)) == closes


def test_multiple_splits_compound() -> None:
    closes = [600.0, 610.0, 305.0, 310.0, 103.0, 104.0, 1040.0]  # 2×1, 3×1 y contra-split 1×10
    actions = [split(2, 2.0), split(4, 3.0), split(6, 0.1)]
    raw, adj = readers(closes, actions)
    got = closes_of(adj.latest(AAPL, as_of=known(6), count=10))
    assert got == pytest.approx([1000.0, 3050 / 3, 3050 / 3, 3100 / 3, 1030.0, 1040.0, 1040.0])
    factors = adjustment_factors(
        raw.latest(AAPL, as_of=known(6), count=10),
        applicable_actions(MemoryCorporateActions(actions), AAPL, as_of=known(6)),
    )
    assert [f.price for f in factors] == pytest.approx([10 / 6, 10 / 6, 10 / 3, 10 / 3, 10.0, 10.0, 1.0])
    assert [f.volume for f in factors] == pytest.approx([0.6, 0.6, 0.3, 0.3, 0.1, 0.1, 1.0])


def test_dividend_on_ex_date_makes_total_returns() -> None:
    closes = [100.0, 102.0, 99.0, 100.0]  # dividendo de 2 con ex-date la vela 2
    _, adj = readers(closes, [dividend(2, 2.0)])
    got = adj.latest(AAPL, as_of=known(3), count=10)
    factor = 1 - 2.0 / 102.0
    assert closes_of(got) == pytest.approx([100.0 * factor, 102.0 * factor, 99.0, 100.0])
    # convención estándar (CRSP/Yahoo): retorno ajustado = P_ex / (P_prev - D) - 1, que se puede calcular ya en el
    # ex-date por la mañana (no necesita el cierre del ex-date) y es casi el retorno total (P_ex + D) / P_prev - 1
    assert got[2].close / got[1].close - 1 == pytest.approx(99.0 / (102.0 - 2.0) - 1)
    assert got[2].close / got[1].close - 1 == pytest.approx((99.0 + 2.0) / 102.0 - 1, abs=3e-4)
    assert [b.volume for b in got] == [1_000.0] * 4  # el dividendo no toca el volumen


def test_dividend_not_applied_before_ex_date() -> None:
    _, adj = readers([100.0, 102.0, 99.0], [dividend(2, 2.0, available=known(0))])
    assert closes_of(adj.latest(AAPL, as_of=known(1), count=10)) == [100.0, 102.0]


def test_dividend_uses_raw_previous_close_even_after_later_split() -> None:
    closes = [100.0, 102.0, 99.0, 50.0, 51.0]  # dividendo 2 (vela 2), luego split 2×1 (vela 3)
    _, adj = readers(closes, [dividend(2, 2.0), split(3, 2.0)])
    got = closes_of(adj.latest(AAPL, as_of=known(4), count=10))
    f_div = 1 - 2.0 / 102.0  # con el cierre SIN ajustar previo al ex-date
    assert got == pytest.approx([100 * f_div / 2, 102 * f_div / 2, 99 / 2, 50.0, 51.0])


def test_split_and_dividend_same_day() -> None:
    closes = [200.0, 204.0, 101.0]  # el mismo día: split 2×1 y dividendo de 4 (en acciones antiguas)
    _, adj = readers(closes, [split(2, 2.0), dividend(2, 4.0)])
    got = closes_of(adj.latest(AAPL, as_of=known(2), count=10))
    f = (1 - 4.0 / 204.0) / 2
    assert got == pytest.approx([200 * f, 204 * f, 101.0])


def test_impossible_dividend_raises() -> None:
    _, adj = readers([100.0, 2.0], [dividend(1, 100.0)])
    with pytest.raises(CorporateActionError):
        adj.latest(AAPL, as_of=known(1), count=10)


def test_action_before_history_or_after_last_bar() -> None:
    closes = [100.0, 101.0]
    _, adj = readers(closes, [split(-5, 2.0), split(2, 2.0)])
    # split anterior a toda la historia: no afecta; split ya ocurrido sin vela nueva: todo en unidades nuevas
    assert closes_of(adj.latest(AAPL, as_of=known(1), count=10)) == closes
    assert closes_of(adj.latest(AAPL, as_of=ex(2), count=10)) == pytest.approx([50.0, 50.5])


# --- cripto y otros activos sin acciones ---------------------------------------------------------------------------


def test_crypto_has_no_corporate_actions() -> None:
    raw, adj = readers([30_000.0, 15_000.0, 15_100.0], [], instrument=BTC)
    assert adj.latest(BTC, as_of=known(2), count=10) == raw.latest(BTC, as_of=known(2), count=10)
    assert AdjustedReader(raw, MemoryCorporateActions()).latest(BTC, as_of=known(2), count=10) == raw.latest(
        BTC, as_of=known(2), count=10
    )
    for asset_class in (AssetClass.CRYPTO, AssetClass.FOREX, AssetClass.FUTURE, AssetClass.INDEX):
        with pytest.raises(ValueError, match="no tiene acciones corporativas"):
            split(1, 2.0, instrument=Instrument("X", asset_class))


def test_crypto_never_queries_the_source() -> None:
    class ExplodingSource:
        def actions(self, instrument: Instrument, *, as_of: datetime) -> list[CorporateAction]:
            raise AssertionError("no debería consultarse para cripto")

    store = BarStore(MemoryBackend())
    store.write([mkbar(i, 100.0, BTC) for i in range(3)])
    reader = PointInTimeReader(store, adjusted=True, actions=ExplodingSource())
    assert len(reader.latest(BTC, as_of=known(2), count=10)) == 3
    assert len(reader.bars(BTC, day(0), day(2), as_of=known(2))) == 3


def test_unaffected_bars_are_returned_as_is() -> None:
    raw, adj = readers([100.0, 101.0, 102.0], [split(1, 2.0)])
    r = raw.latest(AAPL, as_of=known(2), count=10)
    a = adj.latest(AAPL, as_of=known(2), count=10)
    assert a[1:] == r[1:]
    assert a[0] != r[0]


# --- validación de datos ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [0.0, -2.0, math.nan, math.inf])
def test_invalid_values_rejected(value: float) -> None:
    with pytest.raises(ValueError):
        split(1, value)
    with pytest.raises(ValueError):
        dividend(1, value)


def test_split_ratio_one_and_bool_rejected() -> None:
    with pytest.raises(ValueError, match="ratio 1"):
        split(1, 1.0)
    with pytest.raises(TypeError):
        CorporateAction(AAPL, ActionKind.SPLIT, ex(1), ex(1), True)


def test_naive_dates_rejected() -> None:
    naive = datetime(2024, 1, 5)
    with pytest.raises(ValueError):
        CorporateAction(AAPL, ActionKind.SPLIT, naive, ex(1), 2.0)
    with pytest.raises(ValueError):
        CorporateAction(AAPL, ActionKind.SPLIT, ex(1), naive, 2.0)
    with pytest.raises(ValueError):
        MemoryCorporateActions().actions(AAPL, as_of=naive)


def test_duplicates_identical_ok_conflicting_rejected_atomically() -> None:
    source = MemoryCorporateActions([split(2, 2.0)])
    source.add([split(2, 2.0)])  # idéntica: no hace nada
    assert len(source.actions(AAPL, as_of=known(5))) == 1
    with pytest.raises(ValueError, match="distinto"):
        source.add([split(4, 3.0), split(2, 4.0)])
    # nada del lote fallido se guardó
    assert [a.value for a in source.actions(AAPL, as_of=known(5))] == [2.0]
    with pytest.raises(TypeError):
        source.add(["no es una acción"])  # type: ignore[list-item]


def test_reader_constructor_guards() -> None:
    store = BarStore(MemoryBackend())
    with pytest.raises(ValueError, match="necesita"):
        PointInTimeReader(store, adjusted=True)
    with pytest.raises(ValueError, match="no se aplicarían"):
        PointInTimeReader(store, actions=MemoryCorporateActions())
    adjusted = PointInTimeReader(store, adjusted=True, actions=MemoryCorporateActions())
    assert adjusted.adjusted and not PointInTimeReader(store).adjusted
    with pytest.raises(ValueError, match="dos veces"):
        AdjustedReader(adjusted, MemoryCorporateActions())
    with pytest.raises(ValueError, match="dos veces"):
        AdjustedReader(AdjustedReader(PointInTimeReader(store), MemoryCorporateActions()), MemoryCorporateActions())


def test_unsorted_bars_rejected() -> None:
    bars = [mkbar(1, 100.0), mkbar(0, 100.0)]
    with pytest.raises(ValueError, match="ordenadas"):
        adjust_bars(bars, [])


# --- ex-date del proveedor → instante UTC ---------------------------------------------------------------------------


@pytest.mark.parametrize("ex_day", [date(2024, 1, 10), date(2024, 7, 10), date(2024, 3, 11), date(2024, 11, 4)])
def test_from_ex_date_sits_between_previous_close_and_ex_date_close(ex_day: date) -> None:
    action = CorporateAction.from_ex_date(AAPL, ActionKind.SPLIT, ex_day, 4.0, sessions=CAL)
    assert action.effective_at == datetime.combine(ex_day, time(0), tzinfo=NY).astimezone(UTC)
    assert action.effective_at.tzinfo is UTC
    assert action.available_at == action.effective_at
    previous_close = CAL.default.close_utc(ex_day - timedelta(days=1))
    ex_close = CAL.default.close_utc(ex_day)
    assert previous_close < action.effective_at < ex_close
    # la primera vela horaria del ex-date (cierra a las 10:30 NY) ya no se ajusta
    assert action.effective_at < datetime.combine(ex_day, time(10, 30), tzinfo=NY)


def test_from_ex_date_uses_market_timezone_and_explicit_availability() -> None:
    cal = SessionCalendar(
        default=SessionClose("America/New_York", time(16, 0)),
        by_exchange={"BME": SessionClose("Europe/Madrid", time(17, 30))},
    )
    san = Instrument("SAN", AssetClass.STOCK, "EUR", "BME")
    told = datetime(2024, 5, 1, tzinfo=UTC)
    action = CorporateAction.from_ex_date(
        san, ActionKind.DIVIDEND, date(2024, 5, 2), 0.1, sessions=cal, available_at=told
    )
    assert action.effective_at == datetime(2024, 5, 1, 22, 0, tzinfo=UTC)  # medianoche de Madrid en verano
    assert action.available_at == told
    with pytest.raises(TypeError):
        CorporateAction.from_ex_date(san, ActionKind.SPLIT, datetime(2024, 5, 2, tzinfo=UTC), 2.0, sessions=cal)


def test_from_ex_date_with_real_daily_bars() -> None:
    """Velas fechadas como las fecha C1 (cierre de NY en UTC): el split del ex-date ajusta solo las anteriores."""
    days = [date(2024, 6, 6), date(2024, 6, 7), date(2024, 6, 10), date(2024, 6, 11)]  # ex-date = lunes 10
    closes = [1200.0, 1208.0, 121.8, 120.9]  # split 10×1
    store = BarStore(MemoryBackend())
    store.write(
        [
            Bar(AAPL, CAL.default.close_utc(d), CAL.default.close_utc(d) + DELAY, c, c, c, c, 10.0)
            for d, c in zip(days, closes, strict=True)
        ]
    )
    action = CorporateAction.from_ex_date(AAPL, ActionKind.SPLIT, date(2024, 6, 10), 10.0, sessions=CAL)
    reader = PointInTimeReader(store, adjusted=True, actions=MemoryCorporateActions([action]))
    got = closes_of(reader.latest(AAPL, as_of=datetime(2024, 6, 12, tzinfo=UTC), count=10))
    assert got == pytest.approx([120.0, 120.8, 121.8, 120.9])
    # el viernes por la noche (después del cierre, antes del ex-date) aún no se aplica
    assert closes_of(reader.latest(AAPL, as_of=datetime(2024, 6, 8, tzinfo=UTC), count=10)) == closes[:2]


# --- newly_applicable: cada acción una sola vez (para aplicar splits a posiciones) ---------------------------------


def test_newly_applicable_returns_each_action_exactly_once() -> None:
    late = split(4, 2.0, available=known(6))  # publicada dos días después del ex-date
    actions = [split(2, 3.0, available=known(0)), dividend(3, 1.0), late]
    source = MemoryCorporateActions(actions)
    seen: list[CorporateAction] = []
    previous: datetime | None = None
    for i in range(10):
        now = known(i)
        seen += newly_applicable(source, AAPL, after=previous, as_of=now)
        previous = now
    assert sorted(seen, key=lambda a: a.effective_at) == sorted(actions, key=lambda a: a.effective_at)
    assert len(seen) == len(set(seen)) == 3
    assert newly_applicable(source, AAPL, after=known(5), as_of=known(6)) == [late]
    with pytest.raises(ValueError):
        newly_applicable(source, AAPL, after=known(6), as_of=known(5))


# --- propiedades con datos aleatorios ---------------------------------------------------------------------------


def _reference_closes(raw: list[Bar], actions: list[CorporateAction], as_of: datetime) -> list[float]:
    """Implementación de referencia, a lo bruto e independiente del módulo."""
    visible = [b for b in raw if b.available_at <= as_of]
    out = []
    for bar in visible:
        factor = 1.0
        for a in actions:
            if not (a.available_at <= as_of and a.effective_at <= as_of and bar.timestamp < a.effective_at):
                continue
            if a.kind is ActionKind.SPLIT:
                factor /= a.value
            else:
                ref = [b for b in visible if b.timestamp < a.effective_at][-1]
                ref_close = ref.close
                for other in actions:  # splits ya aplicables entre la vela de referencia y el dividendo
                    if (
                        other.kind is ActionKind.SPLIT
                        and other.available_at <= as_of
                        and ref.timestamp < other.effective_at < a.effective_at
                    ):
                        ref_close /= other.value
                factor *= 1 - a.value / ref_close
        out.append(bar.close * factor)
    return out


@pytest.mark.parametrize("seed", range(25))
def test_random_histories_match_reference_and_windows(seed: int) -> None:
    rng = random.Random(seed)
    n = 40
    price = 100.0
    raw: list[Bar] = []
    actions: list[CorporateAction] = []
    used: set[tuple[ActionKind, int]] = set()
    for i in range(n):
        if i > 0 and rng.random() < 0.15 and (ActionKind.SPLIT, i) not in used:
            ratio = rng.choice([2.0, 3.0, 4.0, 1.5, 0.5, 0.1, 0.2])
            available = rng.choice([ex(i), known(max(0, i - 3)), known(min(n - 1, i + 2)) + timedelta(minutes=7)])
            actions.append(split(i, ratio, available=available))
            used.add((ActionKind.SPLIT, i))
            price /= ratio
        if i > 0 and rng.random() < 0.15 and (ActionKind.DIVIDEND, i) not in used:
            amount = round(price * rng.uniform(0.001, 0.05), 4)
            actions.append(dividend(i, amount, available=rng.choice([ex(i), known(max(0, i - 2))])))
            used.add((ActionKind.DIVIDEND, i))
            price -= amount
        price *= math.exp(rng.gauss(0, 0.02))
        delay = timedelta(hours=1, minutes=rng.choice([0, 0, 0, 30, 2000]))  # algunos retrasos desordenados
        lo, hi = price * rng.uniform(0.97, 1.0), price * rng.uniform(1.0, 1.03)
        open_ = rng.uniform(lo, hi)
        raw.append(Bar(AAPL, day(i), day(i) + delay, open_, hi, lo, price, rng.uniform(100, 1000)))

    store = BarStore(MemoryBackend())
    store.write(raw)
    source = MemoryCorporateActions(actions)
    plain = PointInTimeReader(store)
    adjusted = PointInTimeReader(store, adjusted=True, actions=source)
    wrapped = AdjustedReader(plain, source)

    instants = sorted({known(i) for i in range(n)} | {a.available_at for a in actions} | {ex(i) for i in range(n)})
    for as_of in instants:
        full = adjusted.latest(AAPL, as_of=as_of, count=10**6)
        assert closes_of(full) == pytest.approx(_reference_closes(raw, actions, as_of), rel=1e-12)
        applied = applicable_actions(source, AAPL, as_of=as_of)
        if full and all(a.effective_at <= full[-1].timestamp for a in applied):
            assert full[-1] == plain.latest(AAPL, as_of=as_of, count=1)[-1]  # la última: precio real
        for count in (1, 2, 5, 17):
            window = full[-count:]
            assert adjusted.latest(AAPL, as_of=as_of, count=count) == window
            # el envoltorio sobre una ventana da exactamente lo mismo que ajustar toda la historia
            assert wrapped.latest(AAPL, as_of=as_of, count=count) == window
        for b in full:  # Bar ya valida OHLC al construirse; comprobación explícita por si acaso
            assert b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
            assert b.available_at <= as_of


# --- CSV de acciones y configuración ---------------------------------------------------------------------------------


def test_load_actions_csv(tmp_path: Path) -> None:
    path = tmp_path / "acciones.csv"
    path.write_text(
        "symbol,ex_date,kind,value,available_at\n"
        "AAPL,2024-06-10,split,10,\n"
        "AAPL,2024-05-10,DIVIDEND,0.25,2024-05-01T12:00:00+00:00\n"
        "SPY,2024-03-15,dividend,1.6,\n",
        encoding="utf-8",
    )
    source = load_actions_csv(path, [AAPL, SPY, BTC], sessions=CAL)
    got = source.actions(AAPL, as_of=datetime(2030, 1, 1, tzinfo=UTC))
    assert [(a.kind, a.value) for a in got] == [(ActionKind.DIVIDEND, 0.25), (ActionKind.SPLIT, 10.0)]
    assert got[0].available_at == datetime(2024, 5, 1, 12, tzinfo=UTC)
    assert got[1].effective_at == datetime(2024, 6, 10, 4, tzinfo=UTC)  # medianoche de NY en verano
    assert got[1].available_at == got[1].effective_at
    assert len(source.actions(SPY, as_of=datetime(2030, 1, 1, tzinfo=UTC))) == 1


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("symbol,ex_date,kind\nAAPL,2024-01-01,split\n", "faltan columnas"),
        ("symbol,ex_date,kind,value\nMSFT,2024-01-01,split,2\n", "no está en el almacén"),
        ("symbol,ex_date,kind,value\nAAPL,2024-01-01,merger,2\n", ":2:"),
        ("symbol,ex_date,kind,value\nAAPL,01/02/2024,split,2\n", ":2:"),
        ("symbol,ex_date,kind,value\nAAPL,2024-01-01,split,1\n", "ratio 1"),
        ("symbol,ex_date,kind,value\nAAPL,2024-01-01,split,-2\n", "positivo"),
        ("symbol,ex_date,kind,value,available_at\nAAPL,2024-01-01,split,2,2024-01-01T00:00\n", "zona horaria"),
        ("symbol,ex_date,kind,value\nAAPL,2024-01-01,split,2\nAAPL,2024-01-01,split,3\n", "distinto"),
        ("symbol,ex_date,kind,value\nBTC/USDT,2024-01-01,split,2\n", "no tiene acciones corporativas"),
    ],
)
def test_load_actions_csv_rejects_bad_rows(tmp_path: Path, body: str, message: str) -> None:
    path = tmp_path / "acciones.csv"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_actions_csv(path, [AAPL, BTC], sessions=CAL)


def test_load_actions_csv_ambiguous_symbol(tmp_path: Path) -> None:
    path = tmp_path / "acciones.csv"
    path.write_text("symbol,ex_date,kind,value\nAAPL,2024-01-01,split,2\n", encoding="utf-8")
    other = Instrument("AAPL", AssetClass.STOCK, "EUR", "XETRA")
    with pytest.raises(ValueError, match="varios mercados"):
        load_actions_csv(path, [AAPL, other], sessions=CAL)


def test_data_config_corporate_actions_path() -> None:
    config = load_data_config()
    assert config.corporate_actions_path is not None
    assert config.corporate_actions_path.is_absolute()
    assert config.corporate_actions_path.name == "corporate_actions.csv"


def test_load_actions_csv_saved_by_excel_with_bom(tmp_path: Path) -> None:
    path = tmp_path / "acciones.csv"
    path.write_bytes("symbol,ex_date,kind,value\r\nAAPL,2024-06-10,split,10\r\n".encode("utf-8-sig"))
    source = load_actions_csv(path, [AAPL], sessions=CAL)
    assert len(source.actions(AAPL, as_of=datetime(2030, 1, 1, tzinfo=UTC))) == 1


def test_dividendo_tras_un_split_sin_velas_en_medio_usa_el_cierre_en_acciones_nuevas() -> None:
    """Revisión: velas con hueco; el split 2×1 (ex 2) y el dividendo de 1 (ex 3) caen tras la última vela conocida.
    El dividendo va en acciones nuevas: la referencia es 100 / 2 = 50, no 100."""
    bars = [Bar(AAPL, day(i), known(i), 100.0, 100.0, 100.0, 100.0, 1.0) for i in range(2)]
    factors = adjustment_factors(bars, [split(2, 2.0), dividend(3, 1.0)])
    assert factors[-1].price == pytest.approx(0.5 * (1 - 1 / 50))


def test_kind_que_no_es_actionkind_se_rechaza() -> None:
    with pytest.raises(TypeError, match="ActionKind"):
        CorporateAction(AAPL, "split", ex(1), ex(1), 2.0)  # type: ignore[arg-type]
