"""Tests de ``risk/limits.py``, ``risk/costs.py`` y ``risk/kill_switch.py``."""

from __future__ import annotations

from typing import Any

import pytest

from core.config import load_config
from core.contracts import AssetClass, Instrument
from risk.costs import CostModel, CostParams
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits, load_risk_limits
from tests.helpers_risk import BTC, NOW, SPY, limits

# ------------------------------------------------------------------ límites


def test_limits_from_config_file() -> None:
    loaded = load_risk_limits()
    assert loaded.allow_short is True
    assert 0 < loaded.risk_per_trade <= 1
    assert loaded.max_gross_exposure <= 2


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("risk_per_trade", 0),
        ("risk_per_trade", -0.1),
        ("max_daily_loss", 1.5),
        ("max_gross_exposure", 2.5),  # más que el margen Reg T
        ("max_exposure_per_asset", "0.2"),
        ("max_total_drawdown", True),
        ("allocated_capital", 0),
        ("allocated_capital", float("nan")),
        ("allocated_capital", float("inf")),
        ("risk_per_trade", float("nan")),
        ("allow_short", "no"),
    ],
)
def test_limits_reject_invalid_values(key: str, value: Any) -> None:
    with pytest.raises(ValueError):
        limits(**{key: value})


def test_limits_reject_missing_key() -> None:
    data = {
        "allocated_capital": 1000,
        "risk_per_trade": 0.01,
        "max_daily_loss": 0.02,
        "max_total_drawdown": 0.1,
        "max_exposure_per_asset": 0.2,
        "allow_short": False,
    }
    with pytest.raises(ValueError, match="max_gross_exposure"):
        RiskLimits.from_dict(data)


# ------------------------------------------------------------------ costes


def test_costs_per_unit_with_minimum() -> None:
    model = CostModel(
        {AssetClass.ETF: CostParams(commission_per_unit=0.005, commission_min=1.0, half_spread=0.0003, slippage=0.0005)}
    )
    # 10 × 500 = 5000 → comisión max(1, 0,05) = 1; spread+slippage = 5000 × 0,0008 = 4
    assert model.estimate(SPY, 10, 500) == pytest.approx(5.0)
    # 1000 unidades → comisión 5 > mínimo
    assert model.estimate(SPY, 1000, 10) == pytest.approx(5.0 + 10_000 * 0.0008)


def test_costs_rate_and_sign_and_zero() -> None:
    model = CostModel(
        {AssetClass.CRYPTO: CostParams(commission_rate=0.0018, commission_min=1.75, half_spread=0.001, slippage=0.001)}
    )
    notional = 0.5 * 40_000
    expected = notional * 0.0018 + notional * 0.002
    assert model.estimate(BTC, 0.5, 40_000) == pytest.approx(expected)
    assert model.estimate(BTC, -0.5, 40_000) == pytest.approx(expected)  # vender cuesta igual
    assert model.estimate(BTC, 0, 40_000) == 0.0


def test_costs_from_config_covers_every_asset_class() -> None:
    model = CostModel.from_config()
    for asset_class in AssetClass:
        assert model.estimate(Instrument("X", asset_class), 1, 100) > 0


def test_costs_unknown_class_and_bad_config() -> None:
    with pytest.raises(KeyError):
        CostModel({}).estimate(SPY, 1, 100)
    with pytest.raises(ValueError, match="nunca las dos"):
        CostModel.from_dict({"stock": {"commission_per_unit": 0.01, "commission_rate": 0.001}})
    with pytest.raises(ValueError, match="desconocida"):
        CostModel.from_dict({"bonos": {"commission_rate": 0.001}})
    with pytest.raises(ValueError):
        CostModel.from_dict({"stock": {"slippage": -0.1}})
    for bad in (float("nan"), float("inf")):  # NaN pasaba "value < 0" y daba costes NaN
        with pytest.raises(ValueError):
            CostModel.from_dict({"stock": {"slippage": bad}})
    with pytest.raises(ValueError):
        CostModel({}).estimate(SPY, 1, 0)


# ------------------------------------------------------------------ kill-switch


def test_kill_switch_activate_keeps_first_reason_and_deactivates() -> None:
    switch = KillSwitch()
    assert not switch.active
    switch.activate("parada manual", NOW)
    switch.activate("otro motivo", NOW)
    assert switch.active and switch.reason == "parada manual" and switch.activated_at == NOW
    switch.deactivate()
    assert not switch.active and switch.reason == "" and switch.activated_at is None


def test_kill_switch_roundtrip() -> None:
    switch = KillSwitch()
    switch.activate("drawdown", NOW)
    restored = KillSwitch.from_dict(switch.to_dict())
    assert restored.to_dict() == switch.to_dict()
    assert not KillSwitch.from_dict(KillSwitch().to_dict()).active


def test_kill_switch_requires_reason_and_utc() -> None:
    with pytest.raises(ValueError):
        KillSwitch().activate(" ", NOW)
    with pytest.raises(ValueError):
        KillSwitch().activate("x", NOW.replace(tzinfo=None))


# ------------------------------------------------------------------ revisión de la auditoría


@pytest.mark.parametrize("bad", ["false", "true", 1, 0, None])
def test_kill_switch_from_dict_requires_a_real_bool(bad: Any) -> None:
    """``"false"`` (texto) es verdadero en Python: antes activaba el kill-switch al leerlo de un JSON mal escrito."""
    with pytest.raises(ValueError):
        KillSwitch.from_dict({"active": bad, "reason": "", "activated_at": NOW.isoformat()})
    assert not KillSwitch.from_dict({}).active  # sin la clave: inactivo, como antes


@pytest.mark.parametrize(("quantity", "price"), [(10.0, float("nan")), (10.0, float("inf")), (float("nan"), 100.0)])
def test_costs_reject_non_finite_inputs(quantity: float, price: float) -> None:
    """``nan <= 0`` es falso: un precio NaN devolvía un coste NaN en silencio."""
    with pytest.raises(ValueError):
        CostModel.from_config().estimate(SPY, quantity, price)


def test_kill_switch_estado_invalido_no_cierra_y_se_guarda() -> None:
    """Decisión #28: por defecto cierra posiciones; si salta por estado inválido solo bloquea."""
    normal = KillSwitch()
    assert not normal.closes_positions
    normal.activate("drawdown", NOW)
    assert normal.closes_positions and not normal.invalid_state
    invalid = KillSwitch()
    invalid.activate("equity NaN", NOW, invalid_state=True)
    assert invalid.active and invalid.invalid_state and not invalid.closes_positions
    invalid.activate("drawdown", NOW)  # ya activo: no cambia nada
    assert invalid.invalid_state
    restored = KillSwitch.from_dict(invalid.to_dict())
    assert restored.invalid_state and not restored.closes_positions
    assert KillSwitch.from_dict(normal.to_dict()).closes_positions
    invalid.deactivate()
    assert not invalid.invalid_state


def test_kill_switch_auto_por_defecto_y_validado() -> None:
    """Sin la clave, comportamiento antiguo (automático); un valor que no es bool es un error."""
    base = load_config("risk_limits")
    data = {k: v for k, v in base.items() if k != "kill_switch_auto"}
    assert RiskLimits.from_dict(data).kill_switch_auto is True
    assert RiskLimits.from_dict({**data, "kill_switch_auto": False}).kill_switch_auto is False
    with pytest.raises(ValueError):
        RiskLimits.from_dict({**data, "kill_switch_auto": "false"})
