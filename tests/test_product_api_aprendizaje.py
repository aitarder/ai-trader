"""S7d: rutas /aprendizaje* (solo lectura) con archivos falsos: modelo, registro de pruebas, propuestas y diario."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from engine.journal import JsonlJournal
from portfolio.ml_weights import MLConfig, ModelStore, WeightModel, retrain
from product_api import aprendizaje
from tests.test_portfolio_ml_weights import T0, world
from validation.trial_registry import TrialRegistry

NOW = T0 + timedelta(days=700)


class Resp:
    def __init__(self, body: dict[str, Any]) -> None:
        self.status_code = 200
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


class Direct:
    """Misma interfaz mínima que el cliente de pruebas de FastAPI, llamando a las funciones sin servidor (así estos
    tests corren también sin ``fastapi`` instalado). Los tests de rutas reales están al final."""

    def __init__(self, tmp: Path, min_trades: int) -> None:
        self.tmp = tmp
        ml = MLConfig(model_path=tmp / "m.json", registry_path=tmp / "r.jsonl", min_trades=min_trades)
        self.src = aprendizaje.Sources(ml, tmp / "proposals.jsonl")

    def get(self, path: str, headers: Any = None) -> Resp:
        if path == "/aprendizaje":
            return Resp(aprendizaje.summary(self.src, self.tmp / "j.jsonl"))
        if path == "/aprendizaje/modelos":
            return Resp(aprendizaje.models_info(self.src.ml))
        if path == "/aprendizaje/pruebas":
            return Resp(aprendizaje.trials_info(self.src.ml.registry_path))
        if path == "/aprendizaje/propuestas":
            return Resp(aprendizaje.proposals_info(self.src.proposals_path))
        raise AssertionError(path)


def make(tmp: Path, *, min_trades: int = 40) -> Direct:
    return Direct(tmp, min_trades)


def write_journal(tmp: Path, n: int, *, start: datetime = T0, frame: str | None = None) -> None:
    """Añade al diario ``n`` operaciones cerradas, con sus velas apuntadas (``frame``) o sin ellas."""
    decisions, fills = world(n, start=start)
    j = JsonlJournal(tmp / "j.jsonl", frame_of=lambda _i: frame)
    for d in decisions:
        j.record(d)
    for f in fills:
        j.record_fill(f, "paper")
    j.close()


def model(version: int, trained: datetime, approved: bool, w: float) -> WeightModel:
    return WeightModel(
        version, trained, trained - timedelta(days=1), 120, {"good": w, "noise": 0.5} if approved else {}, approved,
        test_log_loss=0.60 if approved else 0.70, base_log_loss=0.69, notes="aprobado" if approved else "rechazado",
    )  # fmt: skip


def test_sin_nada_guardado_responde_vacio_y_claro(tmp_path: Path) -> None:
    c = make(tmp_path)
    r = c.get("/aprendizaje").json()
    assert r["modelo_en_uso"] is None and "sin ML" in r["aviso_sin_modelo"]
    assert r["proximo_reentreno"]["faltan_operaciones"] == 40 and not r["proximo_reentreno"]["toca_ya"]
    assert r["pruebas"]["n_pruebas"] == 0 and r["propuestas"]["total"] == 0
    assert r["acierto_mensual"] == {"meses": [], "estrategias": []}
    assert c.get("/aprendizaje/modelos").json()["versiones"] == []
    assert c.get("/aprendizaje/pruebas").json()["n_pruebas"] == 0
    assert c.get("/aprendizaje/propuestas").json()["propuestas"] == []


def test_versiones_pesos_y_proximo_reentreno(tmp_path: Path) -> None:
    store = ModelStore(tmp_path / "m.json")
    store.versions += [
        model(1, T0 + timedelta(days=100), True, 1.4),
        model(2, T0 + timedelta(days=200), False, 0),
        model(3, T0 + timedelta(days=300), True, 2.0),
    ]
    store.save()
    c = make(tmp_path)
    modelos = c.get("/aprendizaje/modelos").json()
    assert [v["version"] for v in modelos["versiones"]] == [1, 2, 3] and modelos["en_uso"] == 3
    v2 = modelos["versiones"][1]
    assert not v2["aprobada"] and v2["mejora"] < 0 and not v2["en_uso"]
    assert modelos["versiones"][2]["en_uso"] and modelos["versiones"][2]["mejora"] > 0

    r = c.get("/aprendizaje").json()
    assert r["aviso_sin_modelo"] is None and r["modelo_en_uso"]["version"] == 3
    serie = {s["id"]: s["puntos"] for s in r["pesos"]["series"]}
    assert [p["peso"] for p in serie["good"]] == [1.4, 2.0]  # la rechazada no aparece
    fila = next(x for x in r["pesos"]["en_uso"] if x["id"] == "good")
    assert fila["peso"] == 2.0 and fila["anterior"] == 1.4 and fila["cambio"] == 0.6
    prox = r["proximo_reentreno"]
    assert prox["ultima_version"] == 3 and prox["cada_dias"] == 63
    assert datetime.fromisoformat(prox["fecha_prevista"]) == T0 + timedelta(days=363)


def test_el_reentreno_tambien_llega_por_operaciones_nuevas(tmp_path: Path) -> None:
    """El motor reentrena solo cada 10 operaciones nuevas (PR 177), pero la pantalla solo contaba los días y mandaba
    lanzarlo a mano."""
    store = ModelStore(tmp_path / "m.json")
    store.versions.append(model(1, T0, True, 1.4))  # entrenado con 120 operaciones
    store.save()
    cfg = MLConfig(model_path=tmp_path / "m.json", min_trades=40, retrain_every_trades=10, auto_retrain=True)
    models, now = aprendizaje.models_info(cfg), T0 + timedelta(days=5)

    pronto = aprendizaje.next_retrain(cfg, models, 124, now)
    assert not pronto["toca_ya"] and "o antes si se cierran 6 operaciones más" in pronto["texto"]
    ya = aprendizaje.next_retrain(cfg, models, 130, now)
    assert ya["toca_ya"] and "el motor lo hará solo" in ya["texto"]
    a_mano = aprendizaje.next_retrain(replace(cfg, auto_retrain=False), models, 130, now)
    assert a_mano["toca_ya"] and "engine.ml_train" in a_mano["texto"]
    solo_dias = aprendizaje.next_retrain(replace(cfg, retrain_every_trades=0), models, 500, now)
    assert not solo_dias["toca_ya"] and "o antes" not in solo_dias["texto"]


def test_con_velas_de_1_dia_solo_cuentan_las_operaciones_hechas_con_ellas(tmp_path: Path) -> None:
    """Tras cambiar de velas, la pantalla decía que ya había operaciones de sobra y el motor no reentrenaba."""
    write_journal(tmp_path, 60)  # las de antes, con velas cortas
    write_journal(tmp_path, 3, start=T0 + timedelta(days=200), frame="1d")
    c = make(tmp_path)
    counted = {}
    for daily in (None, False, True):
        c.src = replace(c.src, ml=replace(c.src.ml, daily=daily))
        counted[daily] = c.get("/aprendizaje").json()["proximo_reentreno"]
    assert [counted[d]["operaciones_cerradas"] for d in (None, False, True)] == [63, 60, 3]
    assert "faltan 37 operaciones cerradas con velas de 1 día (mínimo 40)" in counted[True]["texto"]


def test_cuando_falta_una_sola_se_dice_en_singular(tmp_path: Path) -> None:
    store = ModelStore(tmp_path / "m.json")
    cfg = MLConfig(model_path=tmp_path / "m.json", min_trades=40, retrain_every_trades=10, auto_retrain=True)
    nothing = aprendizaje.models_info(cfg)
    texts = [aprendizaje.next_retrain(cfg, nothing, closed, T0)["texto"] for closed in (38, 39)]
    assert "faltan 2 operaciones cerradas" in texts[0] and "falta 1 operación cerrada " in texts[1]
    store.versions.append(model(1, T0, True, 1.4))  # entrenado con 120 operaciones
    store.save()
    models, eve = aprendizaje.models_info(cfg), T0 + timedelta(days=cfg.retrain_every_days - 1)
    text = aprendizaje.next_retrain(cfg, models, 129, eve)["texto"]
    assert text.endswith("(en 1 día), o antes si se cierra 1 operación más.")


def test_rechazado_o_apagado_dice_que_vota_sin_ml(tmp_path: Path) -> None:
    store = ModelStore(tmp_path / "m.json")
    store.versions.append(model(1, T0, False, 0))
    store.save()
    r = make(tmp_path).get("/aprendizaje").json()
    assert r["modelo_en_uso"] is None and "Ninguna versión" in r["aviso_sin_modelo"]


def test_operaciones_que_faltan_con_diario_real(tmp_path: Path) -> None:
    write_journal(tmp_path, 25)
    r = (
        make(
            tmp_path,
        )
        .get("/aprendizaje")
        .json()["proximo_reentreno"]
    )
    assert r["operaciones_cerradas"] == 25 and r["faltan_operaciones"] == 15 and "15 operaciones" in r["texto"]


def test_acierto_mensual_por_estrategia(tmp_path: Path) -> None:
    write_journal(tmp_path, 120)  # 'good' acierta ~85 %; 'noise', ~50 %
    acierto = make(tmp_path).get("/aprendizaje").json()["acierto_mensual"]
    ids = {s["id"]: s for s in acierto["estrategias"]}
    assert set(ids) == {"good", "noise"} and len(acierto["meses"]) >= 10

    def total(sid: str) -> float:
        pts = ids[sid]["meses"]
        return float(sum(p["acierto"] * p["votos"] for p in pts) / sum(p["votos"] for p in pts))

    assert total("good") > 0.7 > 0.65 > total("noise") > 0.3
    assert all(0 <= p["acierto"] <= 1 and p["votos"] > 0 for s in ids.values() for p in s["meses"])


def registrar(tmp: Path, n: int, *, mejora: bool) -> None:
    reg = TrialRegistry(tmp / "r.jsonl")
    start, end = datetime(2020, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)
    for i in range(n):
        rng = random.Random(i)
        drift = 0.002 * i / n if mejora else 0.0
        rets = [drift + rng.gauss(0, 0.01) for _ in range(250)]
        reg.record(
            "trend_v1", {"fast": float(i + 5)}, rets, periods_per_year=252, data_start=start, data_end=end,
            now=NOW + timedelta(days=i),
        )  # fmt: skip


def test_registro_de_pruebas_cuenta_y_avisa_de_sobreajuste(tmp_path: Path) -> None:
    c = make(tmp_path)
    registrar(tmp_path, 3, mejora=True)
    pocas = c.get("/aprendizaje/pruebas").json()
    assert pocas["n_pruebas"] == 3 and pocas["avisos"] == [] and not pocas["sobreajuste"]
    assert len(pocas["serie"]) == 3 and [s["n_pruebas"] for s in pocas["serie"]] == [1, 2, 3]

    (tmp_path / "r.jsonl").unlink()
    registrar(tmp_path, 40, mejora=False)  # 40 variantes de puro ruido
    r = c.get("/aprendizaje/pruebas").json()
    assert r["n_pruebas"] == 40 and r["por_estrategia"][0]["n_pruebas"] == 40
    assert r["mejor"]["estrategia"] == "trend_v1"
    assert r["sobreajuste"] and r["avisos"]
    assert r["sharpe_deflactado"] is not None and r["sharpe_deflactado"] < 0.95
    assert c.get("/aprendizaje").json()["pruebas"]["sobreajuste"] is True


def test_el_sharpe_de_cada_estrategia_se_anualiza_con_su_frecuencia(tmp_path: Path) -> None:
    """Las pruebas con velas de 1 h (1.764 al año) salían anualizadas como si fueran diarias."""
    reg = TrialRegistry(tmp_path / "r.jsonl")
    start, end = datetime(2020, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)
    rets = [0.001 + random.Random(i).gauss(0, 0.01) for i in range(250)]
    for i, (sid, per_year) in enumerate([("trend_v1", 252.0), ("trend_v1", 252.0), ("opening_range_v1", 1764.0)]):
        reg.record(sid, {"n": float(i)}, rets, periods_per_year=per_year, data_start=start, data_end=end, now=NOW)
    r = make(tmp_path).get("/aprendizaje/pruebas").json()
    got = {s["id"]: s["mejor_sharpe"] for s in r["por_estrategia"]}
    assert got["opening_range_v1"] == pytest.approx(got["trend_v1"] * (1764 / 252) ** 0.5)


def test_registro_corrupto_no_rompe_la_pantalla(tmp_path: Path) -> None:
    (tmp_path / "r.jsonl").write_text("esto no es json\n", encoding="utf-8")
    r = make(tmp_path).get("/aprendizaje/pruebas")
    assert r.status_code == 200 and r.json()["error"] and r.json()["n_pruebas"] == 0


def test_propuestas_con_estado_y_resultado(tmp_path: Path) -> None:
    lines = [
        {"created_at": "2026-12-01T10:00:00+00:00", "model": "m", "strategy_id": "trend_v1",
         "params": {"fast_ma": 18}, "motivo": "más rápida", "status": "pendiente_validacion"},
        {"created_at": "2026-12-02T10:00:00+00:00", "model": "m", "strategy_id": "trend_v1",
         "params": {"slow_ma": 60}, "motivo": "meseta", "status": "validada", "validacion": {"dsr": 0.97}},
        {"created_at": "2026-12-03T10:00:00+00:00", "model": "m", "strategy_id": "trend_v1",
         "params": {"slow_ma": 90}, "motivo": "pico", "status": "rechazada", "validacion": "no pasa walk-forward"},
    ]  # fmt: skip
    (tmp_path / "proposals.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\nroto\n", encoding="utf-8")
    r = make(tmp_path).get("/aprendizaje/propuestas").json()
    assert (r["total"], r["pendiente"], r["validada"], r["rechazada"], r["ilegibles"]) == (3, 1, 1, 1, 1)
    assert [p["estado"] for p in r["propuestas"]] == ["rechazada", "validada", "pendiente"]  # la más reciente primero
    assert r["propuestas"][1]["validacion"] == {"dsr": 0.97} and r["propuestas"][2]["motivo"] == "más rápida"


def test_con_modelo_entrenado_de_verdad_no_cambia_nada_en_disco(tmp_path: Path) -> None:
    decisions, fills = world(200)
    cfg = MLConfig(model_path=tmp_path / "m.json", registry_path=tmp_path / "r.jsonl", min_trades=40)
    retrain(decisions, fills, cfg, NOW, registry=TrialRegistry(cfg.registry_path))
    write_journal(tmp_path, 200)
    antes = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    r = make(tmp_path).get("/aprendizaje").json()
    assert r["modelo_en_uso"]["aprobada"] and r["pruebas"]["n_pruebas"] == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == antes


def test_rutas_reales_solo_lectura_y_token(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    ml = MLConfig(model_path=tmp_path / "m.json", registry_path=tmp_path / "r.jsonl", min_trades=40)
    st = ApiSettings(
        state_dir=tmp_path,
        journal_path=tmp_path / "j.jsonl",
        runs_dir=tmp_path / "runs",
        token="secreto",
        ml_config=ml,
        proposals_path=tmp_path / "proposals.jsonl",
    )
    c = TestClient(create_app(st))
    ok = {"Authorization": "Bearer secreto"}
    for ruta in ("/aprendizaje", "/aprendizaje/modelos", "/aprendizaje/pruebas", "/aprendizaje/propuestas"):
        assert c.get(ruta).status_code == 401
        assert c.get(ruta, headers=ok).status_code == 200
        assert c.post(ruta, headers=ok).status_code == 405 and c.put(ruta, headers=ok).status_code == 405
    assert c.get("/aprendizaje", headers=ok).json()["aviso_sin_modelo"]
