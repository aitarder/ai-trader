"""S21: laboratorio con Claude, con cliente falso (sin red). Nunca opera ni cambia configuración."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from core.contracts import Direction
from engine_ai.client import (
    AnthropicClient,
    BudgetedClient,
    ClaudeReply,
    EngineSpendMeter,
    LabConfig,
    LabUnavailableError,
    SpendLedger,
)
from engine_ai.lab import check_proposals, explain, main, review
from product_api.chat import ask, availability
from tests.helpers_claude import FakeAnthropic
from tests.test_portfolio_ml_weights import decision, signal, world

NOW = datetime(2026, 12, 7, 18, tzinfo=UTC)
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-haiku-5-5": (0.1, 0.5)}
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


def test_dos_preguntas_a_la_vez_suman_las_dos(tmp_path: Path) -> None:
    """La respuesta tarda: si mientras tanto otra pregunta apunta su gasto, la primera lo borraba al apuntar el suyo."""
    c = cfg(tmp_path, monthly_budget_usd=0.2)

    class Slow(FakeClaude):
        def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
            SpendLedger.load(c.spend_path).add(NOW, 0.05)  # otra pregunta termina antes
            return super().complete(system, prompt, max_tokens=max_tokens)

    client = BudgetedClient(Slow("{}"), c, SpendLedger.load(c.spend_path), NOW)
    client.complete("s", "p", max_tokens=1000)
    assert SpendLedger.load(c.spend_path).spent(NOW) == pytest.approx(0.05 + 0.08)
    SpendLedger.load(c.spend_path).add(NOW, 0.1)  # y el tope cuenta lo que gastan las demás
    with pytest.raises(LabUnavailableError, match="presupuesto"):
        client.complete("s", "p", max_tokens=1000)


def test_archivo_de_gasto_danado_no_deja_sin_claude(tmp_path: Path) -> None:
    c = cfg(tmp_path)
    c.spend_path.write_bytes(b"\x00" * 40)  # lo que deja un apagón
    assert availability(c, tmp_path)["gastado_mes"] == 0.0
    SpendLedger.load(c.spend_path).add(NOW, 0.5)
    assert SpendLedger.load(c.spend_path).spent(NOW) == 0.5
    assert (tmp_path / "spend.json.danado").exists()


def test_a_claude_le_queda_sitio_para_contestar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lo que piensa cuenta en ``max_tokens``: con 2000-4000 podía no quedarle nada para el texto."""
    fake = FakeAnthropic("Porque la tendencia votó a favor.")
    fake.install(monkeypatch)
    c = cfg(tmp_path)
    record = decision(NOW, [signal("trend_v1", Direction.LONG, NOW)])
    assert explain(AnthropicClient(c, tmp_path), c, record).startswith("Porque")
    assert ask("¿qué tal?", [], {}, config=c, factory=lambda x: AnthropicClient(x, tmp_path))["respuesta"]
    assert [call["max_tokens"] for call in fake.calls] == [c.max_tokens] * 2
    assert fake.options["timeout"] <= 300
    fake.text, fake.stop_reason = "La operación entró por", "max_tokens"
    assert "cortada" in AnthropicClient(c, tmp_path).complete("s", "p", max_tokens=10).text
    fake.text = ""
    with pytest.raises(LabUnavailableError, match="no ha devuelto texto"):
        explain(AnthropicClient(c, tmp_path), c, record)


def test_sin_credenciales_se_explica_en_vez_de_error_500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fake = FakeAnthropic(error=TypeError("Could not resolve authentication method"))  # lo que lanza el SDK real
    module = fake.install(monkeypatch)
    client = AnthropicClient(cfg(tmp_path), tmp_path)
    with pytest.raises(LabUnavailableError, match="ANTHROPIC_API_KEY"):
        client.complete("s", "p", max_tokens=100)
    fake.error = module.APIError("sobrecargado")
    with pytest.raises(LabUnavailableError, match="sobrecargado"):
        client.complete("s", "p", max_tokens=100)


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


def test_lo_que_gasta_el_motor_cuenta_en_el_limite_de_la_app_y_al_reves(tmp_path: Path) -> None:
    c = replace(cfg(tmp_path), monthly_budget_usd=1.0, price_per_mtok=PRICES)
    meter = EngineSpendMeter(c, clock=lambda: NOW)
    assert meter.exhausted() is None
    meter.add("claude-haiku-5-5-20261001", 2_000_000, 1_000_000)  # 0,2 + 0,5 $: la API añade la fecha al nombre
    assert SpendLedger.load(c.spend_path).spent(NOW) == pytest.approx(0.7)
    SpendLedger.load(c.spend_path).add(NOW, 0.4)  # el chat, en otro programa
    assert "agotado (1.10 $ de 1.00 $)" in str(meter.exhausted())
    client = BudgetedClient(FakeClaude("{}"), c, SpendLedger.load(c.spend_path), NOW)
    with pytest.raises(LabUnavailableError, match="agotado"):
        client.complete("s", "p", max_tokens=10)
    next_month = EngineSpendMeter(c, clock=lambda: datetime(NOW.year + 1, 1, 2, tzinfo=UTC))
    assert next_month.exhausted() is None
    # cada programa escribe solo en su archivo: ninguno puede borrar lo del otro
    assert json.loads(c.spend_path.read_text())[f"{NOW:%Y-%m}"] == pytest.approx(0.4)


def test_con_modelo_local_en_la_app_lo_que_gasta_el_motor_en_claude_se_cuenta(tmp_path: Path) -> None:
    c = replace(cfg(tmp_path), provider="local", price_per_mtok=PRICES)
    EngineSpendMeter(c, clock=lambda: NOW).add("claude-haiku-5-5", 1_000_000, 0)
    EngineSpendMeter(c, clock=lambda: NOW).add("modelo-sin-precio", 1_000_000, 0)  # se cuenta como el más caro
    assert SpendLedger.load(c.spend_path).spent(NOW) == pytest.approx(0.1 + 4.0)
