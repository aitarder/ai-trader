"""Tests de ``backtest_and_sim.sim_broker.SimBroker`` (S3)."""

from __future__ import annotations

import logging
import random
from datetime import UTC, datetime, timedelta

import pytest

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import Bar, Direction, Fill, Instrument, LookAheadError, RiskDecision
from core.interfaces import Broker
from data.store import BarStore, MemoryBackend, PointInTimeReader
from tests.helpers_backtest_and_sim import (
    AAPL,
    BTC,
    DAY,
    MSFT,
    T0,
    FakeCosts,
    SpyReader,
    at,
    bar,
    series,
    verdict,
)

CASH = 10_000.0

# Velas de AAPL: (open, close). La vela 1 abre con gap al alza respecto al cierre de la 0.
AAPL_BARS = series(AAPL, [(100.0, 100.0), (103.0, 104.0), (105.0, 106.0), (106.0, 102.0), (101.0, 100.0)])


def make(
    bars: dict[Instrument, list[Bar]] | None = None, costs: FakeCosts | None = None, *, broker_stops: bool = False
) -> tuple[SimBroker, SpyReader, FakeCosts]:
    """``broker_stops=False``: estos tests miden órdenes y contabilidad; los stops del broker tienen su archivo."""
    reader = SpyReader(bars if bars is not None else {AAPL: AAPL_BARS})
    fake_costs = costs if costs is not None else FakeCosts()
    return SimBroker(reader, fake_costs, initial_cash=CASH, broker_stops=broker_stops), reader, fake_costs


def cost(qty: float, price: float, *, rate: float = 0.001, fixed: float = 1.0) -> float:
    return fixed + rate * qty * price


# ---------------------------------------------------------------------------------------------- interfaz


def test_cumple_la_interfaz_broker() -> None:
    broker: Broker = make()[0]  # mypy comprueba que SimBroker cumple el Protocol
    assert broker.fills(at(0)) == []


def test_cash_inicial_por_defecto_sale_de_config() -> None:
    broker = SimBroker(SpyReader({}), FakeCosts())
    state = broker.state(T0)
    assert state.cash == state.equity == state.allocated_capital == 10_000.0


@pytest.mark.parametrize("cash", [0.0, -1.0])
def test_cash_inicial_no_positivo_falla(cash: float) -> None:
    with pytest.raises(ValueError):
        SimBroker(SpyReader({}), FakeCosts(), initial_cash=cash)


# ---------------------------------------------------------------------------------------------- compra


def test_compra_se_ejecuta_en_la_apertura_de_la_vela_siguiente() -> None:
    broker, _, costs = make()
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))

    assert broker.fills(at(0)) == []  # submit no ejecuta y la vela 0 (la de la decisión) no vale
    assert broker.state(at(0)).positions == ()

    fills = broker.fills(at(1))
    assert fills == [Fill(AAPL, at(1), 10, 103.0, cost(10, 103.0))]  # apertura (con gap), no cierre
    assert costs.calls == [(AAPL, 10, 103.0)]
    assert broker.fills(at(1)) == []  # cada ejecución se devuelve una sola vez

    state = broker.state(at(1))
    (pos,) = state.positions
    assert (pos.quantity, pos.avg_price, pos.last_price) == (10, 103.0, 104.0)
    assert state.cash == pytest.approx(CASH - 1030.0 - cost(10, 103.0))
    assert state.equity == pytest.approx(state.cash + 10 * 104.0)


def test_vela_con_timestamp_igual_al_envio_no_ejecuta() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(1))
    assert broker.fills(at(1)) == []
    (fill,) = broker.fills(at(2))
    assert (fill.filled_at, fill.price) == (at(2), 105.0)


def test_envio_entre_velas_ejecuta_en_la_siguiente_vela_cerrada() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(1) + timedelta(hours=3))
    assert broker.fills(at(1) + timedelta(hours=5)) == []
    (fill,) = broker.fills(at(2))
    assert fill.price == 105.0


def test_sin_vela_posterior_la_orden_sigue_pendiente() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(4))
    assert broker.fills(at(10)) == []
    assert len(broker.pending_orders) == 1


def test_activo_sin_datos_no_ejecuta() -> None:
    broker, _, _ = make()
    broker.submit(verdict(MSFT, Direction.LONG, 1), at(0))
    assert broker.fills(at(5)) == []
    assert len(broker.pending_orders) == 1


