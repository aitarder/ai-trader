"""S33: modo dinero real. Se entrega apagado; solo se abre con la confirmación de los dos y sigue cerrado ante dudas."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, Horizon, Signal
from engine.journal import signal_from_dict, signal_to_dict
from execution.real_mode import (
    RealMode,
    RealModeConfig,
    RealModeError,
    periods_from_equity,
    scaled_capital,
)
from execution.settings import IbkrSettings
from portfolio.market_context import SuggestedStopConfig, suggested_stop_distance
from tests.helpers_execution import SPY

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
ON = RealModeConfig(enabled=True, account="U1234567", approved_strategies=("trend_v1",), require_ready=False)


def mode(tmp: Path, cfg: RealModeConfig = ON) -> RealMode:
    return RealMode(cfg, tmp)


def test_se_entrega_apagado() -> None:
    cfg = RealModeConfig.from_config()  # config/real.example.yaml
    assert cfg.enabled is False and cfg.approved_strategies == () and cfg.account == ""


def test_hacen_falta_los_dos_y_nadie_confirma_por_otro(tmp_path: Path) -> None:
    r = mode(tmp_path)
    assert not r.gate(NOW).open
    gate = r.confirm("sebas", NOW)
    assert not gate.open and "falta la confirmación de carlos" in gate.reasons
    with pytest.raises(RealModeError):
        r.confirm("intruso", NOW)
    gate = r.confirm("Carlos", NOW + timedelta(hours=1))
    assert gate.open and gate.reasons == () and gate.capital == ON.start_capital


def test_apagado_en_config_no_deja_confirmar(tmp_path: Path) -> None:
    r = mode(tmp_path, replace(ON, enabled=False))
    with pytest.raises(RealModeError):
        r.confirm("sebas", NOW)


def test_caduca_se_apaga_al_instante_y_por_perdida_maxima(tmp_path: Path) -> None:
    r = mode(tmp_path)
    r.confirm("sebas", NOW)
    r.confirm("carlos", NOW)
    assert not r.gate(NOW + timedelta(hours=25)).open  # confirmaciones de más de 24 h
    assert not r.gate(NOW, net_pnl=-ON.max_loss).open
    gate = r.switch_off("carlos", NOW, "no me fío hoy")
    assert not gate.open and gate.confirmations == {} and "no me fío hoy" in (gate.switched_off or "")
    assert [h["quien"] for h in r.history()] == ["sebas", "carlos", "carlos"]


def test_sin_cuenta_o_sin_estrategias_aprobadas_sigue_cerrado(tmp_path: Path) -> None:
    for cfg in (replace(ON, account=""), replace(ON, approved_strategies=())):
        r = mode(tmp_path / str(len(cfg.account)), cfg)
        r.confirm("sebas", NOW)
        assert not r.confirm("carlos", NOW).open


def test_config_invalida() -> None:
    with pytest.raises(RealModeError):
        RealModeConfig(confirmers=("sebas", "sebas"))
    with pytest.raises(RealModeError):
        RealModeConfig(account="DU999")  # cuenta paper
    with pytest.raises(RealModeError):
        RealModeConfig(max_loss=10_000)


def test_escalado_gradual_con_tope_y_suelo() -> None:
    assert scaled_capital(ON, []) == 1_000
    assert scaled_capital(ON, [True, True, False]) == 1_500
    assert scaled_capital(ON, [False, False]) == 1_000  # nunca por debajo del inicio
    assert scaled_capital(ON, [True] * 50) == ON.capital_cap
    t0 = NOW
    points = [(t0 + timedelta(days=d), 1_000 + d) for d in range(30)]  # sube siempre
    assert periods_from_equity(points, 14) == [True, True]


def test_ajustes_ibkr_real_solo_con_la_puerta_abierta(tmp_path: Path) -> None:
    paper = IbkrSettings(account="DU1")
    with pytest.raises(ValueError, match="BLOQUEADO"):
        paper.for_real(None, port=7496, account="U1234567", ledger_path=None)
    r = mode(tmp_path)
    closed = r.gate(NOW)
    with pytest.raises(ValueError, match="BLOQUEADO"):
        paper.for_real(closed, port=7496, account="U1234567", ledger_path=None)
    r.confirm("sebas", NOW)
    gate = r.confirm("carlos", NOW)
    real = paper.for_real(gate, port=7496, account="U1234567", ledger_path=None)
    assert real.real_money and real.port == 7496
    with pytest.raises(ValueError, match="puerto"):
        paper.for_real(gate, port=7497, account="U1234567", ledger_path=None)
    with pytest.raises(ValueError, match="cuenta real"):
        paper.for_real(gate, port=7496, account="DU1", ledger_path=None)
    with pytest.raises(ValueError, match="REAL"):
        IbkrSettings(port=7496)  # sin modo real, el puerto real sigue prohibido como siempre


def test_motor_real_no_arranca_con_la_puerta_cerrada(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import engine.live as live

    monkeypatch.setattr(RealModeConfig, "from_config", classmethod(lambda cls: replace(ON, state_dir=tmp_path)))
    assert live.main(["--una-vez", "--real"], client_factory=object) == 5


def _real_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Puerta abierta (los dos confirman) y el resto de la configuración sin red; devuelve la carpeta del real."""
    import engine.live as live
    from engine.runner import EngineConfig
    from tests.test_engine_live import live_config

    cfg = replace(ON, state_dir=tmp_path / "real")
    monkeypatch.setattr(RealModeConfig, "from_config", classmethod(lambda cls: cfg))
    monkeypatch.setattr(
        live.LiveConfig, "from_config", classmethod(lambda cls: live_config(tmp_path, refresh_data=False))
    )
    monkeypatch.setattr(
        EngineConfig,
        "from_config",
        classmethod(lambda cls: EngineConfig(state_path=tmp_path / "e.json", journal_path=tmp_path / "j.jsonl")),
    )
    monkeypatch.setattr(live, "_load_actions", lambda *a: None)
    monkeypatch.setattr(live, "_load_ml_model", lambda: None)
    return cfg.state_dir


