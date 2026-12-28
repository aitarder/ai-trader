"""S29: motor en tiempo real (calendario real de EE. UU., reparto de líneas, universo del día) y cortos en IBKR."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Direction, Instrument, StopKind
from core.market_calendar import UsMarketCalendar, us_early_closes, us_holidays
from data.config import load_data_config
from engine.live import LiveAsset, LiveConfig, market_open
from engine.realtime import RealtimeConfig, RealtimeUniverse, plan_lines
from engine.runner import EngineConfig
from execution.ibkr_client import ContractSpec, OrderAction, SecType
from scanner import DailyScanner
from tests.helpers_execution import BTC, SPY, T0, FakeIbkrClient, make_broker, verdict
from tests.helpers_scanner import FakeCandidates, FakeSymbols, cand
from tests.helpers_scanner import config as scanner_config

CAL = UsMarketCalendar()


def stock(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.STOCK)


@dataclass(frozen=True)
class FakePick:
    instrument: Instrument
    reason: str = "volumen alto"
    kind: str = "scan"


@dataclass
class FakeScanner:
    picks: list[FakePick]
    calls: list[datetime] = field(default_factory=list)

    def today(self, now: datetime) -> list[FakePick]:
        self.calls.append(now)
        return list(self.picks)


@dataclass
class RotatingScanner(FakeScanner):
    rotates: bool = True


# --- calendario


def test_festivos_de_nyse_2026_y_2027() -> None:
    assert us_holidays(2026) == {
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),  # Viernes Santo
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),  # el 4 cae en sábado: se cierra el viernes
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
    }
    assert date(2027, 12, 24) in us_holidays(2027)  # Navidad en sábado → viernes 24
    assert date(2027, 12, 31) not in us_holidays(2027)  # Año Nuevo 2028 en sábado: NYSE no cierra el 31
    assert date(2021, 6, 18) not in us_holidays(2021)  # Juneteenth solo desde 2022


def test_cierres_anticipados() -> None:
    assert us_early_closes(2026) == {date(2026, 11, 27), date(2026, 12, 24)}  # 3 de julio ya es festivo
    assert date(2025, 7, 3) in us_early_closes(2025)
    assert not CAL.is_early_close(date(2027, 12, 24))  # ese día es festivo, no medio día


def test_velas_de_1h_con_horario_de_verano_festivo_y_medio_dia() -> None:
    invierno = CAL.hour_bars(date(2026, 3, 6))  # NY = UTC-5
    verano = CAL.hour_bars(date(2026, 3, 9))  # tras el cambio de hora del 8 de marzo: UTC-4
    assert invierno[0][0] == datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
    assert verano[0][0] == datetime(2026, 3, 9, 13, 30, tzinfo=UTC)
    assert len(verano) == 7 and verano[-1][1] - verano[-1][0] == timedelta(minutes=30)
    assert CAL.hour_bars(date(2026, 4, 3)) == []  # Viernes Santo
    medio = CAL.hour_bars(date(2026, 11, 27))
    assert len(medio) == 4 and medio[-1][1] == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)  # 13:00 NY


def test_nunca_da_una_vela_a_medias() -> None:
    dentro = datetime(2026, 3, 9, 15, 0, tzinfo=UTC)  # 11:00 NY: la vela 10:30-11:30 está en curso
    _, close = CAL.last_closed_bar(dentro) or (None, None)
    assert close == datetime(2026, 3, 9, 14, 30, tzinfo=UTC)
    margen = CAL.last_closed_bar(datetime(2026, 3, 9, 14, 32, tzinfo=UTC), timedelta(minutes=5))
    # 14:30 + 5 min de margen aún no ha llegado: la última cerrada sigue siendo la del viernes (21:00 UTC, invierno)
    assert margen is not None and margen[1] == datetime(2026, 3, 6, 21, 0, tzinfo=UTC)
    lunes = CAL.last_closed_bar(datetime(2026, 4, 6, 13, 0, tzinfo=UTC))  # antes de abrir; viernes festivo
    assert lunes is not None and lunes[1] == datetime(2026, 4, 2, 20, 0, tzinfo=UTC)


def test_bucle_con_calendario_no_da_pasos_en_festivos_y_respeta_el_medio_dia() -> None:
    cfg = load_data_config()
    grace = timedelta(minutes=10)
    viernes_santo = datetime(2026, 4, 3, 15, tzinfo=UTC)
    assert market_open(viernes_santo, [SPY], cfg, grace=grace)  # sin calendario: cuenta como sesión
    assert not market_open(viernes_santo, [SPY], cfg, grace=grace, calendar=CAL)
    tarde = datetime(2026, 11, 27, 20, 30, tzinfo=UTC)  # 15:30 NY de un medio día: ya cerró a las 13:00
    assert not market_open(tarde, [SPY], cfg, grace=grace, calendar=CAL)
    assert market_open(datetime(2026, 11, 27, 18, 5, tzinfo=UTC), [SPY], cfg, grace=grace, calendar=CAL)
    assert market_open(viernes_santo, [SPY, BTC], cfg, grace=grace, calendar=CAL)  # cripto: siempre


def test_con_velas_diarias_hay_un_paso_al_cierre_normal_de_un_medio_dia() -> None:
    cfg = load_data_config()
    grace = timedelta(minutes=10)

    def steps(at: datetime, *, daily: bool = True) -> bool:
        return market_open(at, [SPY], cfg, grace=grace, calendar=CAL, daily=daily)

    ready = datetime(2026, 11, 27, 21, 0, tzinfo=UTC) + cfg.delay_for(SPY.asset_class)  # 16:00 NY + retraso
    assert steps(ready), "la vela diaria se fecha a las 16:00 aunque la bolsa cierre a las 13:00"
    assert not steps(ready, daily=False), "sin velas diarias no hace falta ningún paso esa tarde"
    assert not steps(ready + timedelta(minutes=11)) and not steps(datetime(2026, 11, 27, 20, 30, tzinfo=UTC))
    assert not steps(datetime(2026, 11, 26, 21, 30, tzinfo=UTC)), "Acción de Gracias: cerrado"


# --- reparto de líneas


def test_prioridad_posiciones_fijos_escaner_y_tope_de_lineas() -> None:
    fixed = [(SPY, "yahoo:1h"), (BTC, "ccxt:kraken:1h")]
    picks = [FakePick(stock(s)) for s in ("NVDA", "AMD", "TSLA", "META")]
    plan = plan_lines(fixed=fixed, held=[stock("XOM")], picks=picks, max_lines=4, scanner_source="ibkr:1h")
    assert [a.instrument.symbol for a in plan.assets] == ["XOM", "SPY", "BTC/USD", "NVDA", "AMD"]
    assert plan.lines_used == 4  # BTC no gasta línea
    assert len(plan.left_out) == 2 and "TSLA" in plan.left_out[0]
    assert plan.assets[0].source == "ibkr:1h" and plan.assets[1].source == "yahoo:1h"


def test_posiciones_abiertas_entran_aunque_no_haya_lineas() -> None:
    held = [stock(s) for s in ("A", "B", "C")]
    plan = plan_lines(fixed=[(SPY, "yahoo:1h")], held=held, picks=[], max_lines=2, scanner_source="ibkr:1h")
    assert {a.instrument.symbol for a in plan.assets} == {"A", "B", "C"}
    assert plan.warnings and "SPY" in plan.left_out[0]


def test_sin_repetidos_si_el_escaner_trae_un_fijo() -> None:
    plan = plan_lines(fixed=[(SPY, "yahoo:1h")], held=[], picks=[FakePick(SPY)], max_lines=10, scanner_source="x")
    assert [a.why for a in plan.assets] == ["universo fijo"]


def test_el_escaner_no_mete_simbolos_ajenos_ibkr_ignorar(tmp_path: Path) -> None:
    """NVDA en IBKR_IGNORAR: el broker no lo admitiría y el universo del día entero se rechazaría."""
    picks = [FakePick(stock("NVDA")), FakePick(stock("AAPL"))]
    plan = plan_lines(fixed=[], held=[], picks=picks, max_lines=10, scanner_source="x", ignore=frozenset({"NVDA"}))
    assert [a.instrument.symbol for a in plan.assets] == ["AAPL"]
    assert plan.left_out == ("NVDA (escáner): ajeno al sistema (IBKR_IGNORAR)",)
    rt = RealtimeUniverse(
        RealtimeConfig(enabled=True, record_path=tmp_path / "u.json"), [], FakeScanner(picks), ignore=["nvda"]
    )
    assert [i.symbol for i in rt.assets(datetime(2026, 3, 9, 14, tzinfo=UTC), []).instruments] == ["AAPL"]


def test_sin_repetidos_aunque_el_escaner_traiga_la_bolsa() -> None:
    """En la Surface salían SPY, XLE... dos veces (fijo sin bolsa y escáner con ARCA): XLE se decidía dos veces."""
    spy_arca = Instrument("SPY", AssetClass.ETF, "USD", "ARCA")
    plan = plan_lines(fixed=[(SPY, "yahoo:1h")], held=[], picks=[FakePick(spy_arca)], max_lines=10, scanner_source="x")
    assert [a.why for a in plan.assets] == ["universo fijo"] and plan.lines_used == 1


# --- universo del día


def test_universo_del_dia_se_pide_una_vez_por_sesion_y_se_registra(tmp_path: Path) -> None:
    scanner = FakeScanner([FakePick(stock("NVDA"))])
    rt = RealtimeUniverse(RealtimeConfig(enabled=True, record_path=tmp_path / "u.json"), [(SPY, "yahoo:1h")], scanner)
    lunes = datetime(2026, 3, 9, 14, tzinfo=UTC)
    first = rt.assets(lunes, [])
    assert rt.assets(lunes + timedelta(hours=2), []) is first and len(scanner.calls) == 1
    rt.assets(lunes + timedelta(hours=3), [stock("XOM")])  # posición nueva fuera de la lista: se rehace
    assert len(scanner.calls) == 2
    rt.assets(lunes + timedelta(days=1), [])
    assert len(scanner.calls) == 3
    record = json.loads((tmp_path / "u.json").read_text(encoding="utf-8"))
    assert record["session"] == "2026-03-10" and record["assets"][1]["why"].startswith("escáner")


def test_un_escaner_que_falla_deja_el_universo_fijo(tmp_path: Path) -> None:
    class Broken:
        def today(self, now: datetime) -> list[FakePick]:
            raise RuntimeError("IBKR caído")

    rt = RealtimeUniverse(RealtimeConfig(record_path=tmp_path / "u.json"), [(SPY, "yahoo:1h")], Broken())
    plan = rt.assets(datetime(2026, 3, 9, 14, tzinfo=UTC), [])
    assert plan.instruments == (SPY,) and "IBKR caído" in plan.warnings[0]


def test_config_realtime_apagada_por_defecto_y_validada() -> None:
    assert LiveConfig.from_config().realtime.enabled is False
    assert RealtimeConfig.from_dict({"enabled": True, "max_lines": 50}).max_lines == 50
    with pytest.raises(ValueError):
        RealtimeConfig.from_dict({"max_lines": 0})
    with pytest.raises(ValueError):
        RealtimeConfig.from_dict({"enabled": "si"})


@pytest.mark.parametrize("rotate", [False, True])
@pytest.mark.parametrize("unreadable", [False, True])
def test_bucle_cambia_el_universo_al_empezar_la_sesion_y_al_rotar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rotate: bool, unreadable: bool
) -> None:
    """``unreadable``: con el libro de posiciones abierto por otro programa no se cambia de universo (antes se daba por
    vacío y una posición abierta podía quedarse fuera, sin velas ni stops)."""
    import engine.live as live

    @dataclass
    class StubBroker:
        def disconnect(self) -> None:
            pass

    @dataclass
    class StubSession:
        universe: tuple[Instrument, ...]
        broker: StubBroker = field(default_factory=StubBroker)

        def has_commands(self) -> bool:
            return False

        def continue_from(self, previous: StubSession) -> None:
            pass

        def run_once(self, now: datetime) -> object:
            raise RuntimeError("sin IBKR en el test")

    built: list[tuple[Instrument, ...]] = []

    def fake_build(**kw: object) -> StubSession:
        cfg = kw["config"]
        assert isinstance(cfg, LiveConfig)
        built.append(cfg.universe)
        return StubSession(cfg.universe)

    scanner = RotatingScanner([FakePick(stock("NVDA"))], rotates=rotate)
    clock_now = [datetime(2026, 3, 9, 14, 0, tzinfo=UTC)]

    def sleep(seconds: float) -> None:
        clock_now[0] += timedelta(seconds=seconds)
        scanner.picks = [FakePick(stock("AMD"))]

    cfg = LiveConfig(
        assets=(LiveAsset(SPY, "falsa"),),
        lock_path=tmp_path / "live.lock",
        realtime=RealtimeConfig(enabled=True, record_path=tmp_path / "u.json"),
    )
    monkeypatch.setattr(live, "build_session", fake_build)
    monkeypatch.setattr(live, "_load_actions", lambda *a: None)
    monkeypatch.setattr(live, "auto_retrain", lambda *a: None)
    monkeypatch.setattr(live, "check_store_timeframes", lambda *a: None)
    asked: list[int] = []

    def held(settings: object) -> list[Instrument]:
        asked.append(1)
        if unreadable and len(asked) > 1:
            raise PermissionError(13, "Acceso denegado")
        return []

    monkeypatch.setattr(live, "held_instruments", held)
    monkeypatch.setattr(
        EngineConfig, "from_config", classmethod(lambda cls: EngineConfig(journal_path=tmp_path / "j.jsonl"))
    )
    monkeypatch.setattr(live.LiveConfig, "from_config", classmethod(lambda cls: cfg))
    code = live.main(
        ["--bucle", "--pasos", "12"],
        clock=lambda: clock_now[0],
        sleep=sleep,
        client_factory=object,
        scanner_factory=lambda client: scanner,
    )
    assert code == 0
    # arranca ya con la lista del día; sin rotación no se reconstruye y con ella, una sola vez
    assert built == [(SPY, stock("NVDA")), (SPY, stock("AMD"))][: 2 if rotate and not unreadable else 1]
    assert len(asked) >= 12


def test_la_rotacion_cambia_el_universo_solo_en_sesion_y_sin_ordenes_en_curso(tmp_path: Path) -> None:
    scanner = RotatingScanner([FakePick(stock("NVDA"))])
    rt = RealtimeUniverse(RealtimeConfig(enabled=True, record_path=tmp_path / "u.json"), [(SPY, "yahoo:1h")], scanner)
    before = datetime(2026, 3, 9, 12, tzinfo=UTC)  # 8:00 en Nueva York
    first = rt.assets(before, [])
    scanner.picks = [FakePick(stock("AMD"))]
    assert rt.assets(before + timedelta(hours=1), []) is first and len(scanner.calls) == 1  # aún sin abrir
    noon = datetime(2026, 3, 9, 16, tzinfo=UTC)
    assert rt.assets(noon, [], busy=True) is first  # hay una orden en curso: se deja para después
    changed = rt.assets(noon + timedelta(minutes=5), [])
    assert changed.instruments == (SPY, stock("AMD"))
    asked = len(scanner.calls)
    assert rt.assets(noon + timedelta(minutes=10), []) is changed and len(scanner.calls) == asked  # no en cada paso
    assert rt.assets(noon + timedelta(minutes=40), []) is changed and len(scanner.calls) == asked + 1  # sin cambios
    scanner.picks = []
    assert rt.assets(noon + timedelta(minutes=80), []) is changed  # escáner sin lista: sigue la que había
    scanner.picks = [FakePick(stock("TSLA"))]
    assert rt.assets(datetime(2026, 3, 9, 19, 30, tzinfo=UTC), []) is changed  # última media hora: ya no


def test_la_rotacion_no_suelta_una_posicion_abierta(tmp_path: Path) -> None:
    scanner = RotatingScanner([FakePick(stock("NVDA"))])
    rt = RealtimeUniverse(RealtimeConfig(enabled=True, record_path=tmp_path / "u.json"), [(SPY, "yahoo:1h")], scanner)
    noon = datetime(2026, 3, 9, 16, tzinfo=UTC)
    rt.assets(noon, [])
    scanner.picks = [FakePick(stock("AMD"))]
    plan = rt.assets(noon + timedelta(hours=1), [stock("NVDA")])
    assert set(plan.instruments) == {SPY, stock("NVDA"), stock("AMD")}


def _universe(tmp_path: Path, scanner: FakeScanner | DailyScanner) -> RealtimeUniverse:
    config = RealtimeConfig(enabled=True, record_path=tmp_path / "u.json")
    return RealtimeUniverse(config, [(SPY, "yahoo:1h")], scanner)


def _recorded(tmp_path: Path) -> list[str]:
    return list(json.loads((tmp_path / "u.json").read_text(encoding="utf-8"))["warnings"])


MIDNIGHT = datetime(2026, 3, 9, 4, 5, tzinfo=UTC)  # lunes, 0:05 en Nueva York: el primer paso del día


def test_sin_la_lista_de_hoy_se_vuelve_a_pedir_y_se_dice(tmp_path: Path) -> None:
    """Un corte al pedir la lista a medianoche dejaba la de otro día hasta la apertura (o todo el día, sin rotación)."""
    scanner = FakeScanner([FakePick(stock("NVDA"), kind="stale")])
    rt = _universe(tmp_path, scanner)
    old = rt.assets(MIDNIGHT, [])
    assert old.instruments == (SPY, stock("NVDA"))
    assert "otro día" in _recorded(tmp_path)[0]
    assert rt.assets(MIDNIGHT + timedelta(minutes=5), []) is old and len(scanner.calls) == 1  # no en cada paso
    assert rt.assets(MIDNIGHT + timedelta(minutes=30), [], busy=True) is old and len(scanner.calls) == 1
    scanner.picks = [FakePick(stock("AMD"))]
    assert rt.assets(MIDNIGHT + timedelta(minutes=35), []).instruments == (SPY, stock("AMD"))
    assert _recorded(tmp_path) == []
    rt.assets(MIDNIGHT + timedelta(hours=12), [])  # con la de hoy ya no se pide más
    assert len(scanner.calls) == 2


def test_si_la_lista_de_hoy_sale_igual_que_la_de_ayer_se_quita_el_aviso(tmp_path: Path) -> None:
    scanner = FakeScanner([FakePick(stock("NVDA"), kind="stale")])
    rt = _universe(tmp_path, scanner)
    rt.assets(MIDNIGHT, [])
    scanner.picks = [FakePick(stock("NVDA"))]
    rt.assets(MIDNIGHT + timedelta(minutes=30), [])
    assert _recorded(tmp_path) == []


def test_sin_ninguna_lista_solo_operan_los_fijos_y_se_vuelve_a_pedir(tmp_path: Path) -> None:
    held = FakePick(stock("XOM"), kind="held")  # lo que ya está abierto no es la lista de hoy
    scanner = FakeScanner([held])
    rt = _universe(tmp_path, scanner)
    assert rt.assets(MIDNIGHT, [stock("XOM")]).instruments == (stock("XOM"), SPY)
    assert len(_recorded(tmp_path)) == 1
    scanner.picks = [held, FakePick(stock("AMD"))]
    assert stock("AMD") in rt.assets(MIDNIGHT + timedelta(minutes=30), [stock("XOM")]).instruments


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 3, 9, 19, 30, tzinfo=UTC),  # última media hora de la sesión
        datetime(2026, 3, 9, 21, 0, tzinfo=UTC),  # ya ha cerrado
        datetime(2026, 3, 7, 16, 0, tzinfo=UTC),  # sábado
    ],
)
def test_la_lista_que_ya_no_sirve_no_se_vuelve_a_pedir(tmp_path: Path, now: datetime) -> None:
    scanner = FakeScanner([FakePick(stock("NVDA"), kind="stale")])
    rt = _universe(tmp_path, scanner)
    rt.assets(now, [])
    rt.assets(now + timedelta(minutes=35), [])
    assert len(scanner.calls) == 1


def test_un_corte_de_yahoo_a_medianoche_con_el_escaner_de_verdad(tmp_path: Path) -> None:
    source = FakeCandidates([cand("A"), cand("B")])
    scanner = DailyScanner(scanner_config(tmp_path), [("fake", FakeSymbols(["A", "B"]))], source)
    rt = _universe(tmp_path, scanner)
    midnight = datetime(2026, 12, 14, 5, 5, tzinfo=UTC)
    assert rt.assets(midnight, []).instruments == (SPY, stock("A"), stock("B"))
    source.fail = True
    tomorrow = midnight + timedelta(days=1)
    rt.assets(tomorrow, [])
    assert len(_recorded(tmp_path)) == 1
    source.fail, source.cands = False, [cand("B"), cand("A", price=1.0)]  # A ya no pasa el filtro
    assert rt.assets(tomorrow + timedelta(minutes=30), []).instruments == (SPY, stock("B"))
    assert _recorded(tmp_path) == []


def test_ibkr_ignorar_llega_al_escaner(tmp_path: Path) -> None:
    source = FakeCandidates([cand("NVDA", momentum=0.9), cand("A", momentum=0.5)])
    scanner = DailyScanner(scanner_config(tmp_path, max_picks=1), [("fake", FakeSymbols(["NVDA", "A"]))], source)
    rt = RealtimeUniverse(
        RealtimeConfig(enabled=True, record_path=tmp_path / "u.json"), [(SPY, "yahoo:1h")], scanner, ignore=("NVDA",)
    )
    assert rt.assets(datetime(2026, 12, 14, 5, 5, tzinfo=UTC), []).instruments == (SPY, stock("A"))


# --- cortos en IBKR


SPY_C = ContractSpec(SecType.STOCK, "SPY", "USD", "SMART")


def test_corto_con_trailing_y_stop_redondeado_hacia_abajo() -> None:
    broker, client = make_broker(protective_stops=True)
    client.ticks[SPY_C.key] = 0.05
    broker.submit(verdict(SPY, Direction.SHORT, 10, stop_distance=0.05, stop_kind=StopKind.FIXED), T0)
    client.execute(client.last_ref(), price=100.03)  # 105,0315 → 105,00 (corto: hacia abajo, nunca más holgado)
    broker.fills(T0 + timedelta(minutes=5))
    stop = client.placed[-1]
    assert stop.action is OrderAction.BUY and stop.stop_price == pytest.approx(105.0)

    broker2, client2 = make_broker(protective_stops=True)
    broker2.submit(verdict(SPY, Direction.SHORT, 10, stop_distance=0.03, stop_kind=StopKind.TRAILING), T0)
    client2.execute(client2.last_ref(), price=100.0)
    broker2.fills(T0 + timedelta(minutes=5))
    assert (client2.placed[-1].order_type, client2.placed[-1].action) == ("TRAIL", OrderAction.BUY)


def test_corto_en_cripto_no_llega_a_ibkr() -> None:
    client = FakeIbkrClient(prices={"CRYPTO:BTC:USD:PAXOS": 50_000.0})
    broker, _ = make_broker(client)
    broker.submit(verdict(BTC, Direction.SHORT, 0.01), T0)
    assert client.placed == []