# ---------------------------------------------------------------------------------------------- point-in-time


def test_vela_aun_no_disponible_no_se_usa() -> None:
    delay = timedelta(hours=2)
    bars = [bar(AAPL, 0, open_=100, close=100), bar(AAPL, 1, open_=103, close=104, delay=delay)]
    broker, _, _ = make({AAPL: bars})
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(0))

    assert broker.fills(at(1)) == []  # la vela 1 cerró pero aún no se conoce
    assert broker.fills(at(1) + delay - timedelta(seconds=1)) == []
    (fill,) = broker.fills(at(1) + delay)
    assert (fill.filled_at, fill.price) == (at(1), 103.0)  # filled_at = timestamp de la vela


def test_nunca_pide_datos_del_futuro() -> None:
    broker, reader, _ = make()
    clock: list[datetime] = []

    def step(now: datetime) -> None:
        clock.append(now)
        broker.fills(now)
        broker.state(now)

    broker.submit(verdict(AAPL, Direction.LONG, 5), at(0))
    for i in range(1, 5):
        step(at(i))
        if i == 2:
            broker.submit(verdict(AAPL, Direction.FLAT, 0), at(i))
    assert reader.queries
    # cada consulta usa as_of = el ahora de la llamada que la hizo, nunca uno posterior
    assert {q[1] for q in reader.queries} <= set(clock)
    assert all(q[1] <= max(clock) for q in reader.queries)


def test_lector_que_filtra_el_futuro_lanza_lookahead() -> None:
    bars = [bar(AAPL, 0, open_=100, close=100), bar(AAPL, 1, open_=103, close=104, delay=timedelta(hours=2))]
    broker = SimBroker(SpyReader({AAPL: bars}, leak_future=True), FakeCosts(), initial_cash=CASH)
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(0))
    with pytest.raises(LookAheadError):
        broker.fills(at(1))


def test_lector_que_devuelve_otro_activo_falla() -> None:
    reader = SpyReader({AAPL: series(MSFT, [(1.0, 1.0), (1.0, 1.0)])})
    broker = SimBroker(reader, FakeCosts(), initial_cash=CASH)
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(0))
    with pytest.raises(ValueError, match="MSFT"):
        broker.fills(at(1))


def test_ejecuta_en_la_primera_vela_tras_el_envio_aunque_se_salten_pasos() -> None:
    closes = [(100.0 + i, 100.5 + i) for i in range(40)]
    broker, reader, _ = make({AAPL: series(AAPL, closes)})
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(3))
    (fill,) = broker.fills(at(35))  # el motor no llamó a fills durante 32 velas
    assert (fill.filled_at, fill.price) == (at(4), 104.0)
    assert max(q[2] for q in reader.queries) >= 32  # tuvo que mirar más atrás que el primer intento


def test_con_velas_publicadas_fuera_de_orden_usa_la_primera_conocida() -> None:
    # la vela 1 llega tarde (corrección del proveedor); la 2 ya se conoce antes
    bars = [
        bar(AAPL, 0, open_=100, close=100),
        bar(AAPL, 1, open_=101, close=101, delay=3 * DAY),
        bar(AAPL, 2, open_=102, close=102),
    ]
    broker, _, _ = make({AAPL: bars})
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(0))
    assert broker.fills(at(1)) == []
    (fill,) = broker.fills(at(2))
    assert (fill.filled_at, fill.price) == (at(2), 102.0)


# ---------------------------------------------------------------------------------------------- reloj y fechas


def test_reloj_no_puede_retroceder() -> None:
    broker, _, _ = make()
    broker.state(at(2))
    with pytest.raises(ValueError, match="retroceder"):
        broker.fills(at(1))
    with pytest.raises(ValueError, match="retroceder"):
        broker.submit(verdict(AAPL, Direction.LONG, 1), at(1))
    broker.state(at(2))  # el mismo instante sí vale


def test_fechas_sin_zona_horaria_fallan() -> None:
    broker, _, _ = make()
    naive = datetime(2025, 1, 6, 21, 0)
    with pytest.raises(ValueError, match="zona horaria"):
        broker.state(naive)
    with pytest.raises(ValueError, match="zona horaria"):
        broker.fills(naive)


# ---------------------------------------------------------------------------------------------- cierre y decisiones


