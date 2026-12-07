"""Tests de ``events.fear`` (bloque C5): VIX alto → evento de miedo; normal → nada; sin leer el futuro."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
import yaml

from core.config import CONFIG_DIR
from core.contracts import AssetClass, Bar, Direction, Instrument, MarketEvent
from core.interfaces import EventSource
from data.config import EXAMPLE_CONFIG, load_data_config
from data.ingest import ingest
from data.models import RawBar
from data.sources.yahoo import daily_rows_to_raw
from data.store import BarStore, MemoryBackend, PointInTimeReader
from events.fear import CATEGORY, VIX, FearEventSource, FearParams, load_fear_params
from tests.helpers_events import ListReader, reader_with, us_business_days, vix_bars, vix_rows

PARAMS: dict[str, Any] = {
    "enter_level": 25.0,
    "exit_level": 22.0,
    "extreme_level": 40.0,
    "spike_window": 10,
    "full_rise": 0.5,
    "lookback_bars": 260,
    "max_staleness_days": 5,
    "confidence": 0.5,
    "min_plausible_level": 5.0,
    "max_plausible_level": 150.0,
    "official_close": {"timezone": "America/New_York", "time": "16:15"},
}

START = date(2026, 1, 5)  # lunes; enero = horario de invierno en EE. UU. (16:00 NY = 21:00 UTC)


def source_for(closes: list[float], start: date = START, **overrides: Any) -> tuple[FearEventSource, list[Bar]]:
    days = us_business_days(start, len(closes))
    bars = vix_bars(days, closes)
    return FearEventSource(reader_with(bars), {**PARAMS, **overrides}), bars


def after(bar: Bar, minutes: int = 0) -> datetime:
    return bar.available_at + timedelta(minutes=minutes)


def only(events: Any) -> MarketEvent:
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, MarketEvent)
    return event


# --- Contrato y configuración ----------------------------------------------------------------------------


def test_cumple_event_source_y_lee_la_config_de_ejemplo() -> None:
    source: EventSource = FearEventSource(reader_with([]))  # mypy comprueba el protocolo
    assert isinstance(source, FearEventSource)
    assert source.params == load_fear_params()
    # El ejemplo de config y estos tests usan los mismos valores (se lee el ejemplo aunque exista events.yaml).
    example = yaml.safe_load((CONFIG_DIR / "events.example.yaml").read_text(encoding="utf-8"))
    assert FearParams.from_mapping(example["fear_v1"]) == FearParams.from_mapping(PARAMS)


def test_instrumento_vix_coincide_con_la_ingesta_por_defecto() -> None:
    # python -m data.ingest --symbol ^VIX --asset index --source yahoo  → Instrument("^VIX", INDEX, "USD", None)
    assert Instrument("^VIX", AssetClass.INDEX, "USD", None) == VIX


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"exit_level": 26.0}, "exit_level"),
        ({"extreme_level": 25.0}, "enter_level < extreme_level"),
        ({"exit_level": 0.0}, "0 < exit_level"),
        ({"spike_window": 0}, "spike_window"),
        ({"full_rise": 0.0}, "full_rise"),
        ({"lookback_bars": 10}, "lookback_bars"),
        ({"max_staleness_days": 0}, "max_staleness_days"),
        ({"confidence": 1.5}, "confidence"),
        ({"min_plausible_level": 23.0}, "min_plausible_level"),
        ({"max_plausible_level": 40.0}, "max_plausible_level"),
        ({"spike_window": 2.5}, "entero"),
        ({"enter_level": True}, "número"),
        ({"enter_level": "25"}, "número"),
        ({"official_close": {"timezone": "America/New_York"}}, "official_close"),
        ({"max_staleness_days": float("inf")}, "finito"),  # antes pasaba y rompía timedelta en events()
        ({"max_staleness_days": float("nan")}, "finito"),
        ({"full_rise": float("inf")}, "finito"),  # antes pasaba: urgencia siempre 0
    ],
)
def test_parametros_invalidos_fallan_con_mensaje(override: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        FearParams.from_mapping({**PARAMS, **override})


def test_falta_un_parametro() -> None:
    raw = {k: v for k, v in PARAMS.items() if k != "exit_level"}
    with pytest.raises(ValueError, match="faltan parámetros exit_level"):
        FearEventSource(reader_with([]), raw)


def test_zona_horaria_inexistente_falla() -> None:
    with pytest.raises(Exception, match="Nowhere"):
        FearParams.from_mapping({**PARAMS, "official_close": {"timezone": "Mars/Nowhere", "time": "16:15"}})


def test_as_of_sin_zona_horaria_falla() -> None:
    source, _ = source_for([30.0])
    with pytest.raises(ValueError, match="zona horaria"):
        source.events(as_of=datetime(2026, 1, 6, 12, 0))


# --- VIX alto → evento; normal → nada ------------------------------------------------------------------


def test_vix_alto_da_evento_de_miedo() -> None:
    source, bars = source_for([15.0] * 10 + [31.0])
    event = only(source.events(as_of=after(bars[-1])))
    assert event.category == CATEGORY == "miedo"
    assert event.expected_direction is Direction.FLAT
    assert event.instruments == ()
    assert event.impact == pytest.approx((31 - 22) / (40 - 22))
    assert event.urgency == pytest.approx(1.0)  # 31 / 15 − 1 = +107 % > full_rise
    assert event.confidence == 0.5
    assert event.event_id == f"miedo:^VIX:{bars[-1].timestamp.date().isoformat()}"
    assert event.detected_at == bars[-1].available_at
    assert "VIX 31.00" in event.summary and "alto" in event.summary


def test_vix_normal_no_da_nada() -> None:
    source, bars = source_for([14.0, 15.0, 18.0, 20.0, 24.9, 19.0])
    for bar in bars:
        assert source.events(as_of=after(bar)) == []


def test_umbral_de_entrada_incluido() -> None:
    source, bars = source_for([20.0, 25.0])
    assert len(source.events(as_of=after(bars[-1]))) == 1
    source, bars = source_for([20.0, 24.99])
    assert source.events(as_of=after(bars[-1])) == []


def test_histeresis_mantiene_el_episodio_hasta_bajar_del_nivel_de_salida() -> None:
    closes = [18.0, 26.0, 23.0, 22.0, 21.9, 24.0, 25.0]
    expected = [False, True, True, True, False, False, True]
    source, bars = source_for(closes)
    seen = [bool(source.events(as_of=after(b))) for b in bars]
    assert seen == expected
    # en la meseta (23, 22) el evento sigue, con el impacto bajando y el episodio datado en su inicio
    held = only(source.events(as_of=after(bars[3])))
    assert held.impact == pytest.approx(0.0)
    assert f"episodio desde el {bars[1].timestamp.date().isoformat()}" in held.summary


def test_histeresis_desactivada_con_entrada_igual_a_salida() -> None:
    source, bars = source_for([26.0, 24.0], exit_level=25.0)
    assert source.events(as_of=after(bars[-1])) == []


def test_impacto_y_extremo() -> None:
    source, bars = source_for([30.0, 40.0, 82.69])
    assert only(source.events(as_of=after(bars[0]))).impact == pytest.approx(8 / 18)
    at_extreme = only(source.events(as_of=after(bars[1])))
    assert at_extreme.impact == 1.0 and "extremo" in at_extreme.summary
    assert only(source.events(as_of=after(bars[2]))).impact == 1.0


def test_urgencia_segun_la_velocidad_de_subida() -> None:
    # subida lenta: la media de las 10 previas está cerca del nivel → urgencia baja
    slow, bars = source_for([20.0 + 0.5 * i for i in range(11)])  # 20 … 25
    event = only(slow.events(as_of=after(bars[-1])))
    reference = sum(20.0 + 0.5 * i for i in range(10)) / 10
    assert event.urgency == pytest.approx((25.0 / reference - 1) / 0.5)
    assert 0 < event.urgency < 0.5
    # VIX bajando dentro del episodio → sin urgencia
    falling, bars = source_for([15.0] * 5 + [35.0, 33.0, 30.0, 28.0, 30.0, 29.0, 27.0])
    assert only(falling.events(as_of=after(bars[-1]))).urgency < only(falling.events(as_of=after(bars[5]))).urgency
    calm_after, bars = source_for([30.0] * 11)
    assert only(calm_after.events(as_of=after(bars[-1]))).urgency == 0.0


def test_urgencia_con_pocas_velas_previas() -> None:
    source, bars = source_for([30.0])  # sin historia: se usa el impacto
    event = only(source.events(as_of=after(bars[0])))
    assert event.urgency == event.impact
    assert "sin sesiones previas" in event.summary
    source, bars = source_for([20.0, 30.0])  # 1 previa: se mide contra ella
    assert only(source.events(as_of=after(bars[-1]))).urgency == pytest.approx(1.0)


def test_valores_siempre_dentro_del_rango_con_datos_aleatorios() -> None:
    rng = random.Random(7)
    closes = [min(140.0, max(6.0, 18 * rng.lognormvariate(0, 0.35))) for _ in range(300)]
    source, bars = source_for(closes)
    for bar in bars:
        for event in source.events(as_of=after(bar)):
            assert 0 <= event.impact <= 1 and 0 <= event.urgency <= 1
            assert event.detected_at <= after(bar)


# --- Point-in-time: nunca leer el futuro ---------------------------------------------------------------


def test_el_cierre_de_hoy_no_se_ve_antes_de_publicarse_invierno() -> None:
    # 2026-01-15 (EST): cierre 16:00 NY = 21:00 UTC; disponible a las 22:00 UTC (60 min de índices).
    source, bars = source_for([15.0] * 8 + [30.0], start=date(2026, 1, 5))
    today = bars[-1]
    assert today.timestamp == datetime(2026, 1, 15, 21, 0, tzinfo=UTC)
    assert today.available_at == datetime(2026, 1, 15, 22, 0, tzinfo=UTC)
    assert source.events(as_of=datetime(2026, 1, 15, 21, 59, 59, tzinfo=UTC)) == []
    assert source.events(as_of=datetime(2026, 1, 15, 21, 15, tzinfo=UTC)) == []  # ya cerró, aún no publicado
    assert len(source.events(as_of=datetime(2026, 1, 15, 22, 0, tzinfo=UTC))) == 1


def test_el_cierre_de_hoy_no_se_ve_antes_de_publicarse_verano_eeuu_e_invierno_europa() -> None:
    # 2026-03-10: EE. UU. ya está en verano (EDT) y Europa todavía no (cambia el 29 de marzo).
    # cierre 16:00 NY = 20:00 UTC = 21:00 Madrid; disponible a las 21:00 UTC.
    days = [date(2026, 3, 9), date(2026, 3, 10)]
    bars = vix_bars(days, [15.0, 30.0])
    assert bars[-1].timestamp == datetime(2026, 3, 10, 20, 0, tzinfo=UTC)
    source = FearEventSource(reader_with(bars), PARAMS)
    assert source.events(as_of=datetime(2026, 3, 10, 20, 59, tzinfo=UTC)) == []
    assert len(source.events(as_of=datetime(2026, 3, 10, 21, 0, tzinfo=UTC))) == 1


def test_nunca_antes_del_cierre_oficial_aunque_data_lo_marque_antes() -> None:
    # Un lector mal configurado da la vela por conocida a las 16:00 NY (antes del cierre oficial de las 16:15).
    ts = datetime(2026, 7, 1, 20, 0, tzinfo=UTC)  # 16:00 EDT
    early = Bar(VIX, ts, ts, 30.0, 30.0, 30.0, 30.0, 0.0)
    source = FearEventSource(reader_with([early]), PARAMS)
    assert source.events(as_of=datetime(2026, 7, 1, 20, 14, 59, tzinfo=UTC)) == []
    event = only(source.events(as_of=datetime(2026, 7, 1, 20, 15, tzinfo=UTC)))
    assert event.detected_at == datetime(2026, 7, 1, 20, 15, tzinfo=UTC)


def test_vela_fechada_a_medianoche_utc_no_adelanta_el_dato() -> None:
    # Convención "solo fecha" (00:00 UTC del día): el cierre real llega a las 16:15 NY de ese MISMO día.
    ts = datetime(2026, 1, 15, 0, 0, tzinfo=UTC)
    bar = Bar(VIX, ts, ts, 30.0, 30.0, 30.0, 30.0, 0.0)
    source = FearEventSource(reader_with([bar]), PARAMS)
    assert source.events(as_of=datetime(2026, 1, 15, 21, 14, tzinfo=UTC)) == []  # 16:14 EST
    assert len(source.events(as_of=datetime(2026, 1, 15, 21, 15, tzinfo=UTC))) == 1


def test_ignora_velas_del_futuro_aunque_el_lector_las_devuelva() -> None:
    bars = vix_bars(us_business_days(START, 3), [15.0, 15.0, 30.0])
    source = FearEventSource(ListReader(bars), PARAMS)
    assert source.events(as_of=after(bars[1])) == []
    assert len(source.events(as_of=after(bars[2]))) == 1


def test_anadir_datos_futuros_nunca_cambia_el_pasado() -> None:
    """Propiedad clave: el resultado en ``as_of`` es el mismo con el histórico completo que solo con lo conocido."""
    rng = random.Random(11)
    closes = [min(90.0, max(9.0, 19 * rng.lognormvariate(0, 0.4))) for _ in range(120)]
    days = us_business_days(START, len(closes), holidays=[date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3)])
    bars = vix_bars(days, closes)
    full = FearEventSource(reader_with(bars), PARAMS)
    probes = [b.timestamp + timedelta(hours=h) for b in bars for h in (-12, 0, 0.5, 1, 1.01, 30)]
    for as_of in probes:
        known = [b for b in bars if b.available_at <= as_of]
        partial = FearEventSource(reader_with(known), PARAMS)
        assert full.events(as_of=as_of) == partial.events(as_of=as_of)
        for event in full.events(as_of=as_of):
            assert event.detected_at <= as_of


def test_sin_estado_el_orden_de_las_consultas_no_importa() -> None:
    rng = random.Random(3)
    closes = [min(90.0, max(9.0, 19 * rng.lognormvariate(0, 0.4))) for _ in range(80)]
    source, bars = source_for(closes)
    times = [after(b, 5) for b in bars]
    forward = [source.events(as_of=t) for t in times]
    shuffled = list(enumerate(times))
    rng.shuffle(shuffled)
    for i, t in shuffled:
        assert source.events(as_of=t) == forward[i]


# --- Cripto, Europa, fines de semana y festivos --------------------------------------------------------


def test_cripto_el_fin_de_semana_usa_el_cierre_del_viernes() -> None:
    days = us_business_days(date(2026, 1, 12), 5)  # lunes 12 → viernes 16
    source = FearEventSource(reader_with(vix_bars(days, [15.0, 15.0, 15.0, 15.0, 32.0])), PARAMS)
    friday_id = "miedo:^VIX:2026-01-16"
    for as_of in (
        datetime(2026, 1, 17, 3, 0, tzinfo=UTC),  # sábado de madrugada
        datetime(2026, 1, 18, 23, 0, tzinfo=UTC),  # domingo por la noche
        datetime(2026, 1, 19, 8, 0, tzinfo=UTC),  # lunes 9:00 en Madrid (festivo MLK en EE. UU.)
        datetime(2026, 1, 20, 8, 0, tzinfo=UTC),  # martes por la mañana en Europa: sigue el del viernes
    ):
        assert only(source.events(as_of=as_of)).event_id == friday_id


def test_manana_europea_no_ve_el_cierre_de_hoy_en_eeuu() -> None:
    days = us_business_days(date(2026, 1, 12), 3)  # lun, mar, mié
    source = FearEventSource(reader_with(vix_bars(days, [15.0, 15.0, 32.0])), PARAMS)
    assert source.events(as_of=datetime(2026, 1, 14, 8, 0, tzinfo=UTC)) == []  # miércoles 9:00 Madrid
    assert source.events(as_of=datetime(2026, 1, 14, 16, 30, tzinfo=UTC)) == []  # cierre de Madrid
    assert len(source.events(as_of=datetime(2026, 1, 14, 22, 0, tzinfo=UTC))) == 1


def test_festivos_no_rompen_la_histeresis_ni_la_urgencia() -> None:
    # Acción de Gracias 2026 = jueves 26 de noviembre: sin vela ese día.
    thanksgiving = date(2026, 11, 26)
    days = us_business_days(date(2026, 11, 9), 14, holidays=[thanksgiving])
    assert thanksgiving not in days
    closes = [15.0] * 10 + [27.0, 24.0, 23.0, 30.0]
    source = FearEventSource(reader_with(vix_bars(days, closes)), PARAMS)
    wed, fri = days.index(date(2026, 11, 25)), days.index(date(2026, 11, 27))
    assert fri == wed + 1
    bars = vix_bars(days, closes)
    on_holiday = only(source.events(as_of=datetime(2026, 11, 26, 18, 0, tzinfo=UTC)))
    assert on_holiday.event_id == f"miedo:^VIX:{days[wed].isoformat()}"
    assert only(source.events(as_of=after(bars[fri]))).event_id == f"miedo:^VIX:{days[fri].isoformat()}"


def test_datos_viejos_dejan_el_evento_en_neutral() -> None:
    source, bars = source_for([15.0, 30.0])
    last = bars[-1]
    assert len(source.events(as_of=last.timestamp + timedelta(days=5))) == 1
    assert source.events(as_of=last.timestamp + timedelta(days=5, seconds=1)) == []


def test_sin_datos_no_hay_evento() -> None:
    assert FearEventSource(reader_with([]), PARAMS).events(as_of=datetime(2026, 1, 6, tzinfo=UTC)) == []
    source, bars = source_for([30.0])
    assert source.events(as_of=bars[0].timestamp - timedelta(days=1)) == []


def test_ignora_cierres_corruptos() -> None:
    source, bars = source_for([15.0, 30.0, 500.0])  # 500 es imposible: se ignora y manda el 30 anterior
    event = only(source.events(as_of=after(bars[-1])))
    assert event.event_id == f"miedo:^VIX:{bars[1].timestamp.date().isoformat()}"
    source, bars = source_for([15.0, 15.0, 1.0])  # 1 tampoco es plausible
    assert source.events(as_of=after(bars[-1])) == []
    source, bars = source_for([30.0, 1.0])  # el corrupto no "apaga" un episodio
    assert len(source.events(as_of=after(bars[-1]))) == 1


def test_ventana_de_reconstruccion_limitada() -> None:
    # Episodio que empezó antes de la ventana y sigue en la meseta: con lookback corto no se ve (lado neutral).
    closes = [30.0] + [23.0] * 15
    long_window, bars = source_for(closes, lookback_bars=260)
    assert len(long_window.events(as_of=after(bars[-1]))) == 1
    short_window, _ = source_for(closes, lookback_bars=11)
    assert short_window.events(as_of=after(bars[-1])) == []


def test_tuberia_completa_de_ingesta_con_la_config_real() -> None:
    """De filas tipo Yahoo a evento, pasando por ``data.ingest`` (limpieza, fechado y almacén)."""

    class FakeYahoo:
        name = "yahoo"

        def __init__(self, raw: list[RawBar]) -> None:
            self._raw = raw

        def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
            return [b for b in self._raw if start <= b.timestamp <= end]

    config = load_data_config(EXAMPLE_CONFIG)
    days = us_business_days(date(2026, 6, 1), 12)
    raw = daily_rows_to_raw(vix_rows(days, [16.0] * 11 + [33.0]), config.sessions.close_for(VIX))
    store = BarStore(MemoryBackend())
    # Descarga a mitad de la última sesión: esa vela aún no ha cerrado y la limpieza la descarta.
    during = datetime.combine(days[-1], time(17, 0), tzinfo=UTC)
    report = ingest(FakeYahoo(raw), VIX, raw[0].timestamp, raw[-1].timestamp, store, config, retrieved_at=during)
    assert report.cleaning.dropped_unclosed == 1
    source = FearEventSource(PointInTimeReader(store), PARAMS)
    assert source.events(as_of=datetime.combine(days[-1], time(23, 0), tzinfo=UTC)) == []
    # Nueva descarga tras el cierre: ahora sí aparece el miedo, cuando se publica.
    ingest(FakeYahoo(raw), VIX, raw[0].timestamp, raw[-1].timestamp, store, config, retrieved_at=during + timedelta(1))
    event = only(source.events(as_of=datetime.combine(days[-1], time(23, 0), tzinfo=UTC)))
    assert event.detected_at == datetime.combine(days[-1], time(21, 0), tzinfo=UTC)  # 16:00 EDT + 60 min


def test_parametros_no_finitos_tambien_al_crear_fearparams_a_mano() -> None:
    params = FearParams.from_mapping(PARAMS)
    fields = {f: getattr(params, f) for f in params.__slots__}
    with pytest.raises(ValueError, match="finito"):
        FearParams(**{**fields, "max_staleness_days": float("inf")})
