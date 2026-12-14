"""S27: PIN con espera creciente, llaves revocables, integridad al arrancar y eventos de seguridad."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from product_api import equipo, seguridad
from product_api.equipo import TeamProblemError, TeamStore
from product_api.seguridad import PinStore, SecurityError, SecurityService, check_integrity, wait_seconds

T0 = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


# --- PIN ----------------------------------------------------------------------------------------------------


def test_pin_se_guarda_como_hash(tmp_path: Path) -> None:
    s = PinStore(tmp_path)
    assert not s.enabled() and s.status()["activo"] is False
    s.create("123456", 10)
    raw = (tmp_path / "pin.json").read_text(encoding="utf-8")
    assert "123456" not in raw and '"hash"' in raw
    assert s.status()["activo"] and s.status()["minutos_inactividad"] == 10
    with pytest.raises(SecurityError) as e:
        s.create("999999")
    assert e.value.status == 409


@pytest.mark.parametrize("bad", ["12", "abcd", "1234567890123", "12 4a", ""])
def test_pin_formato(tmp_path: Path, bad: str) -> None:
    with pytest.raises(SecurityError) as e:
        PinStore(tmp_path).create(bad)
    assert e.value.status == 422


def test_pin_minutos_fuera_de_rango(tmp_path: Path) -> None:
    with pytest.raises(SecurityError):
        PinStore(tmp_path).create("1234", 0)


def test_espera_creciente() -> None:
    assert [wait_seconds(n) for n in (0, 4, 5, 6, 7, 20)] == [0, 0, 30, 60, 120, 3600]


def test_cinco_fallos_y_espera_creciente(tmp_path: Path) -> None:
    s = PinStore(tmp_path)
    s.create("1234")
    for i in range(1, 5):
        with pytest.raises(SecurityError) as e:
            s.verify("0000", T0)
        assert e.value.status == 401 and e.value.extra["fallos"] == i and not e.value.extra["bloqueado"]
    with pytest.raises(SecurityError) as e:
        s.verify("0000", T0)  # 5.º fallo: 30 s
    assert e.value.extra["espera_segundos"] == 30
    with pytest.raises(SecurityError) as e:  # durante la espera ni el PIN bueno vale
        s.verify("1234", T0 + timedelta(seconds=10))
    assert e.value.status == 429 and 19 <= e.value.extra["espera_segundos"] <= 20
    with pytest.raises(SecurityError) as e:  # pasada la espera, otro fallo: el doble
        s.verify("0000", T0 + timedelta(seconds=31))
    assert e.value.extra["espera_segundos"] == 60
    assert s.verify("1234", T0 + timedelta(seconds=100))["ok"]
    assert s.status(T0 + timedelta(seconds=100))["fallos"] == 0  # acierto: empieza de cero


def test_espera_sobrevive_a_reiniciar(tmp_path: Path) -> None:
    s = PinStore(tmp_path)
    s.create("1234")
    for _ in range(5):
        with pytest.raises(SecurityError):
            s.verify("0000", T0)
    with pytest.raises(SecurityError) as e:
        PinStore(tmp_path).verify("1234", T0 + timedelta(seconds=1))
    assert e.value.status == 429


def test_cambiar_y_quitar(tmp_path: Path) -> None:
    s = PinStore(tmp_path)
    with pytest.raises(SecurityError):
        s.change("1", "5678")  # sin PIN
    s.create("1234", 7)
    with pytest.raises(SecurityError):
        s.change("0000", "5678", None, T0)
    s.change("1234", "5678", None, T0)
    assert s.status()["minutos_inactividad"] == 7  # se conservan los minutos
    with pytest.raises(SecurityError):
        s.verify("1234", T0 + timedelta(hours=1))
    assert s.verify("5678", T0 + timedelta(hours=2))["ok"]
    s.set_minutes("5678", 15, T0 + timedelta(hours=2))
    assert s.status()["minutos_inactividad"] == 15
    s.remove("5678", T0 + timedelta(hours=2))
    assert not s.enabled() and s.verify("lo que sea")["activo"] is False


# --- llaves -------------------------------------------------------------------------------------------------


def test_revocar_y_renovar_llave(tmp_path: Path) -> None:
    st = TeamStore(tmp_path / "equipo")
    tok_c = st.create_team("Eq", "carlos", T0)["token"]
    tok_s = st.join(st.create_invite("carlos", T0)["codigo"], "sebas", "1.1.1.1", T0)["token"]
    assert st.identify(tok_s) == "sebas"
    st.revoke_key("carlos", "sebas", T0)
    assert st.identify(tok_s) is None and st.identify(tok_c) == "carlos"
    assert next(k for k in st.key_rows() if k["usuario"] == "sebas")["estado"] == "revocada"
    assert "sebas" in st.stored_names()  # el miembro sigue
    new = st.renew_key("carlos", "sebas", T0)["token"]
    assert st.identify(new) == "sebas" and st.identify(tok_s) is None
    assert next(k for k in st.key_rows() if k["usuario"] == "sebas")["estado"] == "activa"
    raw = (tmp_path / "equipo" / "usuarios.json").read_text(encoding="utf-8")
    assert new not in raw


def test_revocar_reglas(tmp_path: Path) -> None:
    st = TeamStore(tmp_path / "equipo", static_users=equipo.parse_team_users("ana:" + "a" * 20))
    with pytest.raises(TeamProblemError) as e:
        st.revoke_key("carlos", "ana")
    assert e.value.status == 400  # las del .env se cambian allí
    with pytest.raises(TeamProblemError) as e:
        st.revoke_key("carlos", "nadie")
    assert e.value.status == 404
    with pytest.raises(TeamProblemError):
        st.revoke_key("carlos", "carlos")  # a sí mismo, no


# --- integridad ---------------------------------------------------------------------------------------------


def make_app_dir(tmp: Path) -> tuple[Path, Path]:
    root = tmp / "app"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (root / "pkg" / "b.py").write_text("y = 2\n", encoding="utf-8")
    from tools.generar_manifiesto import build

    manifest = tmp / "m.json"
    manifest.write_text(json.dumps(build(root)), encoding="utf-8")
    return root, manifest


def test_integridad_ok_modificado_y_falta(tmp_path: Path) -> None:
    root, manifest = make_app_dir(tmp_path)
    assert check_integrity(root, manifest)["estado"] == "ok"
    (root / "pkg" / "a.py").write_text("x = 999\n", encoding="utf-8")
    (root / "pkg" / "b.py").unlink()
    got = check_integrity(root, manifest)
    assert got["estado"] == "modificado" and got["modificados"] == ["pkg/a.py"] and got["faltan"] == ["pkg/b.py"]


def test_sin_manifiesto_avisa_sin_bloquear(tmp_path: Path) -> None:
    got = check_integrity(tmp_path, None)
    assert got["estado"] == "sin_manifiesto" and "manifiesto" in got["texto"]
    bad = tmp_path / "m.json"
    bad.write_text("no es json", encoding="utf-8")
    assert check_integrity(tmp_path, bad)["estado"] == "manifiesto_invalido"
    assert seguridad.find_manifest(tmp_path, {}) is None


def test_manifiesto_no_saca_de_la_carpeta(tmp_path: Path) -> None:
    root = tmp_path / "app"
    root.mkdir()
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"archivos": {"../fuera.txt": "0" * 64}}), encoding="utf-8")
    assert check_integrity(root, m)["estado"] == "modificado"


def test_generador_excluye_tests_y_manifiesto(tmp_path: Path) -> None:
    from tools.generar_manifiesto import collect

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.py").write_text("1", encoding="utf-8")
    (tmp_path / "m.py").write_text("1", encoding="utf-8")
    assert list(collect(tmp_path)) == ["m.py"]


def test_servicio_registra_integridad(tmp_path: Path) -> None:
    root, manifest = make_app_dir(tmp_path)
    (root / "pkg" / "a.py").write_text("hack\n", encoding="utf-8")
    seen: list[tuple[str, str]] = []
    svc = SecurityService(tmp_path / "seg", team_log=lambda u, a, d: seen.append((u, a)), root=root, manifest=manifest)
    assert svc.integrity()["estado"] == "modificado"
    assert svc.events()["eventos"][0]["accion"] == "integridad_modificada"
    assert ("sistema", "integridad_modificada") in seen


# --- rutas --------------------------------------------------------------------------------------------------


def client(tmp: Path, **kw):  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    st = ApiSettings(state_dir=tmp, journal_path=tmp / "j.jsonl", runs_dir=tmp / "runs", team_dir=tmp / "equipo", **kw)
    return TestClient(create_app(st))


def bearer(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def test_rutas_pin_y_eventos(tmp_path: Path) -> None:
    c = client(tmp_path)
    assert c.get("/seguridad/pin").json()["activo"] is False
    assert c.post("/seguridad/pin", json={"pin": "12"}).status_code == 422
    assert c.post("/seguridad/pin", json={"pin": "1234", "minutos_inactividad": 3}).status_code == 201
    assert c.post("/seguridad/pin/verificar", json={"pin": "1234"}).json()["ok"] is True
    for _ in range(4):
        r = c.post("/seguridad/pin/verificar", json={"pin": "0000"})
        assert r.status_code == 401
    r = c.post("/seguridad/pin/verificar", json={"pin": "0000"})
    assert r.status_code == 401 and r.json()["detail"]["espera_segundos"] == 30 and r.headers["retry-after"] == "30"
    r = c.post("/seguridad/pin/verificar", json={"pin": "1234"})
    assert r.status_code == 429
    assert c.get("/seguridad/pin").json()["espera_segundos"] > 0
    acciones = [e["accion"] for e in c.get("/seguridad/eventos").json()["eventos"]]
    assert acciones.count("pin_fallido") == 5 and "pin_bloqueado" in acciones and "pin_creado" in acciones
    assert "1234" not in (tmp_path / "seguridad" / "seguridad_eventos.jsonl").read_text(encoding="utf-8")


def test_rutas_cambiar_quitar_pin(tmp_path: Path) -> None:
    c = client(tmp_path)
    c.post("/seguridad/pin", json={"pin": "1234"})
    assert c.put("/seguridad/pin", json={"actual": "0000", "nuevo": "5678"}).status_code == 401
    assert c.put("/seguridad/pin", json={"actual": "1234", "nuevo": "5678"}).status_code == 200
    assert (
        c.put("/seguridad/pin/inactividad", json={"actual": "5678", "minutos_inactividad": 20}).json()[
            "minutos_inactividad"
        ]
        == 20
    )
    assert c.post("/seguridad/pin/quitar", json={"pin": "5678"}).json()["activo"] is False
    acciones = [e["accion"] for e in c.get("/seguridad/eventos").json()["eventos"]]
    assert {"pin_cambiado", "pin_quitado", "pin_fallido"} <= set(acciones)


def test_rutas_llaves_y_actividad_de_equipo(tmp_path: Path) -> None:
    c = client(tmp_path)
    tok_c = c.post("/equipo/crear", json={"nombre_equipo": "Eq", "usuario": "carlos"}).json()["token"]
    code = c.post("/equipo/invitaciones", headers=bearer(tok_c)).json()["codigo"]
    tok_s = c.post("/equipo/unirse", json={"codigo": code, "usuario": "sebas"}).json()["token"]
    assert c.get("/estado", headers=bearer(tok_s)).status_code == 200
    llaves = c.get("/equipo/llaves", headers=bearer(tok_c)).json()
    sebas = next(k for k in llaves["llaves"] if k["usuario"] == "sebas")
    assert sebas["estado"] == "activa" and sebas["ultimo_uso"] and "token" not in sebas and "hash" not in sebas
    assert c.delete("/equipo/llaves/carlos", headers=bearer(tok_c)).status_code == 400
    assert c.delete("/equipo/llaves/sebas", headers=bearer(tok_c)).status_code == 200
    assert c.get("/estado", headers=bearer(tok_s)).status_code == 401  # efecto inmediato
    assert c.get("/equipo/miembros", headers=bearer(tok_c)).status_code == 200  # S23b intacto
    new = c.post("/equipo/llaves/sebas/renovar", headers=bearer(tok_c)).json()["token"]
    assert c.get("/estado", headers=bearer(new)).status_code == 200
    acts = [a["accion"] for a in c.get("/equipo/actividad", headers=bearer(tok_c)).json()["actividad"]]
    assert "llave_revocada" in acts and "llave_renovada" in acts


def test_rutas_integridad_sin_manifiesto(tmp_path: Path) -> None:
    c = client(tmp_path)
    got = c.get("/seguridad/integridad").json()
    assert got["estado"] in {"sin_manifiesto", "ok", "modificado"} and "texto" in got
    assert c.get("/seguridad/integridad?recalcular=true").status_code == 200


def test_rutas_piden_token(tmp_path: Path) -> None:
    c = client(tmp_path, token="t" * 20)
    for path in ("/seguridad/pin", "/seguridad/eventos", "/seguridad/integridad", "/equipo/llaves"):
        assert c.get(path).status_code == 401
