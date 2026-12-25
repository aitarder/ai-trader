"""Marcador hacia el dinero real: qué operaciones cuentan, comparación con la historia y veredicto."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import Direction, Fill
from engine.journal import JsonlJournal
from product_api.marcador import Reference, ScoreConfig, scoreboard
from tests.test_portfolio_ml_weights import SPY, T0, decision, signal

STOP = decision(T0, [signal("a", Direction.LONG, T0)]).verdict.proposal.stop_distance
GOOD = Reference(700, 0.5, 0.2, 1.0, 0.01, 0.05)
FLAT = Reference(700, 0.5, 0.0, 1.0, 0.0, 0.05)


def config(ref: Reference = GOOD) -> ScoreConfig:
    return ScoreConfig(60, 20, "prueba", {"1d": ref, "1h": ref})


def journal(path: Path, rs: list[float], frame: str | None = "1d") -> Path:
    """Una operación por cada R neto de ``rs`` (con 1 $ de coste en total), con las velas ``frame`` apuntadas."""
    j = JsonlJournal(path, frame_of=lambda _i: frame)
    for k, r in enumerate(rs):
        at = T0 + timedelta(days=3 * k)
        j.record(decision(at, [signal("a", Direction.LONG, at)]))
        j.record_fill(Fill(SPY, at + timedelta(hours=1), 10.0, 100.0, 0.5), "paper")
        j.record_fill(Fill(SPY, at + timedelta(days=1), -10.0, 100.0 + (r * 1000 * STOP + 1) / 10, 0.5), "paper")
    j.close()
    return path


def board(path: Path, cfg: ScoreConfig | None = None, now_frame: str = "1d", days: int = 180) -> dict[str, Any]:
    return scoreboard(path, cfg or config(), lambda _i: now_frame, [now_frame], now=T0 + timedelta(days=days))


def mix(n: int, mean: float) -> list[float]:
    return [mean + (0.9 if k % 2 else -0.9) for k in range(n)]


def test_sin_operaciones_ya_dice_lo_esperado(tmp_path: Path) -> None:
    b = board(tmp_path / "no-hay.jsonl")
    assert (b["operaciones"], b["veredicto"], b["dias_restantes"]) == (0, "pronto", None)
    assert b["medidas"]["r_medio"] == {"demo": None, "esperado": 0.2, "resultado": "pronto"}
    assert "no demuestra" not in b["texto"]
    assert "no demuestra" in board(tmp_path / "no-hay.jsonl", config(FLAT))["texto"]


def test_medias_netas_de_costes_y_ritmo(tmp_path: Path) -> None:
    b = board(journal(tmp_path / "j.jsonl", mix(30, 0.2)), days=90)
    assert b["medidas"]["r_medio"]["demo"] == pytest.approx(0.2)
    assert b["medidas"]["acierto"]["demo"] == pytest.approx(0.5)
    assert b["medidas"]["neto_pct"]["demo"] == pytest.approx(0.2 * STOP)
    assert b["neto"] == pytest.approx(30 * 0.2 * 1000 * STOP) and b["costes"] == pytest.approx(30)
    assert b["dias_restantes"] == 90  # 30 en 90 días: otras 30, otros 90


def test_pocas_operaciones_no_dan_veredicto(tmp_path: Path) -> None:
    b = board(journal(tmp_path / "j.jsonl", [-1.0] * 19))
    assert (b["resultado"], b["veredicto"]) == ("pronto", "pronto")


@pytest.mark.parametrize(
    ("n", "mean", "ref", "result", "verdict"),
    [
        (30, 0.2, GOOD, "igual", "bien"),
        (30, 0.9, GOOD, "mejor", "bien"),
        (30, -0.5, GOOD, "peor", "mal"),
        (60, 0.2, GOOD, "igual", "listo"),
        (60, 0.0, FLAT, "igual", "sin_ventaja"),  # va como la historia, pero la historia no gana
        (60, 0.6, FLAT, "mejor", "listo"),
        (60, -0.02, GOOD, "igual", "sin_ventaja"),  # cabe en la suerte, pero la demo pierde
    ],
)
def test_veredictos(tmp_path: Path, n: int, mean: float, ref: Reference, result: str, verdict: str) -> None:
    b = board(journal(tmp_path / "j.jsonl", mix(n, mean)), config(ref))
    assert (b["resultado"], b["veredicto"]) == (result, verdict)


@pytest.mark.parametrize(("noted", "now"), [("1h", "1d"), (None, "1d"), ("4h", "4h")])
def test_otras_velas_sin_velas_o_sin_historia_no_cuentan(tmp_path: Path, noted: str | None, now: str) -> None:
    b = board(journal(tmp_path / "j.jsonl", mix(25, 0.2), noted), now_frame=now)
    assert (b["operaciones"], b["anteriores"], b["neto"]) == (0, 25, 0)


def test_operacion_sin_decision_cuenta_pero_sin_r(tmp_path: Path) -> None:
    j = JsonlJournal(tmp_path / "j.jsonl", frame_of=lambda _i: "1d")
    j.record_fill(Fill(SPY, T0, 10.0, 100.0, 1.0), "paper")
    j.record_fill(Fill(SPY, T0 + timedelta(days=1), -10.0, 101.0, 1.0), "paper")
    j.close()
    b = board(tmp_path / "j.jsonl")
    assert b["operaciones"] == 1 and b["neto"] == pytest.approx(8.0) and b["medidas"]["r_medio"]["demo"] is None


def test_config_de_fabrica_y_config_mala() -> None:
    cfg = ScoreConfig.from_config()
    assert cfg.target == 60 and {"15m", "30m", "1h", "1d"} <= set(cfg.references)
    with pytest.raises(ValueError, match="acierto"):
        Reference(1, 44.0, 0.1, 1.0, 0.1, 1.0)
    with pytest.raises(ValueError, match="minimo"):
        ScoreConfig.from_dict({"objetivo_operaciones": 10, "minimo_para_comparar": 20, "origen": "", "historia": {}})


def test_ruta(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from product_api import funcional_routes
    from product_api.app import ApiSettings

    app = FastAPI()
    funcional_routes.add_routes(
        app, ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl"), [], entries=list, runner=None,
        explain=lambda _p, _c: {},
    )  # fmt: skip
    r = TestClient(app).get("/marcador")
    assert r.status_code == 200 and r.json()["operaciones"] == 0 and r.json()["objetivo"] == 60
