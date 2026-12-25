"""Competición de bots simulados: velas propias, reanudar sin perder nada, splits, listas del día y clasificación."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.config import load_config
from core.contracts import Instrument
from engine import competition as comp
from engine.competition import (
    Checkpoint,
    CompetitionConfig,
    CompetitionError,
    PaperParts,
    PriceBook,
    capture_list,
    day_list,
    last_complete_session,
    market_closed,
    paper_equity,
    pending_days,
    run_pending,
    write_scoreboard,
)
from engine.journal import read_journal
from engine.paper_twin import PaperTwinError, TwinProfile
from tests.helpers_competition import CALENDAR, CONFIG, SYMBOLS, FakeMarket, night, write_record

DAYS = [d for n in range(12) if CALENDAR.is_trading_day(d := date(2026, 12, 7) + timedelta(n))]  # 7 → 18 dic
PROFILES = (
    TwinProfile("actual", label="El de hoy"),
    TwinProfile("diario", label="Un día", frames=("1d",)),
    TwinProfile("compras", label="Solo compras", frames=("1h",), allow_short=False),
)


def config(tmp: Path, profiles: tuple[TwinProfile, ...] = PROFILES) -> CompetitionConfig:
    return CompetitionConfig(True, 10_000.0, tmp / "velas", profiles)


def book(tmp: Path, market: FakeMarket, now: datetime) -> PriceBook:
    return PriceBook(
        tmp / "velas",
        CONFIG,
        source_factory=market.factory(now),  # type: ignore[arg-type]
        splits_of=lambda symbol: market.splits.get(symbol, []),
    )


def run(tmp: Path, market: FakeMarket, day: date, cfg: CompetitionConfig | None = None, **kw: Any) -> int:
    now = night(day)
    return run_pending(cfg or config(tmp), book(tmp, market, now), PaperParts(), now, root=tmp / "paper", **kw)


def lists(tmp: Path, days: list[date]) -> None:
    for day in days:
        write_record(tmp / "realtime.json", day)
        assert capture_list(tmp / "realtime.json", tmp / "paper") == day


@pytest.fixture(scope="module")
def market() -> FakeMarket:
    return FakeMarket()


@pytest.fixture(scope="module")
def nightly(tmp_path_factory: pytest.TempPathFactory, market: FakeMarket) -> Path:
    """Dos semanas simuladas noche a noche, cada una en un «arranque» nuevo."""
    tmp = tmp_path_factory.mktemp("noches")
    lists(tmp, DAYS)
    for day in DAYS:
        assert run(tmp, market, day) == 1
    return tmp


def points(tmp: Path) -> dict[str, dict[str, Any]]:
    return {p.name: json.loads((tmp / "paper" / p.name / "punto.json").read_text("utf-8")) for p in PROFILES}


# ------------------------------------------------------------------------------------------------ carrera


def test_noche_a_noche_da_lo_mismo_que_todo_seguido(nightly: Path, tmp_path: Path, market: FakeMarket) -> None:
    lists(tmp_path, DAYS)
    assert run(tmp_path, market, DAYS[-1]) == len(DAYS)
    one, many = points(tmp_path), points(nightly)
    assert any(p["broker"]["fills"] for p in one.values())  # si nadie opera, la prueba no prueba nada
    for name in one:
        for key in ("days", "broker", "frames"):
            assert one[name][key] == many[name][key], (name, key)


def test_perfiles_distintos_y_sin_cortos(nightly: Path) -> None:
    data = points(nightly)
    assert data["actual"]["days"] != data["diario"]["days"]
    fills = read_journal(nightly / "paper" / "compras" / "journal.jsonl").fills
    held: dict[Instrument, float] = {}
    for fill in fills:
        held[fill.instrument] = held.get(fill.instrument, 0.0) + fill.quantity
        assert held[fill.instrument] >= -1e-9


def test_un_dia_cortado_a_medias_se_repite_entero(nightly: Path, tmp_path: Path, market: FakeMarket) -> None:
    tmp = tmp_path / "copia"
    shutil.copytree(nightly, tmp)
    before = points(tmp)
    folder = tmp / "paper" / "actual"
    with (folder / "journal.jsonl").open("a", encoding="utf-8") as fh:
        fh.write('{"type": "a medias"')
    (folder / "engine_state.json").write_text("{}", encoding="utf-8")
    assert run(tmp, market, DAYS[-1]) == 0  # nada pendiente: no se toca
    monday = date(2026, 12, 21)
    assert run(tmp, market, monday) == 1  # sin lista del lunes vale la del viernes
    after = points(tmp)["actual"]
    assert after["days"][:-1] == before["actual"]["days"] and after["last_day"] == "2026-12-21"
    text = (folder / "journal.jsonl").read_text("utf-8")
    assert "a medias" not in text and all(json.loads(line) for line in text.splitlines())


def test_para_entre_perfiles_si_abre_la_bolsa(tmp_path: Path, market: FakeMarket) -> None:
    lists(tmp_path, DAYS[:1])
    answers = iter([True, False])
    assert run(tmp_path, market, DAYS[0], keep_going=lambda: next(answers)) == 0
    root = tmp_path / "paper"
    assert (root / "actual" / "punto.json").exists() and not (root / "diario" / "punto.json").exists()
    assert run(tmp_path, market, DAYS[0]) == 1  # el siguiente intento hace solo los que faltan
    assert [len(p["days"]) for p in points(tmp_path).values()] == [1, 1, 1]


def test_sin_velas_de_muchos_valores_no_se_simula(tmp_path: Path) -> None:
    market = FakeMarket()
    lists(tmp_path, DAYS[:1])
    market.down = set(SYMBOLS[:3])
    with pytest.raises(CompetitionError, match="3 de 6"):
        run(tmp_path, market, DAYS[0])
    assert not (tmp_path / "paper" / "actual" / "punto.json").exists()
    market.down = {SYMBOLS[0]}  # uno suelto no para a los demás
    assert run(tmp_path, market, DAYS[0]) == 1


def test_split_con_posicion_abierta_no_cambia_el_dinero(nightly: Path, tmp_path: Path, market: FakeMarket) -> None:
    """Un split no crea ni destruye dinero, tenga o no alguien el valor (Yahoo reescala toda la historia)."""
    held = {h["instrument"]["symbol"] for p in points(nightly).values() for h in p["broker"]["holdings"]}
    assert held, "algún perfil debe acabar con algo abierto para que la prueba sirva"
    monday = date(2026, 12, 21)
    results = []
    for ratio in (None, 4.0):
        tmp = tmp_path / str(ratio)
        shutil.copytree(nightly, tmp)
        world = FakeMarket()
        world._path = market._path
        if ratio:
            world.splits = {s: [(monday, ratio)] for s in SYMBOLS}
        assert run(tmp, world, monday) == 1
        results.append({name: p["days"][-1]["equity"] for name, p in points(tmp).items()})
    for name, equity in results[0].items():
        assert results[1][name] == pytest.approx(equity, rel=2e-3), name  # redondeos de acciones enteras y costes
    saved = json.loads((tmp_path / "4.0" / "velas" / "splits.json").read_text("utf-8"))
    assert held <= {s for by_symbol in saved.values() for s in by_symbol} <= set(SYMBOLS)


def test_split_tras_noches_sin_simular_no_cambia_el_dinero(nightly: Path, tmp_path: Path, market: FakeMarket) -> None:
    """Dos sesiones de golpe con el split en la segunda: Yahoo da ya la primera en la escala nueva."""
    tuesday = date(2026, 12, 22)
    results = []
    for ratio in (None, 4.0):
        tmp = tmp_path / str(ratio)
        shutil.copytree(nightly, tmp)
        world = FakeMarket()
        world._path = market._path
        if ratio:
            world.splits = {s: [(tuesday, ratio)] for s in SYMBOLS}
        assert run(tmp, world, tuesday) == 2
        results.append({name: [d["equity"] for d in p["days"][-2:]] for name, p in points(tmp).items()})
    for name, equity in results[0].items():
        assert results[1][name] == pytest.approx(equity, rel=2e-3), name


# ------------------------------------------------------------------------------------------------ listas y horario


def test_lista_del_dia_suma_y_nunca_mira_al_futuro(tmp_path: Path) -> None:
    record, root = tmp_path / "r.json", tmp_path / "paper"
    write_record(record, DAYS[0], ["AAA", "BBB"])
    capture_list(record, root)
    write_record(record, DAYS[0], ["BBB", "CCC"], frame="15m")
    capture_list(record, root)
    write_record(record, DAYS[3], ["DDD"])
    capture_list(record, root)
    assert {i.symbol: f for i, f in day_list(DAYS[0], root).items()} == {"AAA": "1h", "BBB": "15m", "CCC": "15m"}
    assert {i.symbol for i in day_list(DAYS[2], root)} == {"AAA", "BBB", "CCC"}
    assert day_list(DAYS[0] - timedelta(days=1), root) == {}
    record.write_text("roto", encoding="utf-8")
    assert capture_list(record, root) is None and capture_list(tmp_path / "no.json", root) is None


def test_sesiones_pendientes(tmp_path: Path) -> None:
    root = tmp_path / "paper"
    friday = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)  # 17:00 en Nueva York: aún falta la vela diaria
    assert last_complete_session(friday, CALENDAR) == date(2026, 12, 17)
    assert last_complete_session(friday + timedelta(minutes=30), CALENDAR) == date(2026, 12, 18)
    assert pending_days(None, friday, CALENDAR, root) == []  # sin ninguna lista, no empieza
    assert pending_days(date(2026, 12, 16), friday + timedelta(days=2), CALENDAR, root) == [DAYS[-2], DAYS[-1]]
    assert pending_days(date(2026, 12, 24), night(date(2026, 12, 25)), CALENDAR, root) == []  # Navidad


@pytest.mark.parametrize(
    ("at", "closed"),
    [
        (datetime(2026, 12, 18, 22, 35, tzinfo=UTC), True),  # viernes 17:35 en Nueva York
        (datetime(2026, 12, 18, 21, 30, tzinfo=UTC), False),
        (datetime(2026, 12, 18, 15, 0, tzinfo=UTC), False),
        (datetime(2026, 12, 18, 13, 50, tzinfo=UTC), False),  # 08:50: el motor prepara la apertura
        (datetime(2026, 12, 18, 13, 30, tzinfo=UTC), True),
        (datetime(2026, 12, 19, 15, 0, tzinfo=UTC), True),  # sábado
        (datetime(2026, 12, 25, 15, 0, tzinfo=UTC), True),  # Navidad
    ],
)
def test_no_trabaja_con_la_bolsa_abierta(at: datetime, closed: bool) -> None:
    assert market_closed(at, CALENDAR) is closed


# ------------------------------------------------------------------------------------------------ configuración


def test_config_de_fabrica() -> None:
    cfg = CompetitionConfig.from_dict(load_config("paper_twin"))
    assert cfg.active and [p.name for p in cfg.profiles] == [
        "actual",
        "intradia",
        "diario-compras",
        "aspirantes",
        "tranquilas",
        "cuenta-200",
    ]
    assert [p.name for p in cfg.profiles if p.like_paper] == ["actual", "cuenta-200"]
    assert cfg.profiles[-1].capital == 230 and cfg.profiles[-1].cash_account
    assert all(p.label and p.about for p in cfg.profiles)
    assert cfg.store_path != Path("data_store")  # nunca las velas del motor


@pytest.mark.parametrize(
    "raw",
    [
        {"enabled": "no"},
        {"capital": -1},
        {"profiles": [{"name": "a", "enabled": "no"}]},
        {"profiles": [{"name": "a", "frames": "1d"}]},
        {"profiles": [{"name": "a", "frames": ["2h"]}]},
        {"profiles": [{"name": "a", "strategies": ["no_existe"]}]},
    ],
)
def test_config_mala_se_dice(raw: dict[str, Any]) -> None:
    with pytest.raises(PaperTwinError):
        CompetitionConfig.from_dict(raw)


def test_punto_danado_no_empieza_de_cero(tmp_path: Path) -> None:
    (tmp_path / "punto.json").write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        Checkpoint.load(tmp_path, 10_000.0)


# ------------------------------------------------------------------------------------------------ clasificación y CLI


def test_clasificacion_de_la_carrera(nightly: Path, market: FakeMarket) -> None:
    now = night(DAYS[-1])
    journal = nightly / "journal.jsonl"
    journal.write_text(
        '{"type": "equity", "at": "2026-12-04T20:00:00+00:00", "equity": 5000}\n'
        '{"type": "note", "at": "2026-12-04T20:00:00+00:00"}\n{"type": "equity", "at": "rot\n'
        '{"type": "equity", "at": "2026-12-07T20:00:00+00:00", "equity": 5100}\n',
        encoding="utf-8",
    )
    assert paper_equity(journal) == {date(2026, 12, 4): 5000.0, date(2026, 12, 7): 5100.0}
    data = write_scoreboard(
        config(nightly), book(nightly, market, now), now, root=nightly / "paper", journal_path=journal
    )
    assert json.loads((nightly / "paper" / "clasificacion.json").read_text("utf-8")) == data
    assert data["sesiones"] == len(DAYS) and len(data["perfiles"]) == 3 and data["veredicto"] == "pronto"
    returns = [p["rentabilidad"] for p in data["perfiles"]]
    assert returns == sorted(returns, reverse=True)
    spy, paper = data["referencias"]
    assert len(spy["curva"]) == len(DAYS) and paper["curva"] == [{"dia": "2026-12-07", "valor": pytest.approx(102.0)}]


def test_cli_apagada_y_ver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(CompetitionConfig, "from_config", classmethod(lambda cls: cls(False, 1.0, tmp_path, ())))
    assert comp.main([]) == 0 and "apagada" in capsys.readouterr().out
    assert comp.main(["--ver"]) == 0 and "Todavía" in capsys.readouterr().out