def test_flat_cierra_toda_la_posicion() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    # cantidad aprobada distinta del tamaño real: manda la posición del broker
    broker.submit(verdict(AAPL, Direction.FLAT, 3), at(1))
    (fill,) = broker.fills(at(2))
    assert (fill.quantity, fill.price) == (-10, 105.0)

    state = broker.state(at(2))
    assert state.positions == ()
    expected = CASH - 10 * 103.0 - cost(10, 103.0) + 10 * 105.0 - cost(10, 105.0)
    assert state.cash == pytest.approx(expected)
    assert state.equity == pytest.approx(expected)


def test_flat_sin_posicion_no_genera_fill() -> None:
    broker, _, costs = make()
    broker.submit(verdict(AAPL, Direction.FLAT, 0), at(0))
    assert broker.fills(at(1)) == []
    assert broker.pending_orders == ()
    assert costs.calls == []
    assert broker.state(at(1)).cash == CASH


def test_block_no_hace_nada() -> None:
    broker, reader, costs = make()
    broker.submit(verdict(AAPL, Direction.LONG, 10, decision=RiskDecision.BLOCK), at(0))
    assert broker.pending_orders == ()
    assert broker.fills(at(1)) == []
    assert costs.calls == []
    state = broker.state(at(1))
    assert (state.cash, state.equity, state.positions) == (CASH, CASH, ())


def test_block_no_impide_una_orden_posterior() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 10, decision=RiskDecision.BLOCK), at(0))
    broker.submit(verdict(AAPL, Direction.LONG, 2), at(0))
    (fill,) = broker.fills(at(1))
    assert fill.quantity == 2


def test_reduce_ejecuta_la_cantidad_aprobada() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 4, decision=RiskDecision.REDUCE), at(0))
    (fill,) = broker.fills(at(1))
    assert fill.quantity == 4


def test_cantidad_cero_aprobada_no_hace_nada() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 0), at(0))
    assert broker.pending_orders == ()


def test_segunda_orden_con_una_pendiente_se_ignora(caplog: pytest.LogCaptureFixture) -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    with caplog.at_level(logging.WARNING):
        broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    assert "pendiente" in caplog.text
    (fill,) = broker.fills(at(1))
    assert fill.quantity == 10
    broker.submit(verdict(AAPL, Direction.FLAT, 0), at(1))  # tras ejecutarse, se puede volver a enviar
    assert len(broker.fills(at(2))) == 1


def _broker_con_entrada_pendiente() -> SimBroker:
    """10 AAPL comprados y una ampliación de 5 pendiente porque la vela 2 se publica un día tarde."""
    bars = [
        bar(AAPL, 0, open_=100.0, close=100.0),
        bar(AAPL, 1, open_=100.0, close=100.0),
        bar(AAPL, 2, open_=100.0, close=90.0, delay=DAY),
        bar(AAPL, 3, open_=80.0, close=70.0),
    ]
    broker = SimBroker(SpyReader({AAPL: bars}), FakeCosts(rate=0.0, fixed=0.0), initial_cash=CASH, broker_stops=False)
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(1))
    assert broker.fills(at(2)) == []  # la vela 2 aún no se conoce
    return broker


def test_flat_anula_la_entrada_pendiente_y_cierra() -> None:
    broker = _broker_con_entrada_pendiente()
    broker.submit(verdict(AAPL, Direction.FLAT, 10), at(2))
    assert [order.proposal.direction for order in broker.pending_orders] == [Direction.FLAT]
    broker.submit(verdict(AAPL, Direction.FLAT, 10), at(2))  # un segundo FLAT no se duplica
    assert len(broker.pending_orders) == 1
    (fill,) = broker.fills(at(3))
    assert (fill.quantity, fill.price) == (-10, 80.0)  # vela 3: primera con cierre posterior al FLAT
    assert broker.state(at(3)).positions == ()


def test_kill_switch_anula_entradas_pendientes_pero_no_cierres() -> None:
    broker = _broker_con_entrada_pendiente()
    broker.submit(verdict(MSFT, Direction.FLAT, 1), at(2))  # sin velas: se queda pendiente
    broker.configure(allocated_capital=CASH, kill_switch_active=True)
    assert [order.proposal.direction for order in broker.pending_orders] == [Direction.FLAT]
    assert broker.fills(at(3)) == []
    assert broker.state(at(3)).positions[0].quantity == 10


