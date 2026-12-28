"""Splits en vivo: se notan en las velas de Yahoo o en IBKR y todo (velas, posición, stop, diario) queda en la misma."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.contracts import AssetClass, Direction, Fill, Instrument
from data.config import load_data_config
from data.corporate_actions import ActionKind, CorporateAction, MemoryCorporateActions
from data.models import DataSourceUnavailableError, RawBar
from data.sources.yahoo import YahooSource
from data.store import BarStore, MemoryBackend, ParquetBackend
from engine.daily_report import build_report
from engine.journal import JournalReader, JsonlJournal, MemoryJournal, Note, read_journal
from engine.live import LiveAsset, LiveConfig, LiveSession, build_session, refresh_bars
from engine.live_splits import LiveSplits, compare, is_jump
from engine.narrator import read_entries
from engine.runner import EngineConfig
from execution.ibkr_client import OrderStatus
from tests.helpers_execution import AAPL, FakeIbkrClient, make_settings, verdict
from tests.helpers_yahoo import Column

KEY = "STK:AAPL:USD"
FIRST = datetime(2026, 1, 5, 21, tzinfo=UTC)
DAYS = 60
EX = 50  # índice del primer día con el precio nuevo
RATIO = 4.0
CONFIG = load_data_config()


def day(i: int) -> datetime:
    return FIRST + timedelta(days=i)


def after(i: int) -> datetime:
    """Un paso cuando la vela del día ``i`` ya está disponible."""
    return day(i) + timedelta(hours=2)


@dataclass
class Yahoo:
    """400 $ hasta el split y 100 $ después. ``rescaled``: ya ha reescrito el pasado."""

    name: str = "falsa"
    ratio: float = RATIO
    rescaled: bool = False
    listed: bool = True  # el split sale en su lista
    fail: bool = False
    asked: list[Instrument] = field(default_factory=list)

    def price(self, i: int) -> float:
        base = 400.0 + (i % 5)
        return base / self.ratio if i >= EX or self.rescaled else base

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
        if self.fail:
            raise DataSourceUnavailableError("Yahoo caído")
        out = []
        for i in range(DAYS):
            if start <= day(i) <= end:
                p = self.price(i)
                out.append(RawBar(day(i), p, p * 1.01, p * 0.99, p, 1e6))
        return out

    def splits(self, instrument: Instrument, since: datetime) -> list[tuple[date, float]]:
        self.asked.append(instrument)
        return [(day(EX).date(), self.ratio)] if self.listed and day(EX) >= since else []


def refresh(store: BarStore, source: Yahoo, i: int, splits: LiveSplits) -> list[str]:
    return refresh_bars(
        [LiveAsset(AAPL, "falsa")],
        store,
        CONFIG,
        after(i),
        refresh_days=10,
        history_start=day(0) - timedelta(days=1),
        source_factory=lambda spec, cfg: source,
        splits=splits,
    )


def closes(store: BarStore) -> list[float]:
    return [b.close for b in store._all_bars(AAPL)]


def smooth(store: BarStore) -> bool:
    values = closes(store)
    return all(not is_jump(b, a) for a, b in zip(values, values[1:], strict=False))


def ready(source: Yahoo | None = None, *, upto: int = EX - 1, tmp: Path | None = None) -> tuple[BarStore, Yahoo]:
    store, source = BarStore(MemoryBackend() if tmp is None else ParquetBackend(tmp)), source or Yahoo()
    assert refresh(store, source, upto, LiveSplits(MemoryCorporateActions())) == []
    return store, source


# --- velas guardadas


def test_las_velas_guardadas_pasan_a_los_precios_nuevos_y_el_motor_se_entera(tmp_path: Path) -> None:
    store, source = ready(tmp=tmp_path / "velas")
    source.rescaled = True
    splits = LiveSplits(MemoryCorporateActions(), tmp_path / "splits.json")
    notes = refresh(store, source, EX, splits)
    assert not any("no se pudo" in n for n in notes)
    assert len(closes(store)) == EX + 1 and smooth(store) and closes(store)[0] == pytest.approx(100.0)
    assert store._all_bars(AAPL)[0].volume == 4e6
    again = LiveSplits(MemoryCorporateActions(), tmp_path / "splits.json")  # tras un reinicio
    (action,) = again.actions(AAPL, as_of=after(EX))
    assert (action.kind, action.value, action.available_at) == (ActionKind.SPLIT, 4.0, after(EX))
    assert again.actions(AAPL, as_of=after(EX - 1)) == []
    assert again.for_reader().actions(AAPL, as_of=after(EX)) == [], "el almacén ya está bien: no se ajusta dos veces"
    refresh(store, source, EX + 1, again)
    assert smooth(store) and len(again.actions(AAPL, as_of=after(EX + 1))) == 1


def test_mientras_yahoo_no_reescala_el_pasado_no_entra_la_vela_del_split() -> None:
    store, source = ready()
    splits = LiveSplits(MemoryCorporateActions())
    (note,) = refresh(store, source, EX, splits)
    assert "aún no ha reescalado" in note and len(closes(store)) == EX
    source.rescaled = True
    refresh(store, source, EX, splits)
    assert len(closes(store)) == EX + 1 and smooth(store)
    source.rescaled = False  # a ratos vuelve a dar los de antes
    (note,) = refresh(store, source, EX + 1, splits)
    assert "a ratos" in note and smooth(store)


def test_un_desplome_de_verdad_no_es_un_split() -> None:
    store, source = ready(Yahoo(listed=False))
    assert refresh(store, source, EX, LiveSplits(MemoryCorporateActions())) == []
    assert closes(store)[-1] == pytest.approx(100.0) and closes(store)[-2] > 400


def test_si_yahoo_cambia_los_precios_sin_decir_que_es_un_split_no_se_toca_nada() -> None:
    store, source = ready(Yahoo(listed=False))
    before = closes(store)
    source.rescaled = True
    (note,) = refresh(store, source, EX, LiveSplits(MemoryCorporateActions()))
    assert "sin decir que sea un split" in note and closes(store) == before


def test_un_valor_que_vuelve_a_la_lista_dias_despues_se_corrige_sin_avisar_al_motor() -> None:
    store, source = ready(upto=EX - 5)
    source.rescaled = True
    splits = LiveSplits(MemoryCorporateActions())
    refresh(store, source, EX + 8, splits)
    assert smooth(store) and len(closes(store)) == EX + 9
    assert splits.actions(AAPL, as_of=after(EX + 8)) == [], "una posición de ahora ya está en acciones nuevas"


def test_el_split_apuntado_a_mano_en_el_csv_se_ajusta_al_leer_y_no_dos_veces(tmp_path: Path) -> None:
    store, source = ready()
    action = CorporateAction(AAPL, ActionKind.SPLIT, day(EX) - timedelta(hours=16), day(0), RATIO)
    base = MemoryCorporateActions([action])
    source.rescaled = True
    splits = LiveSplits(base)
    refresh(store, source, EX, splits)
    assert closes(store)[0] == pytest.approx(400.0) and closes(store)[-1] == pytest.approx(100.0)
    assert splits.for_reader().actions(AAPL, as_of=after(EX)) == [action]
    # Apuntado después de haberlo notado solo: el almacén ya está bien y el lector no debe ajustarlo otra vez.
    LiveSplits(MemoryCorporateActions(), tmp_path / "s.json").corrected(AAPL, RATIO, after(EX))
    late = LiveSplits(base, tmp_path / "s.json")
    assert late.for_reader().actions(AAPL, as_of=after(EX)) == []
    assert late.actions(AAPL, as_of=after(EX)) == [action]


def test_cada_carpeta_de_velas_se_corrige_por_su_cuenta() -> None:
    """Un valor puede tener velas en la carpeta de 15 min y en la de 1 día."""
    one, source = ready()
    other, _ = ready()
    splits = LiveSplits(MemoryCorporateActions())
    source.rescaled = True
    refresh(one, source, EX, splits)
    refresh(other, source, EX, splits)
    assert smooth(one) and smooth(other) and len(splits.actions(AAPL, as_of=after(EX))) == 1


def test_una_fuente_que_no_da_los_splits_sigue_como_siempre() -> None:
    store, source = ready()
    source.rescaled = True
    plain = SimpleNamespace(name="ibkr", fetch=source.fetch)
    refresh_bars(
        [LiveAsset(AAPL, "falsa")],
        store,
        CONFIG,
        after(EX - 1) + timedelta(days=1),
        refresh_days=10,
        history_start=day(0),
        source_factory=lambda spec, cfg: plain,
        splits=LiveSplits(MemoryCorporateActions()),
    )
    assert closes(store)[0] == 400.0


def test_comparar_velas() -> None:
    store, source = ready()
    stored = store._all_bars(AAPL)
    source.rescaled = True
    fetched = list(source.fetch(AAPL, day(EX - 10), day(EX)))
    found = compare(stored, fetched)
    assert found is not None and found.ratio == pytest.approx(4.0) and found.first_new is None
    assert compare(stored, fetched[-3:]) is None  # solo dos velas en común: no basta
    noisy = [replace(b, close=b.close * (1 + k / 20)) for k, b in enumerate(fetched)]
    assert compare(stored, noisy) is None


def test_archivo_de_splits_danado_no_para_el_motor(tmp_path: Path) -> None:
    path = tmp_path / "splits.json"
    path.write_text('[{"ratio": ')
    assert LiveSplits(MemoryCorporateActions(), path).actions(AAPL, as_of=after(0)) == []


def test_splits_de_yahoo(monkeypatch: pytest.MonkeyPatch) -> None:
    class Frame:
        columns = ("Close", "Stock Splits")

        def __getitem__(self, name: str) -> object:
            column = Column([day(0), day(1), day(2)], [0.0, 4.0, 0.0])
            return SimpleNamespace(items=lambda: zip(column.index, column.iloc, strict=True))

    ticker = SimpleNamespace(history=lambda **options: Frame() if options["actions"] else None)
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(Ticker=lambda symbol: ticker))
    assert YahooSource(CONFIG.sessions).splits(AAPL, day(0)) == [(day(1).date(), 4.0)]
    ticker.history = lambda **options: SimpleNamespace(columns=())
    assert YahooSource(CONFIG.sessions).splits(AAPL, day(0)) == []


# --- el motor entero, con IBKR y Yahoo falsos


def live(tmp: Path, source: Yahoo, client: FakeIbkrClient) -> LiveSession:
    return build_session(
        client=client,
        config=LiveConfig(
            assets=(LiveAsset(AAPL, "falsa"),),
            history_start=day(0) - timedelta(days=1),
            lock_path=tmp / "live.lock",
        ),
        store=BarStore(ParquetBackend(tmp / "velas")),
        data_config=CONFIG,
        journal=JsonlJournal(tmp / "journal.jsonl"),
        settings=make_settings(tmp, protective_stops=True, entry_fill_wait_s=0.0),
        engine_config=EngineConfig(lookback_bars=300, state_path=tmp / "state.json"),
        capital=10_000.0,
        source_factory=lambda spec, cfg: source,
        strategy_ids=frozenset({"trend_v1"}),
    )


def holding(tmp: Path) -> tuple[LiveSession, Yahoo, FakeIbkrClient]:
    """10 acciones a 400 $ con su stop en 380 $, la víspera del split."""
    source, client = Yahoo(), FakeIbkrClient()
    client.prices[KEY] = 404.0
    session = live(tmp, source, client)
    session.run_once(after(EX - 2))
    session.broker.submit(verdict(AAPL, Direction.LONG, 10, at=after(EX - 2)), after(EX - 2))
    client.execute(client.last_ref(), price=400.0, at=after(EX - 2) + timedelta(seconds=1))
    session.run_once(after(EX - 1))
    assert session.broker.protective_orders()[0].quantity == 10
    return session, source, client


def ibkr_split(client: FakeIbkrClient) -> None:
    old = client.broker_positions[KEY]
    client.broker_positions[KEY] = replace(old, quantity=old.quantity * RATIO, avg_cost=old.avg_cost / RATIO)
    client.finish(client.last_ref(), OrderStatus.CANCELLED, "corporate action")


def check_all_adjusted(session: LiveSession, client: FakeIbkrClient, tmp: Path, now: datetime) -> None:
    state = session.broker.state(now)
    assert [(p.quantity, p.avg_price) for p in state.positions] == [(40.0, 100.0)]
    assert state.equity == pytest.approx(10_000 - 1 + 40, abs=20) and session.broker.halted_reason is None
    stop = client.placed[-1]
    assert (stop.quantity, stop.stop_price) == (40.0, 95.0) and len(session.broker.protective_orders()) == 1
    assert smooth(session.store)
    assert not session.engine._is_blocked_by_actions(AAPL, now)
    journal = read_journal(tmp / "journal.jsonl")
    assert sum(n.split is not None for n in journal.notes) == 1
    assert [(f.quantity, f.price) for f in journal.fills] == [(40.0, 100.0)]


def test_ibkr_ajusta_primero_y_yahoo_despues(tmp_path: Path) -> None:
    session, source, client = holding(tmp_path)
    ibkr_split(client)
    morning = day(EX) - timedelta(hours=6)
    session.run_once(morning)
    assert session.engine._is_blocked_by_actions(AAPL, morning), "las velas siguen a 400 y la posición a 100"
    assert client.placed[-1].stop_price == 95.0, "protegida desde el primer momento"
    session = live(tmp_path, source, client)  # y sobrevive a un reinicio
    source.rescaled = True
    client.prices[KEY] = 101.0
    session.run_once(morning + timedelta(minutes=5))
    check_all_adjusted(session, client, tmp_path, morning + timedelta(minutes=6))
    session.run_once(after(EX))
    check_all_adjusted(session, client, tmp_path, after(EX))


def test_yahoo_ajusta_primero_e_ibkr_despues(tmp_path: Path) -> None:
    session, source, client = holding(tmp_path)
    source.rescaled = True
    client.finish(client.last_ref(), OrderStatus.CANCELLED, "corporate action")
    client.prices[KEY] = 101.0
    placed = len(client.placed)
    result = session.run_once(after(EX))
    assert result.state is not None and result.state.equity == pytest.approx(10_040, abs=20), "no parece una caída"
    assert len(client.placed) == placed and session.engine._is_blocked_by_actions(AAPL, after(EX))
    ibkr_split(client)
    now = after(EX) + timedelta(minutes=5)
    session.run_once(now)
    check_all_adjusted(session, client, tmp_path, now)


def test_si_ibkr_no_lo_aplica_se_sigue_con_su_posicion(tmp_path: Path) -> None:
    session, source, client = holding(tmp_path)
    source.rescaled = True
    session.run_once(after(EX))
    session.run_once(after(EX + 3))
    assert not session.engine._is_blocked_by_actions(AAPL, after(EX + 3))
    notes = [n.message for n in read_journal(tmp_path / "journal.jsonl").notes]
    assert any("hasta que IBKR lo aplique" in n for n in notes) and any("no ha aplicado el split" in n for n in notes)


def test_vender_despues_del_split_da_el_resultado_de_verdad(tmp_path: Path) -> None:
    session, source, client = holding(tmp_path)
    ibkr_split(client)
    source.rescaled = True
    client.prices[KEY] = 101.0
    session.run_once(after(EX))
    client.execute(client.last_ref(), price=95.0, at=after(EX) + timedelta(minutes=1))
    now = after(EX) + timedelta(minutes=5)
    session.run_once(now)
    (closed,) = session.engine.ledger.closed
    assert closed.net_pnl == pytest.approx(-202.0)  # 40 x -5 $ y dos comisiones
    report = build_report(read_entries(tmp_path / "journal.jsonl")[0], day(EX).date())
    assert [t.net_pnl for t in report.closed] == [pytest.approx(-202.0)] and report.open_positions == {}


def test_un_disparador_por_un_split_no_decide(tmp_path: Path) -> None:
    session, source, _ = holding(tmp_path)
    morning = day(EX) - timedelta(hours=5)
    assert not session._price_split(AAPL, 390.0, morning)
    source.rescaled = True
    assert session._price_split(AAPL, 101.0, morning) and smooth(session.store)
    assert not session._price_split(AAPL, 101.0, morning)
    assert not session._price_split(AAPL, 50.0, morning), "una caída de verdad sí se decide"
    source.fail = True
    assert session._price_split(AAPL, 50.0, morning)


# --- diario


def test_el_diario_lee_lo_de_antes_en_acciones_nuevas_tambien_poco_a_poco(tmp_path: Path) -> None:
    path = tmp_path / "j.jsonl"
    journal, reader = JsonlJournal(path), JournalReader()
    msft = Instrument("MSFT", AssetClass.STOCK)
    journal.record_fill(Fill(AAPL, day(0), 10, 400.0, 1.0), "paper")
    journal.record_fill(Fill(msft, day(0), 5, 300.0, 1.0), "paper")
    reader.read(path)
    note = Note(day(1), "split", AAPL, (4.0, day(1)))
    journal.record_note(note, "paper")
    journal.record_note(note, "paper")  # el motor cayó antes de guardar que ya la había escrito
    journal.record_fill(Fill(AAPL, day(2), -40, 110.0, 1.0), "paper")
    expected = [(AAPL, 40, 100.0), (msft, 5, 300.0), (AAPL, -40, 110.0)]
    for read in (reader.read(path), read_journal(path)):
        assert [(f.instrument, f.quantity, f.price) for f in read.fills] == expected
        assert read.notes[0] == note
    assert MemoryJournal().notes == []