def test_motor_real_arranca_con_la_puerta_abierta_y_el_de_paper_en_marcha(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No llegaba a arrancar: ``Engine`` no admite el modo «real» («mode debe ser uno de...»). Además compartía el
    candado con el de paper, que va a la vez: el que llegaba segundo se cerraba con «ya hay un motor en marcha»."""
    import json

    import engine.live as live
    from tests.helpers_execution import FakeIbkrClient

    real_dir = _real_config(tmp_path, monkeypatch)
    gate = RealMode(replace(ON, state_dir=real_dir))
    gate.confirm("sebas", NOW)
    gate.confirm("carlos", NOW)
    client = FakeIbkrClient(accounts=["U1234567"])
    with live.process_lock(tmp_path / "live.lock", NOW):  # el de paper, a mitad de un paso
        code = live.main(["--una-vez", "--real"], clock=lambda: NOW, client_factory=lambda: client)
    assert code == 0, capsys.readouterr().err
    status = json.loads((real_dir / "status.json").read_text(encoding="utf-8"))
    assert status["mode"] == "live" and status["allocated_capital"] == ON.start_capital
    rows = [json.loads(line) for line in (real_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows and {r["mode"] for r in rows} == {"live"}
    assert not (tmp_path / "j.jsonl").exists() and not (tmp_path / "e.json").exists(), "el diario de paper, intacto"


def test_kill_switch_del_motor_real_desde_la_consola(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """La orden de parar se admite siempre, también con la puerta ya cerrada, y va al buzón del real."""
    import engine.live as live
    from engine.control import CommandInbox

    real_dir = _real_config(tmp_path, monkeypatch)
    assert live.main(["--real", "--parar", "caída rara"], clock=lambda: NOW, client_factory=object) == 0
    assert [c.args for c in CommandInbox(real_dir / "commands.jsonl").drain()] == [{"reason": "caída rara"}]
    assert not (tmp_path / "commands.jsonl").exists()


def test_signal_suggested_stop_viaja_en_el_diario_y_lo_usa_el_director() -> None:
    sig = Signal("key_levels_v1", SPY, NOW, Direction.LONG, 0.5, 0.5, Horizon.MEDIUM, "cerca de soporte", 97.0)
    assert signal_from_dict(signal_to_dict(sig)) == sig
    old = Signal("key_levels_v1", SPY, NOW, Direction.LONG, 0.5, 0.5, Horizon.MEDIUM, "x")
    assert "suggested_stop" not in signal_to_dict(old)
    found = suggested_stop_distance(
        [sig], Direction.LONG, 100.0, SuggestedStopConfig(enabled=True), minimum=0.01, maximum=0.1
    )
    assert found is not None and found[0] == pytest.approx(0.03)
    with pytest.raises(ValueError):
        Signal("k", SPY, NOW, Direction.LONG, 0.5, 0.5, Horizon.MEDIUM, "x", -1.0)


def test_rutas_dinero_real(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from product_api import dinero_real

    users = {"Bearer s": "sebas", "Bearer c": "carlos", "Bearer x": "local"}

    def who(request: Request) -> str:
        return users[request.headers["authorization"]]

    app = FastAPI()
    dinero_real.add_routes(app, [], who, real=lambda: mode(tmp_path), clock=lambda: NOW)
    c = TestClient(app)
    assert c.get("/dinero-real", headers={"authorization": "Bearer s"}).json()["abierto"] is False
    assert c.post("/dinero-real/confirmar", headers={"authorization": "Bearer x"}).status_code == 409
    c.post("/dinero-real/confirmar", headers={"authorization": "Bearer s"})
    assert c.post("/dinero-real/confirmar", headers={"authorization": "Bearer c"}).json()["abierto"] is True
    off = c.post("/dinero-real/apagar", headers={"authorization": "Bearer s"}, json={"motivo": "prueba"}).json()
    assert off["abierto"] is False