def test_ordenes_de_varios_activos_en_la_misma_vela() -> None:
    bars = {AAPL: AAPL_BARS, MSFT: series(MSFT, [(50.0, 50.0), (51.0, 52.0), (53.0, 53.0)])}
    broker, _, _ = make(bars)
    broker.submit(verdict(MSFT, Direction.LONG, 3), at(0))
    broker.submit(verdict(AAPL, Direction.LONG, 2), at(0))
    fills = broker.fills(at(1))
    assert [(f.instrument, f.quantity, f.price) for f in fills] == [(MSFT, 3, 51.0), (AAPL, 2, 103.0)]
    state = broker.state(at(1))
    assert [p.instrument for p in state.positions] == [AAPL, MSFT]  # orden estable por símbolo
    assert state.equity == pytest.approx(state.cash + 2 * 104.0 + 3 * 52.0)


# ---------------------------------------------------------------------------------------------- cortos y costes


def test_corto_y_cierre() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.SHORT, 10), at(2))
    (sell,) = broker.fills(at(3))
    assert (sell.quantity, sell.price) == (-10, 106.0)
    state = broker.state(at(3))
    (pos,) = state.positions
    assert (pos.quantity, pos.avg_price, pos.last_price) == (-10, 106.0, 102.0)
    assert state.cash == pytest.approx(CASH + 1060.0 - cost(10, 106.0))
    assert state.equity == pytest.approx(CASH + 10 * (106.0 - 102.0) - cost(10, 106.0))  # el corto gana

    broker.submit(verdict(AAPL, Direction.FLAT, 10), at(3))
    (cover,) = broker.fills(at(4))
    assert (cover.quantity, cover.price) == (10, 101.0)
    final = broker.state(at(4))
    assert final.positions == ()
    assert final.equity == pytest.approx(CASH + 10 * (106.0 - 101.0) - cost(10, 106.0) - cost(10, 101.0))


def test_ida_y_vuelta_al_mismo_precio_pierde_exactamente_los_costes() -> None:
    flat = series(AAPL, [(100.0, 100.0)] * 4)
    broker, _, _ = make({AAPL: flat}, FakeCosts(rate=0.002, fixed=0.5))
    broker.submit(verdict(AAPL, Direction.LONG, 7), at(0))
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.FLAT, 7), at(1))
    fills = broker.fills(at(2))
    total_costs = sum(f.costs for f in broker.fill_history)
    assert len(fills) == 1
    assert total_costs == pytest.approx(2 * (0.5 + 0.002 * 700))
    assert broker.state(at(2)).equity == pytest.approx(CASH - total_costs)


def test_costes_negativos_del_estimador_fallan() -> None:
    broker, _, _ = make(costs=FakeCosts(rate=0.0, fixed=-1.0))
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(0))
    with pytest.raises(ValueError, match="negativos"):
        broker.fills(at(1))


def test_estimador_recibe_cantidad_con_signo() -> None:
    """S8: positiva = compra, negativa = venta (el impuesto de compra solo se cobra en compras)."""
    broker, _, costs = make()
    broker.submit(verdict(AAPL, Direction.SHORT, 3), at(0))
    broker.fills(at(1))
    assert costs.calls == [(AAPL, -3, 103.0)]


def test_cripto_fraccionaria_cierra_sin_residuo() -> None:
    btc = series(BTC, [(40_000.0, 40_000.0), (40_100.0, 40_200.0), (39_900.0, 39_800.0)])
    broker, _, _ = make({BTC: btc})
    broker.submit(verdict(BTC, Direction.LONG, 0.1 + 0.2), at(0))  # 0.30000000000000004
    broker.fills(at(1))
    broker.submit(verdict(BTC, Direction.FLAT, 0.3), at(1))
    (fill,) = broker.fills(at(2))
    assert fill.quantity == -(0.1 + 0.2)
    assert broker.state(at(2)).positions == ()


def test_ampliar_promedia_y_reducir_mantiene_precio_medio() -> None:
    # el riesgo no permite ampliar ni reducir parcialmente, pero la contabilidad debe aguantarlo
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))  # 10 @ 103
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(1))
    broker.fills(at(2))  # 10 @ 105
    (pos,) = broker.state(at(2)).positions
    assert pos.quantity == 20
    assert pos.avg_price == pytest.approx(104.0)
    broker.submit(verdict(AAPL, Direction.SHORT, 5), at(2))
    broker.fills(at(3))  # vende 5 @ 106
    (pos,) = broker.state(at(3)).positions
    assert pos.quantity == 15
    assert pos.avg_price == pytest.approx(104.0)
    broker.submit(verdict(AAPL, Direction.SHORT, 20), at(3))
    broker.fills(at(4))  # vende 20 @ 101: se da la vuelta a corto de 5
    (pos,) = broker.state(at(4)).positions
    assert (pos.quantity, pos.avg_price) == (-5, 101.0)


