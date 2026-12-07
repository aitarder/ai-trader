"""Tests de ``pairs_v1`` (bloque C22) con pares sintéticos cointegrados y no cointegrados."""

from __future__ import annotations

import math
import random
from datetime import timedelta

import pytest

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError
from strategies.pairs import DISABLED_REASON, PairsStrategy, dickey_fuller_t, load_pairs, ols
from tests.helpers_strategies import FakeReader, make_bars

A = Instrument("AAA", AssetClass.ETF, exchange="ARCA")
B = Instrument("BBB", AssetClass.ETF, exchange="ARCA")
C = Instrument("CCC", AssetClass.ETF, exchange="ARCA")
N = 520
SD = 0.01 / math.sqrt(1 - 0.8**2)  # desviación típica estacionaria del spread sintético


def make_pair(tail: list[float], *, seed: int = 3, n: int = N) -> tuple[list[Bar], list[Bar]]:
    """B = paseo aleatorio; ln A = 0,3 + 1,2 ln B + e (AR(1)); ``tail`` fija el final del spread en múltiplos de SD."""
    rng = random.Random(seed)
    ln_b, e = [math.log(100.0)], 0.0
    spreads: list[float] = []
    for _ in range(n):
        ln_b.append(ln_b[-1] + 0.01 * rng.gauss(0, 1))
        e = 0.8 * e + 0.01 * rng.gauss(0, 1)
        spreads.append(e)
    for k, z in enumerate(tail):
        spreads[n - len(tail) + k] = z * SD
    b_closes = [math.exp(x) for x in ln_b[1:]]
    a_closes = [math.exp(0.3 + 1.2 * math.log(b) + s) for b, s in zip(b_closes, spreads, strict=True)]
    return make_bars(A, a_closes), make_bars(B, b_closes)


def setup(tail: list[float], *, allow_short: bool = True, **kw: object) -> tuple[PairsStrategy, list[Bar], list[Bar]]:
    a, b = make_pair(tail, **kw)  # type: ignore[arg-type]
    strat = PairsStrategy(FakeReader({A: a, B: b}), [(A, B)], allow_short=allow_short)
    return strat, a, b


def test_id_horizonte_y_parametros() -> None:
    strat = PairsStrategy(FakeReader({}), [(A, B)], allow_short=True)
    assert (strat.strategy_id, strat.metadata.horizon) == ("pairs_v1", Horizon.SHORT)
    assert strat.metadata.params["enter_z"] == 2.0
    with pytest.raises(ValueError, match="desconocidos"):
        PairsStrategy(FakeReader({}), [(A, B)], params={"enter": 2}, allow_short=True)
    with pytest.raises(ValueError, match="exit_z"):
        PairsStrategy(FakeReader({}), [(A, B)], params={"exit_z": 2.5}, allow_short=True)
    with pytest.raises(ValueError, match="distintos"):
        PairsStrategy(FakeReader({}), [(A, A)], allow_short=True)


def test_apagada_sin_cortos_vota_flat_aunque_el_spread_este_separado() -> None:
    strat, a, _ = setup([5.0], allow_short=False)
    sig = strat.on_bars(A, a, a[-1].available_at)
    assert sig.direction is Direction.FLAT and sig.reason == DISABLED_REASON


def test_por_defecto_lee_allow_short_de_risk_limits() -> None:
    strat = PairsStrategy(FakeReader({}), [(A, B)])  # hoy risk_limits trae allow_short: false
    assert strat.allow_short is False


def test_a_caro_vende_a_y_compra_b() -> None:
    strat, a, b = setup([5.0])
    now = a[-1].available_at
    sa, sb = strat.on_bars(A, a, now), strat.on_bars(B, b, now)
    assert (sa.direction, sb.direction) == (Direction.SHORT, Direction.LONG)
    assert sa.strength == sb.strength and 0.5 <= sa.strength <= 1.0
    assert "A caro" in sa.reason


def test_a_barato_compra_a_y_vende_b() -> None:
    strat, a, b = setup([-5.0])
    now = a[-1].available_at
    assert (strat.on_bars(A, a, now).direction, strat.on_bars(B, b, now).direction) == (Direction.LONG, Direction.SHORT)


