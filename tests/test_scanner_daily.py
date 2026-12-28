"""Escáner diario (C25), sin red: liquidez, puntuación, tope de líneas, point-in-time, estado y rotación."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Instrument, LookAheadError
from scanner import DailyScanner, ScannerConfig, ScannerError, ScannerPick, ScannerSource, run_scan, score_candidates
from scanner.model import PICK_HELD, PICK_ROTATION, PICK_STALE
from scanner.providers import ConfigSymbols, candidate_from_rows
from tests.helpers_scanner import NOW, PREV_CLOSE, FakeCandidates, FakeSymbols, cand, config, inst


def test_ejemplo_de_config_es_valido_y_deja_sitio_en_las_100_lineas() -> None:
    from scanner import load_scanner_config

    cfg = load_scanner_config()
    assert cfg.cap == 90 and cfg.cap + cfg.reserved_lines <= cfg.max_lines
    assert not cfg.enabled and not cfg.rotation_enabled
    assert len(cfg.stocks) + len(cfg.etfs) >= 100


def test_config_rechaza_pasarse_de_las_lineas() -> None:
    with pytest.raises(ScannerError, match="max_lines"):
        ScannerConfig.from_dict({"max_picks": 95, "max_lines": 100, "reserved_lines": 10})
    with pytest.raises(ScannerError):
        ScannerConfig.from_dict({"weights": {"momentum": 1, "volatility": 0, "gap": 0, "oops": 1}})


def test_liquidez_descarta_y_cuenta_motivos(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    cands = [
        cand("OK"),
        cand("BARATA", price=2.0),
        cand("POCO", avg_dollar_volume=1e6),
        cand("ANCHO", spread_pct=0.02),
    ]
    res = run_scan([c.instrument for c in cands], FakeCandidates(cands), cfg, NOW)
    assert [p.instrument.symbol for p in res.picks] == ["OK"]
    assert res.rejected == {"precio_minimo": 1, "volumen_dolares": 1, "spread": 1}
    assert res.reviewed == 4


def test_un_valor_que_dejo_de_cotizar_no_entra_en_la_lista(tmp_path: Path) -> None:
    cands = [cand("VIVO"), cand("COMPRADO", as_of=PREV_CLOSE - timedelta(days=14), gap_pct=0.4, volume_ratio=9.0)]
    res = run_scan([c.instrument for c in cands], FakeCandidates(cands), config(tmp_path), NOW)
    assert [p.instrument.symbol for p in res.picks] == ["VIVO"] and res.rejected == {"sin_cotizar": 1}


def test_puntuacion_premia_oportunidad_y_vol_util(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    cands = [
        cand("QUIETO", momentum=0.0, gap_pct=0.0, volume_ratio=0.8, atr_pct=0.002),
        cand("CALIENTE", momentum=0.20, gap_pct=0.05, volume_ratio=3.0, atr_pct=0.03),
        cand("CAE", momentum=-0.25, gap_pct=-0.04, volume_ratio=2.0, atr_pct=0.03),  # los cortos también cuentan
    ]
    picks = score_candidates(cands, cfg)
    assert [p.instrument.symbol for p in picks][:2] == ["CALIENTE", "CAE"]
    assert picks[-1].instrument.symbol == "QUIETO"
    assert picks[0].rank == 1 and all(0.0 <= p.score <= 1.0 for p in picks)
    assert "momentum" in picks[0].reason and "hueco" in picks[0].reason


def test_nunca_pasa_del_tope_de_lineas(tmp_path: Path) -> None:
    cfg = config(tmp_path, max_picks=3)
    cands = [cand(f"S{i}", momentum=i / 100) for i in range(10)]
    res = run_scan([c.instrument for c in cands], FakeCandidates(cands), cfg, NOW)
    assert len(res.picks) == 3 == cfg.cap


def test_datos_del_futuro_dan_lookahead(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    bad = cand("FUT", as_of=NOW + timedelta(hours=1))
    with pytest.raises(LookAheadError):
        run_scan([bad.instrument], FakeCandidates([bad]), cfg, NOW)


def _rows(days: int, last_day: date) -> list[tuple[date, float, float, float, float, float]]:
    rows = []
    for k in range(days):
        d = last_day - timedelta(days=days - 1 - k)
        px = 100.0 + k
        rows.append((d, px, px * 1.01, px * 0.99, px, 1_000_000.0))
    return rows


def test_candidato_desde_velas_ignora_la_sesion_de_hoy(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    today = NOW.date()  # 2026-12-14 en Nueva York
    rows = _rows(40, today)  # la última fila es la de HOY: no se puede usar
    c = candidate_from_rows(inst("X"), rows, NOW, cfg)
    assert c is not None
    assert c.as_of <= NOW
    assert c.price == pytest.approx(100.0 + 38)  # la de ayer, no la de hoy (139)
    assert candidate_from_rows(inst("X"), _rows(10, today - timedelta(days=1)), NOW, cfg) is None  # poca historia


def test_estado_json_con_motivo_y_reinicio(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    cands = [cand("A", momentum=0.1), cand("B", momentum=0.05), cand("C")]
    src = FakeCandidates(cands)
    scanner: ScannerSource = DailyScanner(cfg, [("fake", FakeSymbols(["A", "B", "C"]))], src)
    first = scanner.today(NOW)
    saved = json.loads(cfg.state_path.read_text(encoding="utf-8"))
    assert saved["session"] == "2026-12-14" and saved["source"] == "fake" and saved["reviewed"] == 3
    assert [p["symbol"] for p in saved["picks"]] == [p.instrument.symbol for p in first]
    assert all(p["reason"] and p["factors"] for p in saved["picks"])
    assert len(cfg.log_path.read_text(encoding="utf-8").splitlines()) == 1
    # un motor nuevo el mismo día lee el estado: no vuelve a escanear
    again = DailyScanner(cfg, [("fake", FakeSymbols(["A"]))], src).today(NOW + timedelta(hours=1))
    assert [p.instrument.symbol for p in again] == [p.instrument.symbol for p in first]
    assert src.calls == 1


def test_ibkr_caido_usa_la_lista_de_respaldo_y_sin_nada_devuelve_vacio(tmp_path: Path) -> None:
    cfg = config(tmp_path, fallback={"stocks": ["A", "B"], "etfs": []})
    src = FakeCandidates([cand("A"), cand("B")])
    sc = DailyScanner(cfg, [("ibkr", FakeSymbols([], fail=True)), ("lista", ConfigSymbols(cfg))], src)
    res = sc.today(NOW)
    assert {p.instrument.symbol for p in res} == {"A", "B"}
    assert json.loads(cfg.state_path.read_text(encoding="utf-8"))["source"] == "lista"
    # todo caído y sin estado previo: lista vacía, sin excepción
    cfg2 = config(tmp_path / "otro", fallback={"stocks": [], "etfs": []})
    assert DailyScanner(cfg2, [("ibkr", FakeSymbols([], fail=True))], src).today(NOW) == []


def test_datos_caidos_devuelve_la_lista_anterior_marcada_stale(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    src = FakeCandidates([cand("A"), cand("B")])
    sc = DailyScanner(cfg, [("fake", FakeSymbols(["A", "B"]))], src)
    sc.today(NOW)
    src.fail = True
    nxt = sc.today(NOW + timedelta(days=1))
    assert {p.instrument.symbol for p in nxt} == {"A", "B"}
    assert all(p.kind == PICK_STALE for p in nxt)


def test_posiciones_abiertas_se_mantienen_en_la_lista(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    src = FakeCandidates([cand("A"), cand("B")])
    sc = DailyScanner(cfg, [("fake", FakeSymbols(["A", "B"]))], src, held_symbols=lambda: {"ZZZ"})
    res = sc.today(NOW)
    held = [p for p in res if p.kind == PICK_HELD]
    assert [p.instrument.symbol for p in held] == ["ZZZ"]


def test_rotacion_cambia_flojos_por_mejores_sin_pasar_del_tope_ni_soltar_posiciones(tmp_path: Path) -> None:
    cfg = config(tmp_path, max_picks=3, rotation={"enabled": True, "every_hours": 3, "max_swaps": 1, "margin": 0.1})
    morning = [
        cand("A", momentum=0.2, volume_ratio=2.0),
        cand("B", momentum=0.1, volume_ratio=1.5),
        cand("C", momentum=0.05),
    ]
    src = FakeCandidates(morning + [cand("N", momentum=0.0)])
    sc = DailyScanner(cfg, [("fake", FakeSymbols(["A", "B", "C", "N"]))], src, held_symbols=lambda: {"C"})
    first = sc.today(NOW)
    assert len(first) == 3
    # a mediodía N se dispara; C es la más floja pero tiene posición: sale B (la siguiente más floja)
    src.cands = [
        cand("A", momentum=0.2, volume_ratio=2.0),
        cand("B", momentum=0.01, volume_ratio=0.5),
        cand("C", momentum=0.0, volume_ratio=0.5),
        cand("N", momentum=0.5, volume_ratio=4.0, gap_pct=0.08),
    ]
    assert [p.instrument.symbol for p in sc.today(NOW + timedelta(hours=1))] == [
        p.instrument.symbol for p in first
    ]  # aún no toca rotar: la lista no cambia
    later = sc.today(NOW + timedelta(hours=4))
    symbols = {p.instrument.symbol for p in later}
    assert "N" in symbols and "C" in symbols and len([p for p in later if p.kind != PICK_HELD]) <= 3
    assert any(p.kind == PICK_ROTATION and "rotación" in p.reason for p in later)
    last = json.loads(cfg.log_path.read_text(encoding="utf-8").splitlines()[-1])
    assert last["event"] == "rotation" and last["swaps"]


@pytest.mark.parametrize(
    ("day", "rotates"),
    [(date(2026, 12, 23), True), (date(2026, 12, 24), False), (date(2026, 12, 25), False), (date(2026, 12, 26), False)],
)
def test_solo_se_rota_con_la_bolsa_abierta(tmp_path: Path, day: date, rotates: bool) -> None:
    """A las 13:30 de Nueva York: el 24-12 ya ha cerrado y el 25 es festivo. Descargaba toda la lista para nada."""
    morning = datetime(day.year, day.month, day.day, 13, 0, tzinfo=UTC)
    cands = [cand(name, as_of=morning - timedelta(hours=16)) for name in ("A", "B")]
    today = FakeCandidates(cands)
    cfg = config(tmp_path, rotation={"enabled": True, "every_hours": 3})
    sc = DailyScanner(cfg, [("fake", FakeSymbols(["A", "B"]))], FakeCandidates(cands), rotation_candidates=today)
    sc.today(morning)
    sc.today(morning + timedelta(hours=5, minutes=30))
    assert today.calls == int(rotates)


def test_sin_rotacion_la_lista_no_cambia_en_el_dia(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    src = FakeCandidates([cand("A"), cand("B")])
    sc = DailyScanner(cfg, [("fake", FakeSymbols(["A", "B"]))], src)
    first = sc.today(NOW)
    assert [p.instrument.symbol for p in sc.today(NOW + timedelta(hours=6))] == [p.instrument.symbol for p in first]
    assert src.calls == 1


def test_pick_json_ida_y_vuelta() -> None:
    p = ScannerPick(Instrument("SPY", AssetClass.ETF, "USD", "ARCA"), 0.7, "motivo", "scan", 2, {"gap": 0.1})
    assert ScannerPick.from_json(p.to_json()) == replace(p, score=0.7, factors={"gap": 0.1})
    assert datetime.now(UTC).tzinfo is not None


def test_candidato_intradia_usa_la_sesion_de_hoy_y_medias_cerradas(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    now = NOW + timedelta(hours=4)  # 11:00 en Nueva York
    rows = _rows(40, now.date())
    closed = candidate_from_rows(inst("X"), rows, now, cfg)
    live = candidate_from_rows(inst("X"), rows, now, cfg, intraday=True)
    assert closed is not None and live is not None
    assert live.price == rows[-1][4] and live.as_of == now
    assert live.gap_pct == pytest.approx(rows[-1][1] / rows[-2][4] - 1)
    assert live.avg_dollar_volume == closed.avg_dollar_volume and live.atr_pct == closed.atr_pct
    assert live.momentum == pytest.approx(rows[-1][4] / rows[-1 - cfg.momentum_days][4] - 1)
    assert candidate_from_rows(inst("X"), rows[:-1], now, cfg, intraday=True) is None  # hoy no ha cotizado


def _rotating(tmp_path: Path) -> tuple[ScannerConfig, FakeCandidates, FakeCandidates, DailyScanner]:
    cfg = config(tmp_path, max_picks=2, rotation={"enabled": True, "every_hours": 3, "max_swaps": 1, "margin": 0.1})
    morning = FakeCandidates([cand("A", momentum=0.2), cand("B", momentum=0.1), cand("N")])
    today = FakeCandidates([cand("A", momentum=0.2), cand("B"), cand("N", momentum=0.5, volume_ratio=4.0)])
    source = [("fake", FakeSymbols(["A", "B", "N"]))]
    return cfg, morning, today, DailyScanner(cfg, source, morning, rotation_candidates=today)


def test_la_rotacion_usa_los_datos_de_hoy_y_solo_en_horas_de_bolsa(tmp_path: Path) -> None:
    _, morning, today, sc = _rotating(tmp_path)
    assert sc.rotates
    assert {p.instrument.symbol for p in sc.today(NOW - timedelta(hours=5))} == {"A", "B"}
    sc.today(NOW)  # han pasado 5 h, pero la bolsa no ha abierto
    assert today.calls == 0
    assert {p.instrument.symbol for p in sc.today(NOW + timedelta(hours=4))} == {"A", "N"}
    assert morning.calls == 1 and today.calls == 1


def test_una_rotacion_fallida_deja_la_lista_y_no_se_repite_en_cada_paso(tmp_path: Path) -> None:
    _, _, today, sc = _rotating(tmp_path)
    sc.today(NOW)
    today.fail = True
    for minutes in (0, 5, 10):
        assert {p.instrument.symbol for p in sc.today(NOW + timedelta(hours=4, minutes=minutes))} == {"A", "B"}
    assert today.calls == 1


def test_descarga_a_medias_no_rota(tmp_path: Path) -> None:
    _, _, today, sc = _rotating(tmp_path)
    sc.today(NOW)
    today.cands = today.cands[-1:]  # Yahoo solo contesta por N: A y B no son flojos, faltan sus datos
    assert {p.instrument.symbol for p in sc.today(NOW + timedelta(hours=4))} == {"A", "B"}


def test_si_falla_la_rotacion_la_lista_sigue_siendo_la_de_hoy(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _, _, today, sc = _rotating(tmp_path)
    sc.today(NOW)
    today.fail = True
    assert all(p.kind != PICK_STALE for p in sc.today(NOW + timedelta(hours=4)))
    assert "Yahoo caído" in caplog.text  # antes no se decía en ningún sitio por qué no se renovaba


def test_una_descarga_a_medias_no_se_queda_como_lista_del_dia(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Yahoo corta tras muchas peticiones: con 1 de 5 valores, la lista del día era ese valor hasta mañana."""
    cfg = config(tmp_path)
    names = ["A", "B", "C", "D", "E"]
    src = FakeCandidates([cand(s, momentum=k / 10) for k, s in enumerate(names)])
    sc = DailyScanner(cfg, [("fake", FakeSymbols(names))], src)
    monday = {p.instrument.symbol for p in sc.today(NOW)}
    complete, src.cands = src.cands, src.cands[:1]
    cut = sc.today(NOW + timedelta(days=1))
    assert {p.instrument.symbol for p in cut} == monday and all(p.kind == PICK_STALE for p in cut)
    assert "solo 1 valores" in caplog.text and "2026-12-14" in caplog.text
    src.cands = complete
    again = sc.today(NOW + timedelta(days=1, minutes=30))
    assert {p.instrument.symbol for p in again} == monday and all(p.kind != PICK_STALE for p in again)