# ---------------------------------------------------------------------------------------------- equity, pico, día


def test_pico_y_equity_de_inicio_de_dia_utc() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 50), at(0))
    broker.fills(at(1))
    s1 = broker.state(at(1))  # primer state del día de la vela 1
    assert s1.day_start_equity == s1.equity
    assert s1.peak_equity == s1.equity == pytest.approx(CASH + 50 * (104.0 - 103.0) - cost(50, 103.0))

    s2 = broker.state(at(2))  # sube a 106
    assert s2.peak_equity == s2.equity > s1.equity
    assert s2.day_start_equity == s1.equity  # base del día = último state del día anterior

    s3 = broker.state(at(3))  # cae a 102
    assert s3.peak_equity == s2.equity
    assert s3.drawdown == pytest.approx(1 - s3.equity / s2.equity)

    assert s3.day_start_equity == s2.equity
    assert s3.daily_loss == pytest.approx((s2.equity - s3.equity) / CASH)

    # un segundo state el mismo día UTC (más tarde) no cambia la equity de inicio de día
    later = broker.state(at(3) + timedelta(hours=2))
    assert later.day_start_equity == s2.equity
    # justo después de medianoche UTC empieza un día nuevo
    midnight = datetime(at(4).year, at(4).month, at(4).day, tzinfo=UTC) + timedelta(seconds=1)
    s4 = broker.state(midnight)
    assert s4.day_start_equity == later.equity == s4.equity  # la vela 4 aún no ha cerrado: mismo precio


def test_perdida_diaria_con_un_solo_state_por_dia() -> None:
    """Con velas diarias el motor pide un ``state`` al día: la pérdida del día (gap + sesión) debe verse."""
    bars = series(AAPL, [(100.0, 100.0), (100.0, 100.0), (80.0, 79.0), (79.0, 79.0)])
    broker, _, _ = make({AAPL: bars})
    broker.state(at(0))
    broker.submit(verdict(AAPL, Direction.LONG, 50), at(0))
    broker.fills(at(1))
    s1 = broker.state(at(1))
    broker.fills(at(2))
    s2 = broker.state(at(2))  # el valor cae de 100 a 79 entre un state y el siguiente
    assert s2.day_start_equity == s1.equity
    assert s2.daily_loss == pytest.approx(50 * 21 / CASH)
    assert s2.daily_loss > 0.02  # el límite por defecto (2 %) ya salta
    s3 = broker.state(at(3))  # día sin cambios: la pérdida diaria vuelve a 0
    assert s3.daily_loss == 0.0


def test_la_perdida_diaria_bloquea_entradas_en_el_riesgo_real() -> None:
    from risk.costs import CostModel
    from risk.limits import load_risk_limits
    from risk.risk_engine import RiskEngine

    # 50 × (100 → 94) = −300 (−3 %): pasa del 2 % diario pero no llega al 10 % de drawdown
    bars = series(AAPL, [(100.0, 100.0), (100.0, 100.0), (95.0, 94.0)])
    broker, _, _ = make({AAPL: bars})
    broker.state(at(0))
    broker.submit(verdict(AAPL, Direction.LONG, 50), at(0))
    broker.fills(at(1))
    broker.state(at(1))
    broker.fills(at(2))
    state = broker.state(at(2))
    proposal = verdict(MSFT, Direction.LONG, 1, now=at(2)).proposal
    risk = RiskEngine(load_risk_limits(), CostModel.from_config())
    result = risk.evaluate(proposal, state, 100.0, at(2))
    assert result.decision is RiskDecision.BLOCK
    assert result.checks["daily_loss"]
    assert not result.checks["drawdown"] and not result.checks["kill_switch"]


def test_tras_una_parada_larga_la_perdida_no_cuenta_como_del_dia() -> None:
    bars = series(AAPL, [(100.0, 100.0)] * 2 + [(90.0, 90.0)] * 9)
    broker, _, _ = make({AAPL: bars})
    broker.state(at(0))
    broker.submit(verdict(AAPL, Direction.LONG, 50), at(0))
    broker.fills(at(1))
    broker.state(at(1))
    broker.fills(at(10))
    late = broker.state(at(10))  # 9 días sin state: la caída no es de hoy
    assert late.day_start_equity == late.equity
    weekend = broker.state(at(10) + 3 * DAY)  # hueco de 3 días (fin de semana): sí cuenta
    assert weekend.day_start_equity == late.equity


