"""El director con ML aprende antes (sombras, encogimiento, reentreno por operaciones) sin decidir peor."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from core.contracts import (
    AssetClass,
    Bar,
    DecisionRecord,
    Direction,
    Fill,
    Instrument,
    RiskDecision,
    RiskVerdict,
    TradeProposal,
)
from engine.journal import JsonlJournal
from engine.live import auto_retrain
from portfolio.ml_weights import MLConfig, retrain, shadow_samples, shrink_factor
from tests.test_portfolio_ml_weights import SPY, T0, cfg, signal, world
from validation.trial_registry import TrialRegistry

HOUR = timedelta(hours=1)


class FakeReader:
    """Velas horarias point-in-time: solo devuelve las que ya se conocían en ``as_of``."""

    def __init__(self, bars: list[Bar]) -> None:
        self.bars = bars

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        known = [b for b in self.bars if b.instrument == instrument and b.available_at <= as_of]
        return known[-count:]


def hourly(start: datetime, closes: list[float], instrument: Instrument = SPY) -> list[Bar]:
    """Velas de 1 h: la i-ésima cierra en ``start + (i+1) h``, abre al cierre anterior."""
    out: list[Bar] = []
    prev = closes[0]
    for i, c in enumerate(closes):
        ts = start + (i + 1) * HOUR
        out.append(Bar(instrument, ts, ts, prev, max(prev, c), min(prev, c), c, 1000.0))
        prev = c
    return out


def blocked(at: datetime, sigs: list[str], direction: Direction = Direction.LONG, stop: float = 0.01) -> DecisionRecord:
    signals = [signal(s, direction, at) for s in sigs]
    proposal = TradeProposal(SPY, at, direction, 0.6, 0.01, stop, tuple(signals), "test")
    return DecisionRecord(at, RiskVerdict(proposal, RiskDecision.BLOCK, 0.0, ("volatilidad",), 1.0), "paper")


def shadow_cfg(**kw: object) -> MLConfig:
    base: dict[str, object] = {"shadow_weight": 0.5, "shadow_max_bars": 5, "shadow_cost_fraction": 0.0}
    base.update(kw)
    return MLConfig(**base)  # type: ignore[arg-type]


def test_sombra_gana_si_toca_el_objetivo_y_usa_su_peso() -> None:
    bars = hourly(T0, [100, 100, 101, 102.5, 103, 103])  # objetivo 2R = +2 % → 102 en la vela 3
    d = blocked(T0 + HOUR, ["good"])
    out = shadow_samples([d], [], FakeReader(bars), shadow_cfg(), T0 + 10 * HOUR)
    assert len(out) == 1
    s = out[0]
    assert s.shadow and s.weight == 0.5 and s.won and s.votes == {"good": 0.8}
    assert s.net_pnl > 0 and s.closed_at == T0 + 4 * HOUR


def test_sombra_no_lee_el_futuro() -> None:
    bars = hourly(T0, [100, 100, 100.2, 100.1, 99.0])
    d = blocked(T0 + HOUR, ["good"])
    # A las 3 h solo se conocen 2 velas después de decidir y no ha saltado ninguna barrera → aún no cuenta.
    assert shadow_samples([d], [], FakeReader(bars), shadow_cfg(), T0 + 3 * HOUR) == []
    # Más tarde, con el stop (−1 % → 99) ya tocado, sí: pierde.
    late = shadow_samples([d], [], FakeReader(bars), shadow_cfg(), T0 + 6 * HOUR)
    assert len(late) == 1 and not late[0].won


def test_vela_en_curso_al_decidir_no_sirve_de_entrada() -> None:
    bars = hourly(T0, [96, 100, 100, 100, 100, 100, 100, 100])
    # Decide a mitad de la 2.ª vela (abrió a 96 antes de decidir y sube a 100: con ella sería un +4 % falso).
    # La entrada es la apertura de la 3.ª (100) y el precio ya no se mueve: cierre por tiempo plano.
    d = blocked(T0 + 90 * timedelta(minutes=1), ["good"])
    out = shadow_samples([d], [], FakeReader(bars), shadow_cfg(), T0 + 20 * HOUR)
    assert len(out) == 1 and out[0].net_pnl == 0.0


def test_una_sombra_a_la_vez_y_nunca_sobre_operaciones_reales() -> None:
    bars = hourly(T0, [100] + [100.5] * 3 + [103] * 20)
    repeated = [blocked(T0 + i * HOUR, ["good"]) for i in range(1, 4)]  # la misma idea en 3 pasos seguidos
    out = shadow_samples(repeated, [], FakeReader(bars), shadow_cfg(), T0 + 30 * HOUR)
    assert len(out) == 1
    fills = [Fill(SPY, T0 + 2 * HOUR, 1.0, 100.0, 0.0)]  # posición real abierta desde las 2 h
    assert shadow_samples(repeated, fills, FakeReader(bars), shadow_cfg(), T0 + 30 * HOUR) == []
    assert shadow_samples(repeated, [], FakeReader(bars), shadow_cfg(shadow_weight=0.0), T0 + 30 * HOUR) == []


def test_reentrena_al_llegar_operaciones_nuevas_sin_esperar_al_ciclo(tmp_path: Path) -> None:
    d, f = world(200)
    now = T0 + timedelta(days=300)
    c = cfg(tmp_path, retrain_every_trades=10)
    first = retrain(d, f, c, now).model
    assert first is not None
    assert retrain(d, f, c, now + timedelta(days=3)).model is None  # 1 operación nueva: aún no
    again = retrain(d, f, c, now + timedelta(days=30))  # ~10 nuevas, mucho antes de 63 días
    assert again.model is not None and again.model.version == first.version + 1, again.message


def test_encogimiento_acerca_los_pesos_a_1_con_pocas_operaciones(tmp_path: Path) -> None:
    d, f = world(200)
    now = T0 + timedelta(days=700)
    plain = retrain(d, f, cfg(tmp_path / "a"), now).model
    shrunk = retrain(d, f, cfg(tmp_path / "b", shrink_trades=200), now).model
    assert plain is not None and shrunk is not None and plain.approved and shrunk.approved
    assert 1.0 < shrunk.weights["good"] < plain.weights["good"]
    assert shrink_factor(20, MLConfig(shrink_trades=20)) == 0.5 and shrink_factor(20, MLConfig()) == 1.0


def _shadow_world(n: int, seed: int = 7) -> tuple[list[DecisionRecord], list[Bar]]:
    """Propuestas bloqueadas cada 10 h: ``good`` acierta el 85 %, ``noise`` vota al azar."""
    rng = random.Random(seed)
    decisions: list[DecisionRecord] = []
    closes: list[float] = []
    for i in range(n):
        up = rng.random() < 0.5
        good = Direction.LONG if (up == (rng.random() < 0.85)) else Direction.SHORT
        noise = rng.choice([Direction.LONG, Direction.SHORT])
        at = T0 + (10 * i + 1) * HOUR
        sigs = [signal("good", good, at), signal("noise", noise, at)]
        proposal = TradeProposal(SPY, at, Direction.LONG, 0.6, 0.01, 0.01, tuple(sigs), "test")
        decisions.append(DecisionRecord(at, RiskVerdict(proposal, RiskDecision.BLOCK, 0.0, ("cupo",), 1.0), "paper"))
        closes += [100.0, 100.0, 103.0 if up else 97.0] + [100.0] * 7
    return decisions, hourly(T0, closes)


def test_las_sombras_de_un_activo_no_dependen_de_los_demas() -> None:
    """Se etiquetan activo por activo, leyendo una sola vez las velas de cada uno; salen en orden de cierre."""
    msft = Instrument("MSFT", AssetClass.STOCK)
    first, bars = _shadow_world(20)
    second = [
        replace(d, verdict=replace(d.verdict, proposal=replace(d.verdict.proposal, instrument=msft))) for d in first
    ]
    now = T0 + timedelta(days=200)
    asked: list[Instrument] = []

    class Reader(FakeReader):
        def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
            asked.append(instrument)
            return super().latest(instrument, as_of=as_of, count=count)

    alone = shadow_samples(first, [], FakeReader(bars), shadow_cfg(), now)
    everything = Reader([*bars, *(replace(b, instrument=msft) for b in bars)])
    both = shadow_samples([*second, *first], [], everything, shadow_cfg(), now)
    assert alone and [s for s in both if s.instrument == SPY] == alone
    assert [replace(s, instrument=SPY) for s in both if s.instrument == msft] == alone
    assert [s.closed_at for s in both] == sorted(s.closed_at for s in both)
    assert sorted(i.symbol for i in asked) == ["MSFT", "SPY"]


def test_sombras_no_cuentan_para_el_minimo_ni_para_el_registro(tmp_path: Path) -> None:
    sd, bars = _shadow_world(150)
    now = T0 + timedelta(days=200)
    c = cfg(tmp_path, shadow_weight=0.5, shadow_max_bars=5, shadow_cost_fraction=0.0, embargo_days=0)
    shadows = shadow_samples(sd, [], FakeReader(bars), c, now)
    assert len(shadows) == 150
    # Sin operaciones reales, las sombras solas no arrancan el aprendizaje.
    assert retrain([], [], c, now, shadows=shadows).model is None
    d, f = world(45)
    reg = TrialRegistry(tmp_path / "r.jsonl")
    result = retrain(d, f, c, now + timedelta(days=200), shadows=shadows, registry=reg)
    model = result.model
    assert model is not None and model.n_trades == 45 and model.n_shadow == 150, result.message
    assert model.approved and model.weights["good"] > model.weights["noise"]


def test_auto_retrain_del_motor(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    journal = JsonlJournal(path)
    d, f = world(60)
    for rec in d:
        journal.record(rec)
    for fill in f:
        journal.record_fill(fill, "paper")
    reader = FakeReader([])
    now = T0 + timedelta(days=400)
    c = cfg(tmp_path, auto_retrain=True, shadow_weight=0.5)
    assert auto_retrain(path, reader, now, cfg(tmp_path)) is None  # apagado por defecto
    msg = auto_retrain(path, reader, now, c)
    assert msg is not None and msg.startswith("ML: v1"), msg
    assert (tmp_path / "m.json").exists()
    broken = tmp_path / "roto.jsonl"
    broken.write_text("no es json\ntampoco\n", encoding="utf-8")
    failed = auto_retrain(broken, reader, now, c)  # nunca lanza: el motor sigue
    assert failed is not None and "reentreno fallido" in failed


def test_el_motor_no_aprende_de_lo_decidido_con_otras_velas(tmp_path: Path) -> None:
    """Con el bot en velas de 1 día: ni operaciones ni sombras de antes, que se etiquetarían con velas de 1 día."""
    path = tmp_path / "journal.jsonl"
    d, f = world(60)
    old, new = JsonlJournal(path), JsonlJournal(path, frame_of=lambda _i: "1d")
    for rec in [*d, blocked(T0 + timedelta(days=200), ["good"])]:
        old.record(rec)
    for fill in f:
        old.record_fill(fill, "paper")
    asked: list[datetime] = []

    class Reader(FakeReader):
        def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
            asked.append(as_of)
            return super().latest(instrument, as_of=as_of, count=count)

    now = T0 + timedelta(days=400)
    c = cfg(tmp_path, auto_retrain=True, shadow_weight=0.5, daily=True)
    nothing = "ML: solo 0 operaciones cerradas con velas de 1 día (mínimo 40)"
    assert auto_retrain(path, Reader([]), now, c) == nothing and asked == []
    new.record(blocked(T0 + timedelta(days=300), ["good"]))
    assert auto_retrain(path, Reader([]), now, c) == nothing and asked == [now]


def weekdays(closes: list[float]) -> list[Bar]:
    """Velas diarias de bolsa desde el lunes 8 de enero de 2024: cierran a las 21:00 y se conocen a las 22:00."""
    out: list[Bar] = []
    prev, day = closes[0], T0.replace(day=8, hour=21)
    for c in closes:
        out.append(Bar(SPY, day, day + HOUR, prev, max(prev, c), min(prev, c), c, 1000.0))
        prev, day = c, day + timedelta(days=3 if day.weekday() == 4 else 1)
    return out


def test_con_velas_diarias_la_sombra_entra_en_la_apertura_siguiente() -> None:
    """La vela diaria abre con la sesión, no 24 h antes de cerrar: lo decidido a las 22:00 entraba un día tarde."""
    bars = weekdays([100, 100, 103, 103, 103, 103, 103, 103])  # el miércoles abre a 100 y sube a 103
    tuesday = blocked(bars[1].available_at, ["good"])  # stop 1 %, objetivo 2 %
    out = shadow_samples([tuesday], [], FakeReader(bars), shadow_cfg(), bars[-1].available_at)
    assert [(s.won, s.closed_at) for s in out] == [(True, bars[2].available_at)]
    during = blocked(bars[2].timestamp - 3 * HOUR, ["good"])  # con la sesión del miércoles ya empezada
    late = shadow_samples([during], [], FakeReader(bars), shadow_cfg(), bars[-1].available_at)
    assert [(s.won, s.closed_at) for s in late] == [(False, bars[7].available_at)]


def test_lo_decidido_el_viernes_y_abierto_el_lunes_no_cuenta_dos_veces() -> None:
    bars = weekdays([100, 100, 100, 100, 100, 103, 103, 103])
    friday = blocked(bars[4].available_at, ["good"])
    now = bars[-1].available_at
    assert len(shadow_samples([friday], [], FakeReader(bars), shadow_cfg(), now)) == 1
    monday = [Fill(SPY, bars[5].timestamp - 6.5 * HOUR, 1.0, 100.0, 0.0)]  # la orden, en la apertura
    assert shadow_samples([friday], monday, FakeReader(bars), shadow_cfg(), now) == []
    tuesday = [Fill(SPY, bars[6].timestamp - 6.5 * HOUR, 1.0, 103.0, 0.0)]  # otra idea, de otro día
    assert len(shadow_samples([friday], tuesday, FakeReader(bars), shadow_cfg(), now)) == 1


def test_ultima_vela_corta_de_la_sesion_no_deja_entrar_en_una_vela_ya_empezada() -> None:
    """La última vela de 1 h de la bolsa de EE. UU. dura 30 min: no puede fijar la duración de las demás."""
    day = T0.replace(hour=14, minute=30)
    bars: list[Bar] = []
    for d in range(3):
        opens = day + timedelta(days=d)
        ends = [opens + (i + 1) * HOUR for i in range(6)] + [opens + 6.5 * HOUR]
        for i, ts in enumerate(ends):
            first = d == 1 and i == 1  # la vela en curso al decidir abrió a 96; todo lo demás está a 100
            bars.append(Bar(SPY, ts, ts, 96.0 if first else 100.0, 100.0, 96.0 if first else 100.0, 100.0, 1000.0))
    decided = day + timedelta(days=1) + HOUR + timedelta(minutes=20)  # 20 min después de abrir la 2.ª vela
    out = shadow_samples([blocked(decided, ["good"])], [], FakeReader(bars), shadow_cfg(), day + timedelta(days=5))
    assert len(out) == 1 and out[0].net_pnl == 0.0
