"""Velas en directo de Finnhub (``engine.live_bars``) con Yahoo de respaldo: sin red, con el reloj de mentira."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Bar, Instrument
from data.config import load_data_config
from data.models import RawBar
from data.store import BarStore, MemoryBackend
from engine.live import LiveAsset, LiveConfig, refresh_bars, session_bar_due
from engine.live_bars import LiveBars, LiveBarsConfig, start_live_bars
from execution.finnhub_stream import Trade

AAPL = Instrument("AAPL", AssetClass.STOCK)
MSFT = Instrument("MSFT", AssetClass.STOCK)
CFG = load_data_config()
MARGIN = CFG.intraday_margin
OPEN = datetime(2026, 12, 28, 14, 30, tzinfo=UTC)  # lunes, 09:30 en Nueva York
FRIDAY = datetime(2026, 12, 24, 21, 0, tzinfo=UTC)  # última vela del jueves 24 (cerró a las 13:00; el 25, festivo)
Q = timedelta(minutes=15)


class Market:
    """Operaciones inventadas cada 5 s, el canal que las manda y el Yahoo que da las mismas velas."""

    def __init__(self, path: Path | None = None, *, share: float = 1.0, **config: float) -> None:
        self.now = OPEN - timedelta(minutes=5)
        self.share = share  # parte del volumen que trae el canal
        self.live = LiveBars(LiveBarsConfig(**config), CFG.sessions, clock=lambda: self.now, path=path)  # type: ignore[arg-type]
        self.store = BarStore(MemoryBackend())
        self.asked: list[str] = []
        self.off = 0.0  # cuánto se equivoca Yahoo (o el canal) en el precio
        self.yahoo_down = False

    def start(self, *assets: tuple[Instrument, str]) -> None:
        self.assets = [LiveAsset(i, f"yahoo:{f}") for i, f in assets]
        self.live.set_assets(assets)
        for instrument, _ in assets:
            self.live.on_subscribed(instrument.symbol)
            self.store.write([Bar(instrument, FRIDAY, FRIDAY + timedelta(hours=1), 100, 101, 99, 100, 1000)])

    @staticmethod
    def price(at: datetime) -> float:
        seconds = (at - OPEN).total_seconds()
        return 100.0 + 0.0005 * seconds + 0.2 * ((seconds // 60) % 3)

    def trade_until(self, end: datetime) -> None:
        while self.now < end:
            for asset in self.assets:
                self.live.on_trades(
                    [Trade(asset.instrument.symbol, self.price(self.now), 10 * self.share, self.now.timestamp())]
                )
            self.now += timedelta(seconds=5)

    def yahoo_bar(self, start: datetime, close: datetime) -> RawBar:
        prices = []
        at = start
        while at < close:
            prices.append(self.price(at) * (1 + self.off))
            at += timedelta(seconds=5)
        return RawBar(close, prices[0], max(prices), min(prices), prices[-1], 10.0 * len(prices))

    def step(self) -> list[str]:
        market = self

        class Yahoo:
            name = "yahoo"
            session_timeframe = "15m"
            dropped_off_session = 0

            def __init__(self, spec: str) -> None:
                self.frame = timedelta(hours=1) if spec.endswith("1h") else timedelta(minutes=int(spec[6:-1]))

            def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
                market.asked.append(instrument.symbol)
                if market.yahoo_down:
                    raise ConnectionError("caído")
                out, at = [], OPEN
                while at + self.frame <= min(market.now, OPEN + timedelta(hours=6, minutes=30)):
                    out.append(market.yahoo_bar(at, at + self.frame))
                    at += self.frame
                return out

        return refresh_bars(
            self.assets, self.store, CFG, self.now, refresh_days=10, history_start=OPEN - timedelta(days=30),
            source_factory=lambda spec, c: Yahoo(spec), live=self.live, reported_conflicts={}, workers=1,
        )  # fmt: skip

    def run_until(self, end: datetime) -> list[str]:
        """Como el motor: un paso cada 5 min + 20 s."""
        notes: list[str] = []
        at = self.now.replace(second=20, microsecond=0)
        at -= timedelta(minutes=at.minute % 5)
        while at <= end:
            if at > self.now:
                self.trade_until(at)
                notes += self.step() + self.live.notes(self.now)
            at += timedelta(minutes=5)
        self.trade_until(end)
        return notes

    def bars(self, instrument: Instrument = AAPL) -> list[Bar]:
        return [b for b in self.store._all_bars(instrument) if b.timestamp > OPEN]

    def direct(self, instrument: Instrument = AAPL) -> list[datetime]:
        return [b.timestamp for b in self.bars(instrument) if b.available_at - b.timestamp < MARGIN]


def test_empieza_con_yahoo_y_pasa_a_directo_cuando_cuadran() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    notes = market.run_until(OPEN + 8 * Q + timedelta(minutes=1))
    assert [b.timestamp for b in market.bars()] == [OPEN + n * Q for n in range(1, 9)]  # ni huecos ni repetidas
    assert market.direct() == [OPEN + n * Q for n in range(4, 9)]  # tras 3 que cuadran
    assert [n for n in notes if "en marcha" in n] == notes  # un aviso, y ninguno de «velas retocadas»
    for bar in market.bars():
        same = market.yahoo_bar(bar.timestamp - Q, bar.timestamp)
        assert (bar.open, bar.high, bar.low, bar.close) == pytest.approx((same.open, same.high, same.low, same.close))
        assert bar.volume == pytest.approx(same.volume)


def test_la_vela_en_directo_esta_en_el_paso_de_su_cierre_sin_pedir_nada_a_yahoo() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 5 * Q)
    market.asked.clear()
    market.trade_until(OPEN + 5 * Q + timedelta(seconds=20))
    market.step()
    last = market.bars()[-1]
    assert last.timestamp == OPEN + 5 * Q
    assert last.available_at == last.timestamp + timedelta(seconds=12) <= market.now
    assert market.asked == []


def test_antes_de_asentarse_no_se_entrega() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 5 * Q)
    market.trade_until(OPEN + 5 * Q + timedelta(seconds=10))
    assert market.live.ready(AAPL, OPEN + 4 * Q, market.now) == []


def test_un_corte_en_medio_deja_esa_vela_a_yahoo_y_luego_vuelve() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 5 * Q + timedelta(minutes=6))
    market.live.on_down()
    market.trade_until(market.now + timedelta(seconds=30))
    market.live.on_subscribed("AAPL")
    market.run_until(OPEN + 8 * Q + timedelta(minutes=1))
    assert [b.timestamp for b in market.bars()] == [OPEN + n * Q for n in range(1, 9)]
    assert OPEN + 6 * Q not in market.direct()  # la del corte
    assert OPEN + 7 * Q in market.direct() and OPEN + 8 * Q in market.direct()


def test_si_finnhub_se_cae_todo_sigue_por_yahoo_y_se_avisa_una_vez() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 4 * Q + timedelta(minutes=1))
    market.live.on_down()
    notes = market.run_until(OPEN + 7 * Q + timedelta(minutes=6))
    assert [b.timestamp for b in market.bars()] == [OPEN + n * Q for n in range(1, 8)]
    assert len(notes) == 1 and "sin conexión con Finnhub" in notes[0]
    market.live.on_subscribed("AAPL")
    assert market.live.notes(market.now) == ["velas en directo: Finnhub ha vuelto"]


def test_si_dejan_de_cuadrar_vuelve_a_yahoo() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 4 * Q + timedelta(minutes=1))
    assert market.direct()
    market.off = 0.004
    notes = market.run_until(OPEN + 12 * Q)
    assert any("no cuadran con Yahoo" in n and "AAPL" in n for n in notes)
    assert market.bars()[-1].timestamp not in market.direct()


def test_nunca_se_usa_si_no_cuadra() -> None:
    market = Market()
    market.off = 0.004
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 8 * Q + timedelta(minutes=6))
    assert market.direct() == [] and len(market.bars()) == 8


def test_el_volumen_se_lleva_a_la_escala_de_yahoo_si_el_canal_solo_trae_una_parte() -> None:
    market = Market(share=0.03)
    market.start((AAPL, "15m"))
    notes = market.run_until(OPEN + 6 * Q + timedelta(minutes=1))
    assert market.direct()
    assert market.bars()[-1].volume == pytest.approx(market.yahoo_bar(OPEN + 5 * Q, OPEN + 6 * Q).volume)
    assert any("el 3%" in n for n in notes)


def test_un_precio_suelto_no_estira_la_vela() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 4 * Q + timedelta(minutes=3, seconds=30))
    market.live.on_trades([Trade("AAPL", 90.0, 500, market.now.timestamp())])
    market.run_until(OPEN + 5 * Q + timedelta(minutes=1))
    last = market.bars()[-1]
    assert last.timestamp in market.direct() and last.low > 99


def test_un_salto_de_verdad_si_cuenta() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 4 * Q + timedelta(minutes=3))
    for n in range(3):
        market.live.on_trades([Trade("AAPL", 90.0, 500, market.now.timestamp() + n / 10)])
    market.run_until(OPEN + 5 * Q + timedelta(minutes=1))
    assert market.bars()[-1].low == 90.0


def test_con_yahoo_caido_los_valores_en_directo_siguen_operando() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 4 * Q + timedelta(minutes=1))
    market.yahoo_down = True
    market.run_until(OPEN + 8 * Q + timedelta(minutes=1))
    assert market.bars()[-1].timestamp == OPEN + 8 * Q


def test_velas_de_media_hora_y_una_hora() -> None:
    market = Market()
    market.start((AAPL, "30m"), (MSFT, "1h"))
    market.run_until(OPEN + timedelta(hours=5, minutes=1))
    assert OPEN + timedelta(hours=5) in market.direct(AAPL) and OPEN + timedelta(hours=5) in market.direct(MSFT)
    last = market.bars(MSFT)[-1]
    same = market.yahoo_bar(last.timestamp - timedelta(hours=1), last.timestamp)
    assert (last.open, last.high, last.low, last.close) == (same.open, same.high, same.low, same.close)


def test_la_ultima_vela_del_dia_es_de_yahoo() -> None:
    market = Market()
    market.start((AAPL, "15m"))
    close = OPEN + timedelta(hours=6, minutes=30)
    market.run_until(close + timedelta(minutes=2))
    assert market.bars()[-1].timestamp == close - Q
    market.run_until(close + timedelta(minutes=66))
    assert market.bars()[-1].timestamp == close and close not in market.direct()


def test_lo_comprobado_sobrevive_a_un_reinicio(tmp_path: Path) -> None:
    path = tmp_path / "velas_directo.json"
    market = Market(path)
    market.start((AAPL, "15m"))
    market.run_until(OPEN + 4 * Q + timedelta(minutes=1))
    after = Market(path)
    after.now, after.store = market.now, market.store
    after.assets = market.assets
    after.live.set_assets([(AAPL, "15m")])
    after.live.on_subscribed("AAPL")
    after.run_until(OPEN + 6 * Q + timedelta(minutes=1))
    assert OPEN + 5 * Q not in after.direct()  # la del reinicio está a medias
    assert OPEN + 6 * Q in after.direct()
    path.write_text("roto", encoding="utf-8")
    Market(path)  # no lanza


def test_no_pasa_de_50_valores_y_van_antes_los_marcos_cortos() -> None:
    class Wire:
        error = None
        symbols: tuple[str, ...] = ()

        def set_symbols(self, symbols: Sequence[str]) -> None:
            self.symbols = tuple(symbols)

    live = LiveBars(LiveBarsConfig(), CFG.sessions)
    live.stream = wire = Wire()  # type: ignore[assignment]
    hours = [(Instrument(f"H{n}", AssetClass.STOCK), "1h") for n in range(40)]
    quarters = [(Instrument(f"Q{n}", AssetClass.STOCK), "15m") for n in range(20)]
    others = [
        (Instrument("BTC/USD", AssetClass.CRYPTO), None),
        (Instrument("SAN", AssetClass.STOCK, "EUR", "BME"), "15m"),
        (Instrument("BRK-B", AssetClass.STOCK), "15m"),
    ]
    live.set_assets([*hours, *others, *quarters])
    assert len(wire.symbols) == 50 and wire.symbols[0] == "BRK.B"
    assert set(wire.symbols[1:21]) == {f"Q{n}" for n in range(20)}
    assert "SAN" not in wire.symbols and "BTC/USD" not in wire.symbols


def test_configuracion() -> None:
    assert LiveConfig.from_config().live_bars == LiveBarsConfig()  # el ejemplo dice lo mismo que el código
    assert start_live_bars(LiveBarsConfig(), CFG.sessions, " ") is None  # sin clave, nada
    assert start_live_bars(replace(LiveBarsConfig(), enabled=False), CFG.sessions, "x") is None
    for bad in ({"max_symbols": 51}, {"enabled": "sí"}, {"min_checks": 0}, {"tolerance_pct": 0}, {"settle_seconds": 0}):
        with pytest.raises(ValueError, match="live_bars"):
            LiveBarsConfig.from_dict(bad)


def test_no_se_pide_a_yahoo_una_vela_que_aun_no_puede_dar() -> None:
    def due(last: datetime, now: datetime, frame: str = "1h") -> bool:
        return session_bar_due(AAPL, frame, last, now, CFG)

    hour = timedelta(hours=1)
    assert not due(FRIDAY, OPEN + hour + timedelta(seconds=20))
    assert due(FRIDAY, OPEN + hour + MARGIN)
    assert not due(OPEN + hour, OPEN + timedelta(minutes=95))
    assert due(OPEN + hour, OPEN + timedelta(hours=3))  # le falta una: se pide
    last_half_hour = OPEN + timedelta(hours=6)
    assert not due(last_half_hour, OPEN + timedelta(hours=7))  # la del cierre tarda una hora en ser definitiva
    assert due(last_half_hour, OPEN + timedelta(hours=7, minutes=30))
    assert due(FRIDAY - timedelta(days=5), OPEN)  # días atrasada


def test_un_valor_de_1_dia_no_va_en_directo_y_sus_velas_siguen_saliendo_de_yahoo() -> None:
    """Con todo el escáner en 1 día la conexión de Finnhub se queda sin valores, y el motor va como siempre."""
    market = Market()
    market.start((AAPL, "1d"))
    assert market.live._frames == {}
    market.live.set_assets([(AAPL, "1d"), (MSFT, "15m")])
    assert market.live._frames == {MSFT: "15m"}
    market.trade_until(OPEN + timedelta(hours=2))
    close = OPEN + timedelta(hours=6, minutes=30)

    class Yahoo:
        name = "yahoo"

        def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
            market.asked.append(instrument.symbol)
            return [RawBar(close, 100.0, 103.0, 99.0, 102.0, 1e6)]

    def refresh(now: datetime) -> list[str]:
        return refresh_bars(
            market.assets, market.store, CFG, now, refresh_days=10, history_start=OPEN - timedelta(days=30),
            source_factory=lambda spec, c: Yahoo(), live=market.live, workers=1,
        )  # fmt: skip

    assert refresh(OPEN + timedelta(hours=2)) == [] and market.asked == [], "en la sesión no se pide nada"
    assert refresh(close + timedelta(hours=1)) == [] and market.asked == ["AAPL"]
    assert [b.timestamp for b in market.bars()] == [close]


def test_el_bucle_abre_una_conexion_la_da_a_la_sesion_y_la_cierra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from engine import live as live_module
    from engine.runner import EngineConfig

    made: list[tuple[str, Path | None]] = []
    log: list[object] = []

    class Fake:
        def close(self) -> None:
            log.append("cerrada")

    def start(config: LiveBarsConfig, sessions: object, key: str, path: Path | None) -> Fake:
        made.append((key, path))
        return Fake()

    class Session:
        class broker:  # noqa: N801
            disconnect = staticmethod(lambda: None)

        def use_live_bars(self, live: object) -> None:
            log.append(live)

        def has_commands(self) -> bool:
            return False

        def run_once(self, now: datetime) -> object:
            raise RuntimeError("sin IBKR en el test")

    clock = [OPEN]
    monkeypatch.setenv("FINNHUB_API_KEY", "k")
    monkeypatch.setattr(live_module, "start_live_bars", start)
    monkeypatch.setattr(live_module, "build_session", lambda **kw: Session())
    monkeypatch.setattr(live_module, "_load_actions", lambda *a: None)
    engine = EngineConfig(journal_path=tmp_path / "j.jsonl", state_path=tmp_path / "state.json")
    monkeypatch.setattr(EngineConfig, "from_config", classmethod(lambda cls: engine))
    config = LiveConfig(assets=(LiveAsset(AAPL, "yahoo:15m"),), lock_path=tmp_path / "l", store_path=tmp_path / "v")
    monkeypatch.setattr(LiveConfig, "from_config", classmethod(lambda cls: config))

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    assert live_module.main(
        ["--bucle", "--pasos", "2"], clock=lambda: clock[0], sleep=sleep, client_factory=object
    ) == 0  # fmt: skip
    assert made == [("k", tmp_path / "velas_directo.json")]
    assert len(log) == 2 and isinstance(log[0], Fake) and log[1] == "cerrada"