def test_dia_utc_aunque_now_llegue_en_otra_zona() -> None:
    from zoneinfo import ZoneInfo

    madrid = ZoneInfo("Europe/Madrid")
    broker = SimBroker(SpyReader({}), FakeCosts(), initial_cash=CASH)
    # 23:30 en Madrid del día 6 = 22:30 UTC del día 6; 00:30 Madrid del 7 = 23:30 UTC del 6 (mismo día UTC)
    broker.state(datetime(2025, 1, 6, 23, 30, tzinfo=madrid))
    broker.state(datetime(2025, 1, 7, 0, 30, tzinfo=madrid))
    assert len({d.astimezone(UTC).date() for d, _ in broker.equity_curve}) == 1


def test_configure_fija_capital_y_kill_switch_sin_tocar_el_cash() -> None:
    broker, _, _ = make()
    broker.configure(allocated_capital=5_000.0, kill_switch_active=True)
    state = broker.state(at(0))
    assert (state.allocated_capital, state.kill_switch_active, state.cash) == (5_000.0, True, CASH)
    broker.configure(allocated_capital=5_000.0, kill_switch_active=False)
    assert broker.state(at(0)).kill_switch_active is False
    with pytest.raises(ValueError):
        broker.configure(allocated_capital=0.0, kill_switch_active=False)


def test_curva_de_equity_un_punto_por_instante() -> None:
    broker, _, _ = make()
    broker.state(at(0))
    broker.state(at(0))
    broker.state(at(1))
    curve = broker.equity_curve
    assert [d for d, _ in curve] == [at(0), at(1)]
    curve.clear()  # es una copia
    assert len(broker.equity_curve) == 2


def test_last_price_sin_vela_nueva_conserva_el_anterior() -> None:
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 1), at(3))
    broker.fills(at(4))
    s = broker.state(at(30))  # muchas velas después sin datos nuevos
    (pos,) = s.positions
    assert pos.last_price == 100.0


# ---------------------------------------------------------------------------------------------- invariantes


def test_invariante_contable_con_operaciones_aleatorias() -> None:
    """equity = cash inicial + Σ q·(último precio − precio de ejecución) − Σ costes, en cada paso."""
    rng = random.Random(1234)
    instruments = (AAPL, MSFT, BTC)
    data: dict[Instrument, list[Bar]] = {}
    for inst in instruments:
        price = 100.0
        rows: list[tuple[float, float]] = []
        for _ in range(120):
            open_ = price * (1 + rng.gauss(0, 0.01))
            close = open_ * (1 + rng.gauss(0, 0.02))
            rows.append((open_, close))
            price = close
        data[inst] = series(inst, rows)
    broker, _, _ = make(data, FakeCosts(rate=0.0007, fixed=0.3))
    submitted: dict[Instrument, datetime] = {}

    for i in range(120):
        now = at(i)
        new_fills = broker.fills(now)
        # nunca se ejecuta en una vela que no fuera estrictamente posterior al envío ni futura
        assert all(submitted[f.instrument] < f.filled_at <= now for f in new_fills)
        state = broker.state(now)
        held = {p.instrument: p for p in state.positions}
        for inst in instruments:
            roll = rng.random()
            if inst in held and roll < 0.2:
                before = broker.pending_orders
                broker.submit(verdict(inst, Direction.FLAT, abs(held[inst].quantity)), now)
                if broker.pending_orders != before:  # aceptada (no ignorada por duplicada)
                    submitted[inst] = now
            elif inst not in held and roll < 0.3:
                qty = round(rng.uniform(0.1, 5), 3) if inst is BTC else float(rng.randint(1, 20))
                side = Direction.LONG if rng.random() < 0.6 else Direction.SHORT
                before = broker.pending_orders
                broker.submit(verdict(inst, side, qty), now)
                if broker.pending_orders != before:  # aceptada (no ignorada por duplicada)
                    submitted[inst] = now

        # comprobación independiente a partir del historial de ejecuciones
        last = {inst: [b for b in data[inst] if b.available_at <= now][-1].close for inst in instruments}
        expected = CASH + sum(f.quantity * (last[f.instrument] - f.price) - f.costs for f in broker.fill_history)
        assert state.equity == pytest.approx(expected, rel=1e-12, abs=1e-6)
        net = {inst: sum(f.quantity for f in broker.fill_history if f.instrument == inst) for inst in instruments}
        for inst in instruments:
            q = held[inst].quantity if inst in held else 0.0
            assert q == pytest.approx(net[inst], abs=1e-9)
        assert state.peak_equity >= state.equity
        assert state.peak_equity >= CASH

    assert len(broker.fill_history) > 30  # el test ejercitó de verdad la contabilidad


