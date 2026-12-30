"""S19: el motor operando en IBKR paper cada sesión (cliente IBKR y fuente de datos falsos, sin red)."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.contracts import AssetClass, Bar, Instrument
from core.interfaces import BarReader
from core.market_calendar import UsMarketCalendar
from data.config import DataConfig, load_data_config
from data.models import RawBar
from data.store import BarStore, MemoryBackend, ParquetBackend
from engine.daily_report import AFTER_DAILY_BARS, DEFAULT_AFTER
from engine.journal import MemoryJournal
from engine.live import (
    DAILY_TRIES,
    OPEN_LOOK,
    OPENING,
    QUEUED_POLL,
    LiveAsset,
    LiveConfig,
    LiveSession,
    LockedError,
    build_session,
    held_instruments,
    market_open,
    opening_pause,
    pid_alive,
    process_lock,
    refresh_bars,
    stale_assets,
)
from engine.runner import EngineConfig
from engine.timeframes import subfolder
from execution.ibkr_client import UnsupportedInstrumentError
from tests.helpers_engine import random_walk
from tests.helpers_execution import FakeIbkrClient, make_settings

SPY = Instrument("SPY", AssetClass.ETF)
START = datetime(2023, 1, 2, 21, 0, tzinfo=UTC)  # cierre de NY en UTC (invierno)
CLOSES = random_walk(420, seed=7, drift=0.002, vol=0.01)


def day(i: int) -> datetime:
    return START + timedelta(days=i)


@dataclass
class FakeSource:
    """Proveedor de datos: velas diarias cuyo cierre está en ``[start, end]``."""

    name: str = "falsa"
    fail: bool = False
    calls: list[tuple[datetime, datetime]] = field(default_factory=list)

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
        self.calls.append((start, end))
        if self.fail:
            raise ConnectionError("proveedor caído")
        out: list[RawBar] = []
        for i, close in enumerate(CLOSES):
            ts = day(i)
            if start <= ts <= end:
                prev = CLOSES[i - 1] if i else close
                out.append(RawBar(ts, prev, max(prev, close) * 1.003, min(prev, close) * 0.997, close, 1e6))
        return out


def live_config(tmp: Path, **kw: object) -> LiveConfig:
    base: dict[str, object] = {
        "assets": (LiveAsset(SPY, "falsa"),),
        "history_start": START - timedelta(days=1),
        "lock_path": tmp / "live.lock",
    }
    base.update(kw)
    return LiveConfig(**base)  # type: ignore[arg-type]


def session(
    tmp: Path, source: FakeSource, *, stops: bool = False, **kw: object
) -> tuple[object, FakeIbkrClient, MemoryJournal, BarStore]:
    client = FakeIbkrClient()
    client.prices["STK:SPY:USD:SMART"] = CLOSES[-1]
    store = BarStore(MemoryBackend())
    journal = MemoryJournal()
    data_config = load_data_config()
    s = build_session(
        client=client,
        config=live_config(tmp, **kw),
        store=store,
        data_config=data_config,
        journal=journal,
        settings=make_settings(tmp, protective_stops=stops),
        engine_config=EngineConfig(lookback_bars=300, state_path=tmp / "state.json"),
        capital=10_000.0,
        source_factory=lambda spec, cfg: source,
    )
    return s, client, journal, store


def test_config_de_ejemplo_se_lee_y_es_operable() -> None:
    cfg = LiveConfig.from_config()
    assert cfg.universe and all(isinstance(i, Instrument) for i in cfg.universe)
    assert cfg.interval_minutes > 0


def test_config_rechaza_universo_vacio_y_repetidos() -> None:
    with pytest.raises(ValueError, match="vacío"):
        LiveConfig.from_dict({"universe": []})
    entry = {"symbol": "SPY", "asset_class": "etf"}
    with pytest.raises(ValueError, match="repetidos"):
        LiveConfig.from_dict({"universe": [entry, entry]})


def test_activo_no_operable_en_ibkr_falla_al_arrancar(tmp_path: Path) -> None:
    eur = Instrument("SAN", AssetClass.STOCK, "EUR")
    with pytest.raises(UnsupportedInstrumentError):
        session(tmp_path, FakeSource(), assets=(LiveAsset(eur, "falsa"),))


def test_mercado_abierto_segun_horario_de_cada_bolsa() -> None:
    cfg = load_data_config()
    grace = timedelta(minutes=10)
    lunes = datetime(2024, 3, 4, tzinfo=UTC)  # NY en horario de invierno: 14:30-21:00 UTC
    assert not market_open(lunes.replace(hour=12), [SPY], cfg, grace=grace)
    assert market_open(lunes.replace(hour=15), [SPY], cfg, grace=grace)
    assert market_open(lunes.replace(hour=22, minute=5), [SPY], cfg, grace=grace)  # recoge la vela de cierre
    assert not market_open(lunes.replace(hour=23), [SPY], cfg, grace=grace)
    sabado = datetime(2024, 3, 9, 15, tzinfo=UTC)
    assert not market_open(sabado, [SPY], cfg, grace=grace)
    btc = Instrument("BTC/USD", AssetClass.CRYPTO)
    assert market_open(sabado, [SPY, btc], cfg, grace=grace)  # cripto: siempre


def test_candado_impide_dos_procesos(tmp_path: Path) -> None:
    lock = tmp_path / "x" / "live.lock"
    now = datetime(2024, 1, 1, tzinfo=UTC)
    with process_lock(lock, now), pytest.raises(LockedError, match="ya hay un motor"), process_lock(lock, now):
        pass
    assert not lock.exists()  # se libera al terminar


def test_refresh_descarga_historia_la_primera_vez_y_luego_solo_lo_reciente(tmp_path: Path) -> None:
    source = FakeSource()
    store = BarStore(MemoryBackend())
    cfg: DataConfig = load_data_config()
    now = day(400) + timedelta(hours=3)
    assets = [LiveAsset(SPY, "falsa")]
    notes = refresh_bars(
        assets, store, cfg, now, refresh_days=10, history_start=START, source_factory=lambda s, c: source
    )
    assert notes == []
    assert source.calls[-1][0] == START
    refresh_bars(assets, store, cfg, now, refresh_days=10, history_start=START, source_factory=lambda s, c: source)
    assert source.calls[-1][0] == now - timedelta(days=10)


def test_refresh_dice_en_el_registro_que_vela_ha_descartado(capsys: pytest.CaptureFixture[str]) -> None:
    """Se tiraba sin decir nada: NKE salía en «datos viejos, hoy no operan» y su vela estaba en Yahoo."""

    class Broken(FakeSource):
        def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
            *good, last = super().fetch(instrument, start, end)
            return [*good, RawBar(last.timestamp, 0.0, last.high, last.low, last.close, last.volume)]

    store, now = BarStore(MemoryBackend()), day(10) + timedelta(hours=2)
    assets = (LiveAsset(SPY, "yahoo:1d"),)

    def refresh(source: FakeSource) -> str:
        refresh_bars(
            assets,
            store,
            load_data_config(),
            now,
            refresh_days=5,
            history_start=START - timedelta(days=1),
            source_factory=lambda spec, cfg: source,
        )
        return capsys.readouterr().err

    assert "velas descartadas de SPY: " in refresh(Broken())
    assert store.last_timestamp(SPY) == day(9)
    assert refresh(FakeSource()) == "" and store.last_timestamp(SPY) == day(10)


def test_refresh_usa_una_sola_fuente_por_tipo_y_la_cierra(tmp_path: Path) -> None:
    """Una fuente de IBKR por activo abría varias conexiones con el mismo clientId: «Error 326» en la Surface."""
    made: list[FakeSource] = []
    closed: list[FakeSource] = []

    class Closable(FakeSource):
        def close(self) -> None:
            closed.append(self)

    def factory(spec: str, cfg: DataConfig) -> FakeSource:
        made.append(Closable())
        return made[-1]

    qqq = Instrument("QQQ", AssetClass.ETF)
    assets = [LiveAsset(SPY, "ibkr:1h"), LiveAsset(qqq, "ibkr:1h")]
    now = day(400) + timedelta(hours=3)
    notes = refresh_bars(
        assets,
        BarStore(MemoryBackend()),
        load_data_config(),
        now,
        refresh_days=10,
        history_start=START,
        source_factory=factory,
    )
    assert notes == [] and len(made) == 1 and closed == made


def test_velas_retocadas_por_el_proveedor_un_solo_aviso_y_solo_si_hay_nuevas() -> None:
    backend = MemoryBackend()
    store = BarStore(backend)
    cfg: DataConfig = load_data_config()
    now = day(400) + timedelta(hours=3)
    qqq = Instrument("QQQ", AssetClass.ETF)
    assets = [LiveAsset(SPY, "falsa"), LiveAsset(qqq, "falsa")]
    seen: dict[str, int] = {}

    def run(volume: float, price: float = 1.0) -> list[str]:
        class Retouched(FakeSource):
            def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
                bars = super().fetch(instrument, start, end)
                return [
                    RawBar(b.timestamp, b.open * price, b.high * price, b.low * price, b.close * price, volume)
                    for b in bars
                ]

        return refresh_bars(
            assets,
            store,
            cfg,
            now,
            refresh_days=2,
            history_start=START,
            source_factory=lambda s, c: Retouched(),
            reported_conflicts=seen,
        )

    assert run(1e6) == []
    assert run(2e6, 1.005) == []  # el volumen, o un precio por poco: Yahoo lo hace con casi toda la lista
    notes = run(2e6, 1.02)  # el proveedor cambia los precios de las velas ya guardadas
    assert len(notes) == 1 and "SPY" in notes[0] and "QQQ" in notes[0] and "no frena" in notes[0]
    assert run(2e6, 1.02) == []  # mismas velas cambiadas en el siguiente paso: no se repite el aviso
    assert run(1e6) == [] and len(run(2e6, 1.02)) == 1  # ya no había ninguna y vuelve a pasar: se avisa otra vez
    assert all(b.volume == 1e6 for b in backend.load(SPY)[-2:])  # se conserva lo guardado


def test_fallo_de_datos_se_apunta_y_no_para(tmp_path: Path) -> None:
    notes = refresh_bars(
        [LiveAsset(SPY, "falsa")],
        BarStore(MemoryBackend()),
        load_data_config(),
        day(5),
        refresh_days=10,
        history_start=START,
        source_factory=lambda s, c: FakeSource(fail=True),
    )
    assert len(notes) == 1 and "no se pudo actualizar SPY" in notes[0]


@pytest.mark.parametrize("spec", ["ibkr:1h", "yahoo:1h"])
def test_a_source_that_cannot_be_opened_does_not_leave_the_others_without_candles(spec: str) -> None:
    """Con IBKR cerrado el fallo llega al crear la fuente, antes de descargar nada."""
    qqq, source = Instrument("QQQ", AssetClass.ETF), FakeSource()

    def build(wanted: str, cfg: DataConfig) -> FakeSource:
        if wanted == spec:
            raise ConnectionError("no contesta")
        return source

    store = BarStore(MemoryBackend())
    notes = refresh_bars(
        [LiveAsset(SPY, spec), LiveAsset(qqq, "falsa")],
        store,
        load_data_config(),
        day(5),
        refresh_days=10,
        history_start=START,
        source_factory=build,
    )
    assert notes == ["datos: no se pudo actualizar SPY: ConnectionError: no contesta"]
    assert store.instruments() == [qqq] and store.last_timestamp(qqq) is not None


def test_paso_completo_en_paper_actualiza_datos_decide_y_envia_a_ibkr(tmp_path: Path) -> None:
    source = FakeSource()
    s, client, journal, store = session(tmp_path, source)
    assert s.engine.mode == "paper"  # type: ignore[attr-defined]
    for i in range(380, 420):
        now = day(i) + timedelta(hours=3)  # después del cierre + retraso de data/
        result = s.run_once(now)  # type: ignore[attr-defined]
        assert result.now == now
    assert store.instruments() == [SPY]
    assert journal.equity, "cada paso deja la equity en el diario"
    assert journal.decisions, "con velas nuevas el motor decide"
    assert client.placed, "en una tendencia alcista clara el motor envía alguna orden a IBKR"
    assert not (tmp_path / "live.lock").exists()
    assert (tmp_path / "state.json").exists(), "estado y kill-switch quedan en disco"


def test_un_dia_entero_con_velas_de_1_dia(tmp_path: Path) -> None:
    """Decide tras el cierre, la orden espera a la apertura siguiente y allí se pone el stop. En la sesión, nada más."""
    source = FakeSource()
    s, client, journal, _ = session(tmp_path, source, stops=True, assets=(LiveAsset(SPY, "yahoo:1d"),))
    calendar = UsMarketCalendar()
    closed = START
    for i in range(380, 419):
        closed = day(i)
        if calendar.is_trading_day(closed.date()):
            s.run_once(closed + timedelta(minutes=61))  # type: ignore[attr-defined]  # la vela ya es definitiva
        if client.placed:
            break
    (order,) = client.placed
    assert (order.order_type, order.tif) == ("MKT", "DAY")
    decided, asked = len(journal.decisions), len(source.calls)

    s.run_once(closed + timedelta(minutes=66))  # type: ignore[attr-defined]
    assert client.placed == [order] and not client.cancel_requests, "la orden se queda en cola hasta la apertura"
    assert held_instruments(make_settings(tmp_path)) == [SPY], "aunque la lista cambie de noche, el valor sigue en ella"

    opens, closes = calendar.next_session(closed + timedelta(hours=2))
    client.midnight()
    client.execute(order.order_ref, price=client.prices["STK:SPY:USD:SMART"], at=opens)
    s.run_once(opens + timedelta(seconds=20))  # type: ignore[attr-defined]
    stop = client.placed[-1]
    assert stop.order_type in ("STP", "TRAIL") and stop.tif == "GTC", "el stop se pone en el primer paso"
    assert stop.quantity == order.quantity and stop.action is not order.action
    now = opens + timedelta(minutes=5)
    while now < closes:
        s.run_once(now)  # type: ignore[attr-defined]
        now += timedelta(minutes=30)
    assert len(journal.decisions) == decided, "sin vela nueva no decide"
    assert len(source.calls) == asked, "ni pide velas"
    assert held_instruments(make_settings(tmp_path)) == [SPY]  # la posición, una sola vez aunque tenga su stop vivo


def test_la_decision_del_dia_se_reintenta_con_la_bolsa_cerrada(tmp_path: Path) -> None:
    """El bucle solo daba pasos hasta 10 minutos tras las 17:00 de Nueva York: si fallaba Yahoo o el equipo estaba
    apagado, al abrir ya era tarde y se perdía la decisión del día."""
    source = FakeSource()
    s, _, _, _ = session(tmp_path, source, assets=(LiveAsset(SPY, "yahoo:1d"),))
    assert isinstance(s, LiveSession)
    thursday, friday = day(402), day(403)
    assert friday.weekday() == 4
    s.run_once(thursday + timedelta(minutes=61))
    assert s.engine.last_decided(SPY) == thursday
    assert not s.wants_daily_step(thursday + timedelta(hours=8)), "ya está decidida: no hay nada que hacer de noche"
    assert not s.wants_daily_step(friday + timedelta(minutes=59)), "la vela del viernes aún no es definitiva"

    source.fail = True
    night = friday + timedelta(minutes=75)
    assert s.wants_daily_step(night)
    s.run_once(night)
    assert not s.wants_daily_step(night + timedelta(minutes=5)), "no se insiste en cada vuelta del bucle"
    for tries in range(1, 6):  # mientras falle a todos, sigue
        assert s.wants_daily_step(night + tries * timedelta(minutes=30))
        s.run_once(night + tries * timedelta(minutes=30))
    source.fail = False
    saturday = friday + timedelta(hours=20)
    assert s.wants_daily_step(saturday)
    s.run_once(saturday)
    assert s.engine.last_decided(SPY) == friday
    assert not s.wants_daily_step(saturday + timedelta(hours=1))


def test_un_paso_que_falla_no_cuenta_como_decidido(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """De noche IBKR se reinicia: con las velas ya guardadas, solo falta decidir."""
    s, _, _, store = session(tmp_path, FakeSource(), assets=(LiveAsset(SPY, "yahoo:1d"),))
    assert isinstance(s, LiveSession)
    night = day(403) + timedelta(hours=3)
    assert s.wants_daily_step(night)
    with monkeypatch.context() as broken:

        def down(now: datetime) -> object:
            raise ConnectionError("IBKR no responde")

        broken.setattr(s.engine, "step", down)
        with pytest.raises(ConnectionError):
            s.run_once(night)
    assert store.last_timestamp(SPY) == day(403) and s.daily_tries == {}
    assert s.wants_daily_step(night + timedelta(minutes=30))
    s.run_once(night + timedelta(minutes=30))
    assert s.engine.last_decided(SPY) == day(403)


def _step(session: LiveSession) -> bool:
    """El paso que acaba de pedir ``wants_daily_step``, a la misma hora (como hace el bucle)."""
    assert session.daily_try is not None
    session.run_once(session.daily_try)
    return True


def test_un_valor_sin_vela_no_tiene_al_motor_dando_pasos_toda_la_noche(tmp_path: Path) -> None:
    """Un valor suspendido no va a tener vela. Uno que entra en la lista de noche, sí: se decide antes de que abra."""
    names = [Instrument(n, AssetClass.ETF) for n in ("QQQ", "IWM", "DIA")]

    class Partial(FakeSource):
        def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
            return [] if instrument.symbol == "DIA" else super().fetch(instrument, start, end)

    def assets(*instruments: Instrument) -> tuple[LiveAsset, ...]:
        return tuple(LiveAsset(i, "yahoo:1d") for i in instruments)

    first, _, _, _ = session(tmp_path, Partial(), assets=assets(SPY, names[0], names[2]))
    assert isinstance(first, LiveSession)
    evening = day(403) + timedelta(minutes=61)
    for minutes in (0, 5, 10):  # los pasos de justo tras el cierre van seguidos: no gastan los reintentos
        first.run_once(evening + timedelta(minutes=minutes))
    assert first.daily_tries == {}
    asked = [m for m in range(15, 300, 5) if first.wants_daily_step(evening + timedelta(minutes=m)) and _step(first)]
    assert asked == [15, 45, 75] and list(first.daily_tries.values()) == [DAILY_TRIES]

    second, _, _, _ = session(tmp_path, Partial(), assets=assets(SPY, *names))
    assert isinstance(second, LiveSession)
    second.continue_from(first)
    night = evening + timedelta(hours=7)
    assert second.wants_daily_step(night)
    second.run_once(night)
    assert second.engine.last_decided(names[1]) == day(403) and second.engine.last_decided(names[2]) is None
    assert not second.wants_daily_step(night + timedelta(hours=1))


def test_un_valor_con_la_vela_retrasada_decide_esa_misma_noche(tmp_path: Path) -> None:
    """Yahoo tarda media hora con un valor. Los pasos de las 17:00, 17:05 y 17:10 de Nueva York gastaban los tres
    intentos y ese valor ya no decidía hasta el día siguiente."""
    late = Instrument("QQQ", AssetClass.ETF)
    others = [SPY, Instrument("IWM", AssetClass.ETF)]
    evening = day(403) + timedelta(minutes=61)

    class Slow(FakeSource):
        def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
            bars = super().fetch(instrument, start, end)
            return bars if instrument != late or end >= evening + timedelta(minutes=30) else bars[:-1]

    s, _, _, _ = session(tmp_path, Slow(), assets=tuple(LiveAsset(i, "yahoo:1d") for i in (*others, late)))
    assert isinstance(s, LiveSession)
    for minutes in (0, 5, 10):
        s.run_once(evening + timedelta(minutes=minutes))
    assert [s.engine.last_decided(i) for i in others] == [day(403)] * 2 and s.engine.last_decided(late) == day(402)
    for minutes in range(15, 60, 5):
        if s.wants_daily_step(evening + timedelta(minutes=minutes)):
            s.run_once(evening + timedelta(minutes=minutes))
    assert s.engine.last_decided(late) == day(403)


def test_con_ordenes_en_cola_se_mira_a_menudo_nada_mas_abrir() -> None:
    """Las entradas de velas de 1 día se ejecutan todas al abrir, y su stop sale en el paso que las ve ejecutadas."""
    opens = datetime(2024, 3, 4, 14, 30, tzinfo=UTC)  # lunes
    five, second = timedelta(minutes=5), timedelta(seconds=1)

    def pause(now: datetime, sent: datetime | None = None, instrument: Instrument = SPY) -> timedelta:
        pending = {} if sent is None else {instrument: SimpleNamespace(submitted_at=sent)}
        fake: Any = SimpleNamespace(engine=SimpleNamespace(pending=pending))
        return opening_pause(fake, now, five)

    friday = opens - timedelta(days=2, hours=16)
    assert pause(opens - timedelta(hours=1), friday) == five
    assert pause(opens - 60 * second, friday) == 60 * second + OPEN_LOOK, "se despierta al abrir, no 4 minutos después"
    assert pause(opens + OPEN_LOOK, friday) == QUEUED_POLL
    assert pause(opens + OPENING, friday) == five, "un valor suspendido no acelera el motor todo el día"
    assert pause(opens - 60 * second) == pause(opens + OPEN_LOOK) == five  # sin órdenes, el ritmo de siempre
    assert pause(opens + 60 * second, opens + 30 * second) == five  # enviada con la bolsa abierta: su stop ya salió
    assert pause(opens - 60 * second, friday, Instrument("BTC/USD", AssetClass.CRYPTO)) == five
    stub: Any = SimpleNamespace()
    assert opening_pause(stub, opens, five) == five


def test_datos_viejos_se_avisan_y_no_se_decide(tmp_path: Path) -> None:
    source = FakeSource()
    s, client, journal, _ = session(tmp_path, source)
    s.run_once(day(400) + timedelta(hours=3))  # type: ignore[attr-defined]
    before = len(journal.decisions)
    source.fail = True  # el proveedor se cae: la última vela se queda vieja
    s.run_once(day(410) + timedelta(hours=3))  # type: ignore[attr-defined]
    texts = [n.message for n in journal.notes]
    assert any("no se pudo actualizar SPY" in t for t in texts)
    assert any("datos viejos" in t and "SPY" in t for t in texts)
    assert len(journal.decisions) == before


def test_stale_assets_sin_velas() -> None:
    from data.store import PointInTimeReader

    reader = PointInTimeReader(BarStore(MemoryBackend()))
    assert stale_assets(reader, [SPY], day(1), timedelta(hours=96)) == ["SPY (sin velas)"]


def test_kill_switch_persiste_entre_procesos(tmp_path: Path) -> None:
    s, _, _, _ = session(tmp_path, FakeSource())
    s.engine.activate_kill_switch("prueba", day(400))  # type: ignore[attr-defined]
    s2, _, _, _ = session(tmp_path, FakeSource())
    assert s2.engine.kill_switch.active  # type: ignore[attr-defined]


def test_puerto_real_sigue_bloqueado() -> None:
    with pytest.raises(ValueError, match="REAL"):
        make_settings(None, port=7496)


def test_bucle_solo_da_pasos_con_el_mercado_abierto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import engine.live as live

    @dataclass
    class StubBroker:
        def disconnect(self) -> None:
            pass

    @dataclass
    class StubSession:
        broker: StubBroker = field(default_factory=StubBroker)
        steps: list[datetime] = field(default_factory=list)

        def has_commands(self) -> bool:
            return False

        def run_once(self, now: datetime) -> object:
            self.steps.append(now)
            raise RuntimeError("sin IBKR en el test")  # en bucle un error no para el proceso

    stub = StubSession()
    clock_now = [datetime(2024, 3, 4, 12, 0, tzinfo=UTC)]  # lunes, antes de la apertura de NY
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock_now[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(live, "build_session", lambda **kw: stub)
    monkeypatch.setattr(live, "_load_actions", lambda *a: None)
    monkeypatch.setattr(
        EngineConfig, "from_config", classmethod(lambda cls: EngineConfig(journal_path=tmp_path / "j.jsonl"))
    )
    config = live_config(tmp_path, store_path=tmp_path)
    monkeypatch.setattr(live.LiveConfig, "from_config", classmethod(lambda cls: config))
    learned_from: list[BarReader] = []

    def retrain(path: Path, reader: BarReader, now: datetime) -> None:
        learned_from.append(reader)

    monkeypatch.setattr(live, "auto_retrain", retrain)
    code = live.main(["--bucle", "--pasos", "3"], clock=lambda: clock_now[0], sleep=sleep, client_factory=object)
    assert code == 0
    assert len(stub.steps) == 3
    assert all(t >= datetime(2024, 3, 4, 14, 30, tzinfo=UTC) for t in stub.steps), "nada antes de la apertura"
    assert all(s <= 5.0 for s in slept)  # espera a trozos para atender al kill-switch de la app

    # Con el mercado cerrado aprende, una vez al día y también de los valores que ya no están en la lista de hoy.
    gone = Instrument("AAPL", AssetClass.STOCK)
    closed = datetime(2024, 3, 1, 15, 0, tzinfo=UTC)
    ParquetBackend(subfolder(tmp_path, "15m")).save(gone, [Bar(gone, closed, closed, 10, 11, 9, 10, 100)])
    assert len(learned_from) == 1
    assert len(learned_from[0].latest(gone, as_of=clock_now[0], count=5)) == 1


def test_bucle_con_velas_de_1_dia_decide_de_noche_y_vigila_la_apertura(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import engine.live as live

    opens = datetime(2024, 3, 4, 14, 30, tzinfo=UTC)  # lunes
    steps: list[datetime] = []

    class Session:
        broker = SimpleNamespace(disconnect=lambda: None)
        engine = SimpleNamespace(pending={})
        wants = True

        def has_commands(self) -> bool:
            return False

        def wants_daily_step(self, now: datetime) -> bool:
            wants, self.wants = self.wants, False
            return wants

        def run_once(self, now: datetime) -> object:
            steps.append(now)
            if now < opens:
                self.engine.pending = {SPY: SimpleNamespace(submitted_at=now)}
            elif len(steps) == 4:
                self.engine.pending = {}  # el tercer paso tras abrir ya la ve ejecutada
            return SimpleNamespace(fills=(), decisions=())

    clock = [datetime(2024, 3, 2, 3, 0, tzinfo=UTC)]  # noche del viernes: el equipo estaba apagado a las 17:00

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(live, "build_session", lambda **kw: Session())
    monkeypatch.setattr(live, "_load_actions", lambda *a: None)
    monkeypatch.setattr(live, "auto_retrain", lambda *a: None)
    engine_config = EngineConfig(journal_path=tmp_path / "j.jsonl")
    monkeypatch.setattr(EngineConfig, "from_config", classmethod(lambda cls: engine_config))
    config = live_config(tmp_path, store_path=tmp_path, assets=(LiveAsset(SPY, "yahoo:1d"),))
    monkeypatch.setattr(live.LiveConfig, "from_config", classmethod(lambda cls: config))
    code = live.main(["--bucle", "--pasos", "5"], clock=lambda: clock[0], sleep=sleep, client_factory=object)
    assert code == 0
    assert steps[0] == datetime(2024, 3, 2, 3, 0, tzinfo=UTC), "decide aunque la bolsa esté cerrada"
    after = [(at - opens).total_seconds() for at in steps[1:]]
    assert after[:3] == [10, 20, 40], "nada más abrir y cada 20 s como mucho hasta ver la orden ejecutada"
    assert after[3] == 320, "luego, el ritmo de siempre: cada 5 minutos y 20 segundos"


@pytest.mark.parametrize(("source", "after"), [("yahoo:1d", AFTER_DAILY_BARS), ("yahoo:1h", DEFAULT_AFTER)])
def test_el_resumen_del_dia_espera_a_lo_que_se_decide_tras_el_cierre(tmp_path: Path, source: str, after: time) -> None:
    from engine.journal import JsonlJournal
    from engine.live import _open_session

    journal = JsonlJournal(tmp_path / "journal.jsonl")
    s = _open_session(
        live_config(tmp_path, assets=(LiveAsset(SPY, source),)),
        FakeIbkrClient(),
        make_settings(tmp_path),
        BarStore(MemoryBackend()),
        load_data_config(),
        journal,
        EngineConfig(lookback_bars=300, state_path=tmp_path / "state.json"),
        10_000.0,
        day(1),
    )
    assert s.daily_report is not None and s.daily_report.after == after
    journal.close()


def test_modelo_ml_aprobado_cambia_los_pesos_del_director(tmp_path: Path) -> None:
    from core.contracts import Direction
    from portfolio.ml_weights import WeightModel

    model = WeightModel(1, START, START, 100, {"trend_v1": 2.0}, approved=True)
    client = FakeIbkrClient()
    s = build_session(
        client=client,
        config=live_config(tmp_path),
        store=BarStore(MemoryBackend()),
        data_config=load_data_config(),
        journal=MemoryJournal(),
        settings=make_settings(tmp_path),
        engine_config=EngineConfig(lookback_bars=300, state_path=tmp_path / "state.json"),
        capital=10_000.0,
        ml_model=model,
    )
    params = s.engine.director.params  # type: ignore[attr-defined]
    assert params.regime_multipliers[Direction.FLAT]["trend_v1"] == 2.0


def test_descuadre_al_arrancar_para_y_dice_como_ignorar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import engine.live as live
    from core.contracts import AssetClass, Instrument
    from execution.ibkr_broker import PositionMismatch, ReconciliationError, ReconciliationReport
    from execution.ibkr_client import ContractSpec, SecType

    nvda = ContractSpec(SecType.STOCK, "NVDA", "USD", "SMART")
    mismatch = PositionMismatch(nvda.key, Instrument("NVDA", AssetClass.STOCK), nvda, 0.0, 1000.0, 180.0)
    report = ReconciliationReport(datetime(2024, 3, 4, 15, tzinfo=UTC), "DU1", (mismatch,))
    seen: dict[str, object] = {}

    @dataclass
    class StubBroker:
        def disconnect(self) -> None:
            pass

    @dataclass
    class StubSession:
        broker: StubBroker = field(default_factory=StubBroker)

        def has_commands(self) -> bool:
            return False

        def run_once(self, now: datetime) -> object:
            raise ReconciliationError(report)

    def fake_build(**kw: object) -> StubSession:
        seen.update(kw)
        return StubSession()

    monkeypatch.setattr(live, "build_session", fake_build)
    monkeypatch.setattr(live, "_load_actions", lambda *a: None)
    monkeypatch.setattr(
        EngineConfig, "from_config", classmethod(lambda cls: EngineConfig(journal_path=tmp_path / "j.jsonl"))
    )
    monkeypatch.setattr(live.LiveConfig, "from_config", classmethod(lambda cls: live_config(tmp_path)))
    code = live.main(
        ["--una-vez", "--ignorar", "aapl"], clock=lambda: datetime(2024, 3, 4, 15, tzinfo=UTC), client_factory=object
    )
    assert code == 4
    assert "--ignorar NVDA" in capsys.readouterr().err
    settings = seen["settings"]
    assert "AAPL" in settings.ignore_symbols  # type: ignore[attr-defined]
    assert settings.on_startup_mismatch == "halt"  # type: ignore[attr-defined]
    live.main(
        ["--una-vez", "--adoptar-posiciones"], clock=lambda: datetime(2024, 3, 4, 15, tzinfo=UTC), client_factory=object
    )
    assert seen["settings"].on_startup_mismatch == "adopt"  # type: ignore[attr-defined]


def test_crea_el_csv_de_acciones_corporativas_vacio(tmp_path: Path) -> None:
    import engine.live as live

    path = tmp_path / "data_store" / "corporate_actions.csv"
    cfg = replace(load_data_config(), corporate_actions_path=path)
    actions = live._load_actions(cfg, BarStore(MemoryBackend()))
    assert path.read_text(encoding="utf-8").startswith("symbol,ex_date,kind,value")
    assert actions is not None


def test_diario_apunta_la_fuente_del_precio_solo_cuando_cambia(tmp_path: Path) -> None:
    source = FakeSource()
    s, client, journal, _ = session(tmp_path, source)
    i = 380
    while not client.placed:
        s.run_once(day(i) + timedelta(hours=3))  # type: ignore[attr-defined]
        i += 1
    client.execute(client.last_ref(), price=CLOSES[-1], at=day(i) + timedelta(hours=1))
    client.prices["STK:SPY:USD"] = CLOSES[-1]
    client.price_sources["STK:SPY:USD"] = "ibkr_vivo"
    for k in range(3):
        s.run_once(day(i + k) + timedelta(hours=3))  # type: ignore[attr-defined]
    client.price_sources["STK:SPY:USD"] = "ibkr_ultimo_cierre"
    s.run_once(day(i + 3) + timedelta(hours=3))  # type: ignore[attr-defined]
    texts = [n.message for n in journal.notes if n.message.startswith("precio de SPY")]
    assert texts.count("precio de SPY: ibkr_vivo") == 1
    assert texts[-1] == "precio de SPY: ibkr_ultimo_cierre"


def test_candado_huerfano_de_un_proceso_muerto_se_recupera(tmp_path: Path) -> None:
    """16-12: al actualizar la app a mitad de un paso quedaba el candado y el motor no arrancaba (código 3)."""
    lock = tmp_path / "live.lock"
    lock.write_text("pid 999999999 desde 2026-12-16T15:40:00+00:00", encoding="utf-8")
    assert not pid_alive(999999999)
    now = datetime(2026, 12, 16, 16, tzinfo=UTC)
    with process_lock(lock, now):
        assert lock.read_text(encoding="utf-8").startswith(f"pid {os.getpid()} ")
    assert not lock.exists()


def test_candado_de_un_proceso_vivo_no_se_roba(tmp_path: Path) -> None:
    lock = tmp_path / "live.lock"
    lock.write_text(f"pid {os.getppid()} desde 2026-12-16T15:40:00+00:00", encoding="utf-8")
    with pytest.raises(LockedError, match="ya hay un motor"), process_lock(lock, datetime(2026, 12, 16, tzinfo=UTC)):
        pass
    assert lock.exists()


def test_si_el_proveedor_se_cae_sale_un_solo_aviso_y_otro_al_volver() -> None:
    symbols = [f"S{i}" for i in range(9)]
    assets = [LiveAsset(Instrument(s, AssetClass.STOCK, "USD", "NASDAQ"), "falsa") for s in symbols]
    store, cfg = BarStore(MemoryBackend()), load_data_config()
    reported: set[str] = set()
    source = FakeSource(fail=True)

    def run() -> list[str]:
        return refresh_bars(
            assets,
            store,
            cfg,
            day(5),
            refresh_days=10,
            history_start=START,
            source_factory=lambda s, c: source,
            reported_failures=reported,
        )

    notes = run()
    assert len(notes) == 1 and "no se pudo actualizar S0, S1" in notes[0] and "y 3 más" in notes[0]
    assert run() == []  # sigue caído: no se repite en cada paso
    source.fail = False
    assert run() == ["datos: las velas vuelven a actualizarse en todos los activos"]
    assert reported == set() and run() == []


def test_al_rotar_la_lista_del_dia_no_se_repite_el_aviso_de_un_proveedor_caido(tmp_path: Path) -> None:
    source = FakeSource()
    before, _, journal, _ = session(tmp_path, source)
    after, _, _, _ = session(tmp_path, source)
    assert isinstance(before, LiveSession) and isinstance(after, LiveSession)
    after.journal = journal
    now = day(400) + timedelta(hours=3)
    before.run_once(now)
    source.fail = True
    before.run_once(now + timedelta(days=1))
    after.continue_from(before)
    after.run_once(now + timedelta(days=1, minutes=5))
    source.fail = False
    after.run_once(now + timedelta(days=1, minutes=10))
    said = [n.message for n in journal.notes if "actualiza" in n.message]
    assert said == [
        "datos: no se pudo actualizar SPY: ConnectionError: proveedor caído",
        "datos: las velas vuelven a actualizarse en todos los activos",
    ]


def test_un_activo_que_sale_de_la_lista_no_se_queda_como_averiado() -> None:
    from engine.live import _failure_notes

    reported = {"VIEJO", "SPY"}
    assert _failure_notes({}, {"SPY"}, reported) == []  # SPY no tocaba: sigue averiado; VIEJO ya no está
    assert reported == {"SPY"}
    assert _failure_notes({}, set(), reported) == ["datos: las velas vuelven a actualizarse en todos los activos"]