def test_spread_normal_o_convergido_vota_flat() -> None:
    strat, a, _ = setup([0.0])
    assert strat.on_bars(A, a, a[-1].available_at).direction is Direction.FLAT
    strat, a, _ = setup([5.0, 3.0, 1.0, 0.2])  # entró y volvió a |z| <= 0,5
    assert strat.on_bars(A, a, a[-1].available_at).direction is Direction.FLAT


def test_mantiene_entre_salida_y_entrada() -> None:
    strat, a, _ = setup([5.0, 4.0, 3.0])  # histéresis: |z| = 1,5 sigue dentro hasta bajar de 0,5
    assert strat.on_bars(A, a, a[-1].available_at).direction is Direction.SHORT


def test_ruptura_del_par_cierra_y_no_reentra() -> None:
    strat, a, _ = setup([5.0, 30.0])
    sig = strat.on_bars(A, a, a[-1].available_at)
    assert sig.direction is Direction.FLAT and "ruptura" in sig.reason


def test_plazo_agotado_sin_converger() -> None:
    strat, a, _ = setup([5.0] * 30)
    sig = strat.on_bars(A, a, a[-1].available_at)
    assert sig.direction is Direction.FLAT and "plazo agotado" in sig.reason


def test_par_sin_cointegracion_no_vale() -> None:
    a, _ = make_pair([5.0])
    rng = random.Random(8)
    walk = [100.0]
    for _ in range(N - 1):
        walk.append(walk[-1] * math.exp(0.012 * rng.gauss(0, 1)))
    c_bars = make_bars(C, walk)
    strat = PairsStrategy(FakeReader({A: a, C: c_bars}), [(A, C)], allow_short=True)
    sig = strat.on_bars(A, a, a[-1].available_at)
    assert sig.direction is Direction.FLAT and "no válido" in sig.reason


def test_activo_fuera_de_los_pares_y_poca_historia() -> None:
    strat, a, _ = setup([5.0])
    other = make_bars(C, [100.0] * 5)
    assert "ningún par" in strat.on_bars(C, other, other[-1].available_at).reason
    short_a, short_b = make_pair([5.0], n=100)
    s2 = PairsStrategy(FakeReader({A: short_a, B: short_b}), [(A, B)], allow_short=True)
    assert "insuficiente" in s2.on_bars(A, short_a, short_a[-1].available_at).reason


def test_patas_desalineadas() -> None:
    strat, a, b = setup([5.0])
    stale = {A: a, B: b[:-1]}
    s2 = PairsStrategy(FakeReader(stale), [(A, B)], allow_short=True)
    assert "misma fecha" in s2.on_bars(A, a, a[-1].available_at).reason


def test_determinista_y_sin_mirar_el_futuro() -> None:
    strat, a, _ = setup([5.0])
    now = a[-1].available_at
    assert strat.on_bars(A, a, now) == strat.on_bars(A, a, now)
    # El mismo voto con el reloj retrasado un día no puede usar la vela de hoy.
    early = strat.on_bars(A, a[:-1], a[-2].available_at)
    assert early.generated_at == a[-2].available_at
    a2, b2 = make_pair([5.0])
    leaky = PairsStrategy(FakeReader({A: a2, B: b2}, leak_future=True), [(A, B)], allow_short=True)
    with pytest.raises(LookAheadError):
        leaky.on_bars(A, a2[:-3], a2[-4].available_at)
    assert now - a[-2].available_at == timedelta(days=1)


def test_ols_y_dickey_fuller() -> None:
    x = [float(i) for i in range(50)]
    alpha, beta, resid = ols([2 + 3 * v for v in x], x)
    assert alpha == pytest.approx(2.0) and beta == pytest.approx(3.0) and max(abs(r) for r in resid) < 1e-9
    rng = random.Random(1)
    stationary, walk = [0.0], [0.0]
    for _ in range(400):
        stationary.append(0.5 * stationary[-1] + rng.gauss(0, 1))
        walk.append(walk[-1] + rng.gauss(0, 1))
    assert dickey_fuller_t(stationary) < -3.34 < dickey_fuller_t(walk)
    with pytest.raises(ValueError):
        ols([1.0, 2.0], [1.0, 1.0])


def test_la_config_trae_la_lista_fija_de_pares() -> None:
    pairs = load_pairs()
    assert pairs and all(a != b and a.asset_class is AssetClass.ETF for a, b in pairs)