def test_una_lista_con_muchos_simbolos_sin_datos_se_sigue_renovando(tmp_path: Path) -> None:
    names = [f"S{k}" for k in range(10)]
    src = FakeCandidates([cand("S0"), cand("S1")])  # los otros ocho nunca tienen datos: es lo normal en esta lista
    sc = DailyScanner(config(tmp_path), [("fake", FakeSymbols(names))], src)
    for day in range(3):
        assert all(p.kind != PICK_STALE for p in sc.today(NOW + timedelta(days=day)))
    assert src.calls == 3


def test_al_acortar_la_lista_de_la_config_el_escaneo_no_parece_a_medias(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    names = [f"S{k}" for k in range(9)]
    src = FakeCandidates([cand(s) for s in names])
    DailyScanner(cfg, [("fake", FakeSymbols(names))], src).today(NOW)
    short = DailyScanner(cfg, [("fake", FakeSymbols(names[:2]))], src).today(NOW + timedelta(days=1))
    assert {p.instrument.symbol for p in short} == {"S0", "S1"} and all(p.kind != PICK_STALE for p in short)


def test_un_simbolo_ignorado_no_gasta_puesto_en_la_lista(tmp_path: Path) -> None:
    """NVDA (``IBKR_IGNORAR``) era de los más fuertes: ocupaba uno de los 90 puestos y luego no se operaba."""
    cfg = config(tmp_path, max_picks=2)
    names = ["NVDA", "A", "B"]
    src = FakeCandidates([cand("NVDA", momentum=0.9), cand("A", momentum=0.5), cand("B", momentum=0.4)])
    before = DailyScanner(cfg, [("fake", FakeSymbols(names))], src)
    assert "NVDA" in {p.instrument.symbol for p in before.today(NOW)}
    sc = DailyScanner(cfg, [("fake", FakeSymbols(names))], src)  # al actualizar la app, con la lista de hoy guardada
    sc.exclude(["nvda"])
    assert "NVDA" not in {p.instrument.symbol for p in sc.today(NOW)}
    assert {p.instrument.symbol for p in sc.today(NOW + timedelta(days=1))} == {"A", "B"}


def test_la_rotacion_tampoco_mete_un_simbolo_ignorado(tmp_path: Path) -> None:
    _, _, today, sc = _rotating(tmp_path)
    sc.exclude(["N"])
    sc.today(NOW)
    assert "N" not in {p.instrument.symbol for p in sc.today(NOW + timedelta(hours=4))}