def test_resultados_reproducibles() -> None:
    def run() -> list[tuple[datetime, float]]:
        broker, _, _ = make()
        broker.submit(verdict(AAPL, Direction.LONG, 3), at(0))
        for i in range(1, 5):
            broker.fills(at(i))
            broker.state(at(i))
            if i == 2:
                broker.submit(verdict(AAPL, Direction.FLAT, 3), at(i))
        return broker.equity_curve

    assert run() == run()


# ---------------------------------------------------------------------------------------------- con el lector real


def test_con_point_in_time_reader_real() -> None:
    store = BarStore(MemoryBackend())
    delayed = [bar(AAPL, i, open_=100.0 + i, close=100.5 + i, delay=timedelta(hours=1)) for i in range(5)]
    store.write(delayed)
    broker = SimBroker(PointInTimeReader(store), FakeCosts(), initial_cash=CASH)
    broker.submit(verdict(AAPL, Direction.LONG, 2), at(0) + timedelta(hours=1))
    assert broker.fills(at(1)) == []  # vela 1 aún no publicada
    (fill,) = broker.fills(at(1) + timedelta(hours=1))
    assert (fill.filled_at, fill.price) == (at(1), 101.0)
    (pos,) = broker.state(at(1) + timedelta(hours=1)).positions
    assert pos.last_price == 101.5


# ---------------------------------------------------------------------------------------------- revisión


def test_con_kill_switch_activo_submit_ignora_entradas_nuevas_pero_no_los_flat() -> None:
    """Segunda barrera tras risk/ (como ``IbkrBroker``): con el kill-switch activo no entra nada nuevo."""
    broker, _, _ = make()
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(0))
    broker.fills(at(1))
    broker.configure(allocated_capital=CASH, kill_switch_active=True)
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(1))
    broker.submit(verdict(MSFT, Direction.SHORT, 5), at(1))
    assert broker.pending_instruments() == frozenset()
    broker.submit(verdict(AAPL, Direction.FLAT, 5), at(1))
    assert [order.proposal.direction for order in broker.pending_orders] == [Direction.FLAT]
    assert [f.quantity for f in broker.fills(at(2))] == [-5.0]


def test_costes_no_finitos_lanzan_error_en_vez_de_envenenar_la_cuenta() -> None:
    class NanCosts(FakeCosts):
        def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
            return float("nan")

    broker, _, _ = make(costs=NanCosts())
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(0))
    with pytest.raises(ValueError, match="no finitos"):
        broker.fills(at(1))
    assert broker.state(at(1)).cash == CASH


def test_error_a_mitad_de_fills_no_pierde_ejecuciones_ni_ordenes() -> None:
    """Si una ejecución falla, lo ya ejecutado se entrega en el siguiente ``fills`` y lo demás sigue pendiente."""

    class FailOnce(FakeCosts):
        def __init__(self) -> None:
            super().__init__()
            self.fail = True

        def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
            if instrument == MSFT and self.fail:
                self.fail = False
                raise ConnectionError("estimador caído")
            return super().estimate(instrument, quantity, price)

    data = {AAPL: AAPL_BARS, MSFT: series(MSFT, [(50.0, 50.0), (51.0, 51.0), (52.0, 52.0)])}
    broker, _, _ = make(data, FailOnce())
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(0))
    broker.submit(verdict(MSFT, Direction.LONG, 2), at(0))
    with pytest.raises(ConnectionError):
        broker.fills(at(1))
    assert [v.proposal.instrument for v in broker.pending_orders] == [MSFT]
    fills = broker.fills(at(1))
    assert [(f.instrument, f.quantity) for f in fills] == [(AAPL, 5.0), (MSFT, 2.0)]
    assert broker.fills(at(1)) == []
    assert len(broker.fill_history) == 2
