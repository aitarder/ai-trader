"""S21: laboratorio con Claude, con cliente falso (sin red). Nunca opera ni cambia configuración."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from core.contracts import Direction
from engine_ai.client import BudgetedClient, ClaudeReply, LabConfig, LabUnavailableError, SpendLedger
from engine_ai.lab import check_proposals, explain, main, review
from tests.test_portfolio_ml_weights import decision, signal, world

NOW = datetime(2026, 12, 7, 18, tzinfo=UTC)
PARAMS = {"trend_v1": {"fast_ma": 20, "slow_ma": 50}, "mean_reversion_v1": {"rsi_period": 14}}


@dataclass
class FakeClaude:
    text: str = ""
    calls: list[str] = field(default_factory=list)
    fail: bool = False

    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
        self.calls.append(prompt)
        if self.fail:
            raise LabUnavailableError("API caída")
        return ClaudeReply(self.text, "claude-opus-5-5", 10_000, 2_000)


def cfg(tmp: Path, **kw: object) -> LabConfig:
    return LabConfig(spend_path=tmp / "spend.json", proposals_path=tmp / "lab" / "p.jsonl", **kw)  # type: ignore[arg-type]


def answer(proposals: list[dict[str, object]]) -> str:
    return "Aquí va:\n" + json.dumps({"resumen": "pocas operaciones", "propuestas": proposals})


def test_propuestas_validas_se_guardan_pendientes_de_validacion(tmp_path: Path) -> None:
    claude = FakeClaude(answer([{"strategy_id": "trend_v1", "params": {"fast_ma": 25}, "motivo": "meseta"}]))
    d, f = world(20)
    result = review(claude, cfg(tmp_path), d, f, NOW, strategy_params=PARAMS)
    assert [p.strategy_id for p in result.proposals] == ["trend_v1"]
    saved = [json.loads(line) for line in (tmp_path / "lab" / "p.jsonl").read_text().splitlines()]
    assert saved[0]["status"] == "pendiente_validacion" and saved[0]["params"] == {"fast_ma": 25.0}
    assert "resultado_neto" in claude.calls[0]  # Claude ve los resultados netos de costes


def test_propuestas_fuera_de_rango_o_inventadas_se_descartan() -> None:
    ok, rejected = check_proposals(
        [
            {"strategy_id": "trend_v1", "params": {"fast_ma": 100}},  # +400 %
            {"strategy_id": "inventada_v1", "params": {"x": 1}},
            {"strategy_id": "trend_v1", "params": {"no_existe": 3}},
            {"strategy_id": "mean_reversion_v1", "params": {"rsi_period": True}},
        ],
        PARAMS,
    )
    assert ok == [] and len(rejected) == 4


def test_respuesta_sin_json_no_rompe_nada(tmp_path: Path) -> None:
    with pytest.raises(LabUnavailableError, match="no válida"):
        review(FakeClaude("no sé"), cfg(tmp_path), [], [], NOW, strategy_params=PARAMS)
    assert not (tmp_path / "lab" / "p.jsonl").exists()


def test_presupuesto_mensual_corta_las_llamadas(tmp_path: Path) -> None:
    c = cfg(tmp_path, monthly_budget_usd=0.1)
    ledger = SpendLedger.load(c.spend_path)
    client = BudgetedClient(FakeClaude("{}"), c, ledger, NOW)
    client.complete("s", "p", max_tokens=1000)  # 10k×4 + 2k×20 por millón = 0,08 $
    assert SpendLedger.load(c.spend_path).spent(NOW) == pytest.approx(0.08)
    client.complete("s", "p", max_tokens=1000)
    with pytest.raises(LabUnavailableError, match="presupuesto"):
        client.complete("s", "p", max_tokens=1000)


def test_explicar_una_decision(tmp_path: Path) -> None:
    claude = FakeClaude("Entró porque la tendencia votó a favor.")
    record = decision(NOW, [signal("trend_v1", Direction.LONG, NOW)])
    assert "tendencia" in explain(claude, cfg(tmp_path), record)
    assert "veredicto_riesgo" in claude.calls[0]


def test_main_sin_claude_avisa_y_el_motor_sigue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine.journal import JsonlJournal

    j = JsonlJournal(tmp_path / "j.jsonl")
    d, _ = world(1)
    j.record(d[0])
    j.close()
    monkeypatch.setattr(LabConfig, "from_config", classmethod(lambda cls: cfg(tmp_path)))
    code = main(["--revisar", "--diario", str(tmp_path / "j.jsonl")], client=FakeClaude(fail=True))
    assert code == 1


def test_config_de_ejemplo() -> None:
    c = LabConfig.from_config()
    assert c.model in c.price_per_mtok and c.monthly_budget_usd > 0
