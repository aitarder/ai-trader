"""S23: modo equipo. La lógica se prueba sin FastAPI; las rutas, con el cliente de pruebas."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from product_api import equipo
from product_api.equipo import TeamProblemError, TeamService

TC = "c" * 20
TS = "s" * 20
T0 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


def users() -> tuple[equipo.TeamUser, ...]:
    return equipo.parse_team_users(f"carlos:{TC},sebas:{TS}")


def test_parse_team_users() -> None:
    assert equipo.parse_team_users(None) == () and equipo.parse_team_users("  ") == ()
    assert [u.name for u in users()] == ["carlos", "sebas"]
    for bad in ("carlos", "carlos:corto", f"Car los:{TC}", f"a:{TC},a:{TS}", f"a:{TC},b:{TC}"):
        with pytest.raises(ValueError):
            equipo.parse_team_users(bad)


def test_users_from_config_usa_variables_del_env() -> None:
    cfg = {"usuarios": [{"nombre": "carlos", "token_env": "T_C"}, {"nombre": "sebas", "token_env": "T_S"}]}
    got = equipo.users_from_config(cfg, {"T_C": TC})
    assert [u.name for u in got] == ["carlos"]  # sebas aún sin token: se ignora
    assert equipo.users_from_config({}, {}) == ()
    merged = equipo.merge_users(equipo.parse_team_users(f"carlos:{TS}"), got)
    assert len(merged) == 1 and merged[0].token == TS


def test_host_expuesto_exige_tokens() -> None:
    assert equipo.check_exposed_host("127.0.0.1", users=(), api_token=None) is None
    assert equipo.check_exposed_host("100.101.102.103", users=(), api_token=None) is not None
    assert equipo.check_exposed_host("100.101.102.103", users=users(), api_token=None) is None
    assert equipo.check_exposed_host("100.101.102.103", users=(), api_token="x") is None


def test_identify() -> None:
    u = users()
    assert equipo.identify(f"Bearer {TC}", users=u, api_token=None) == "carlos"
    assert equipo.identify(f"Bearer {TS}", users=u, api_token="viejo") == "sebas"
    assert equipo.identify("Bearer viejo", users=u, api_token="viejo") == "admin"
    assert equipo.identify("Bearer nada", users=u, api_token=None) is None
    assert equipo.identify(None, users=u, api_token=None) is None
    # sin equipo: exactamente como antes
    assert equipo.identify(None, users=(), api_token=None) == "local"
    assert equipo.identify("Bearer viejo", users=(), api_token="viejo") == "local"
    assert equipo.identify("Bearer otro", users=(), api_token="viejo") is None


def test_presencia_90_segundos(tmp_path: Path) -> None:
    t = TeamService(tmp_path, enabled=True)
    t.heartbeat("carlos", "Diario", T0)
    t.heartbeat("sebas", "pantalla rara <script>", T0 - timedelta(seconds=100))
    got = t.connected(T0 + timedelta(seconds=30))
    assert [c["usuario"] for c in got] == ["carlos"] and got[0]["pantalla"] == "Diario"
    assert got[0]["hace_segundos"] == 30
    assert t.connected(T0 + timedelta(seconds=91)) == []
    t.heartbeat("sebas", "<script>", T0)
    assert t.connected(T0)[1]["pantalla"] is None


def test_actividad_solo_con_modo_equipo(tmp_path: Path) -> None:
    off = TeamService(tmp_path / "a", enabled=False)
    off.log("local", "capital", {"valor": 1})
    assert not off.activity_path.exists()

    t = TeamService(tmp_path / "b", enabled=True)
    t.log("carlos", "capital", {"valor": 5000}, T0)
    t.log("sebas", "kill_switch_on", {"motivo": "prueba"}, T0 + timedelta(minutes=1))
    t.log("carlos", "modo", {"modo": "simulacion"}, T0 + timedelta(days=1))
    todo = t.activity()
    assert todo["total"] == 3 and todo["actividad"][0]["accion"] == "modo"
    assert t.activity(user="sebas")["total"] == 1
    assert t.activity(action="capital")["actividad"][0]["detalle"] == {"valor": 5000}
    assert t.activity(since="2026-12-09")["total"] == 1
    assert t.activity(limit=1)["total"] == 3 and len(t.activity(limit=1)["actividad"]) == 1


def test_actividad_con_linea_rota(tmp_path: Path) -> None:
    t = TeamService(tmp_path, enabled=True)
    t.log("carlos", "modo", {}, T0)
    with t.activity_path.open("a", encoding="utf-8") as fh:
        fh.write("{esto no es json\n")
    assert t.activity()["total"] == 1


def test_una_nota_despues_de_un_corte_no_se_pierde(tmp_path: Path) -> None:
    """Pegada a la línea que dejó a medias un corte de luz, la nota no se podía leer y crearla daba error."""
    t = TeamService(tmp_path, enabled=True)
    t.notes_path.write_text('{"op": "crear", "id": "a1", "tex', encoding="utf-8")
    assert t.add_note("sebas", "Mirar SPY", None, None, T0)["texto"] == "Mirar SPY"
    assert t.notes()["total"] == 1


def test_notas_crear_editar_archivar(tmp_path: Path) -> None:
    t = TeamService(tmp_path, enabled=True)
    n = t.add_note("carlos", " Mirar el stop de SPY ", "activo", "SPY", T0)
    t.add_note("sebas", "El backtest sale flojo", "backtest", "api-1", T0 + timedelta(minutes=1))
    libre = t.add_note("sebas", "Nota suelta", None, None, T0 + timedelta(minutes=2))
    assert n["texto"] == "Mirar el stop de SPY" and n["autor"] == "carlos" and libre["tipo"] is None
    assert t.notes()["total"] == 3 and t.notes()["notas"][0]["id"] == libre["id"]
    assert t.notes(kind="activo", ref="SPY")["total"] == 1
    assert t.note_counts("activo") == {"SPY": 1}

    edited = t.edit_note("carlos", n["id"], "Stop de SPY revisado", T0 + timedelta(hours=1))
    assert edited["texto"] == "Stop de SPY revisado" and edited["editada"] is not None
    with pytest.raises(TeamProblemError) as e:
        t.edit_note("sebas", n["id"], "x")
    assert e.value.status == 403
    with pytest.raises(TeamProblemError) as e2:
        t.archive_note("sebas", n["id"])
    assert e2.value.status == 403
    t.archive_note("carlos", n["id"])
    assert t.notes()["total"] == 2 and t.notes(archived=True)["total"] == 3
    assert t.note_counts("activo") == {}
    t.archive_note("carlos", n["id"], archived=False)
    assert t.note_counts("activo") == {"SPY": 1}
    # nada se borra: el archivo conserva todas las líneas
    assert len(t.notes_path.read_text(encoding="utf-8").splitlines()) == 6
    # y cada nota queda en la actividad
    assert t.activity(action="nota")["total"] == 3


def test_notas_validaciones(tmp_path: Path) -> None:
    t = TeamService(tmp_path, enabled=True)
    malas = (
        ("  ", None, None),
        ("a", "decision", None),
        ("a", None, "x"),
        ("a", "otra", "x"),
        ("a" * 4001, None, None),
    )
    for args in malas:
        with pytest.raises(TeamProblemError) as e:
            t.add_note("carlos", *args)
        assert e.value.status == 422
    with pytest.raises(TeamProblemError) as e404:
        t.edit_note("carlos", "no-existe", "x")
    assert e404.value.status == 404


# --- rutas ----------------------------------------------------------------------------------------------------


def client(tmp: Path, *, team: str | None = f"carlos:{TC},sebas:{TS}", token: str | None = None):  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    st = ApiSettings(
        state_dir=tmp,
        journal_path=tmp / "j.jsonl",
        runs_dir=tmp / "runs",
        token=token,
        team_users=equipo.parse_team_users(team),
    )
    return TestClient(create_app(st))


def auth(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def test_rutas_exigen_token_de_usuario(tmp_path: Path) -> None:
    c = client(tmp_path)
    assert c.get("/equipo/yo").status_code == 401
    assert c.get("/estado").status_code == 401
    yo = c.get("/equipo/yo", headers=auth(TC)).json()
    assert yo["usuario"] == "carlos" and yo["modo_equipo"] and yo["equipo"] == ["carlos", "sebas"]


def test_sin_equipo_todo_igual_que_antes(tmp_path: Path) -> None:
    c = client(tmp_path, team=None)
    assert c.get("/estado").status_code == 200
    yo = c.get("/equipo/yo").json()
    assert yo == {"usuario": "local", "modo_equipo": False, "equipo": [], "tipos_nota": list(equipo.NOTE_KINDS)}
    assert c.put("/capital", json={"valor": 5000}).json() == {"enviado": True, "valor": 5000}
    assert not (tmp_path / "equipo_actividad.jsonl").exists()
    c2 = client(tmp_path, team=None, token="viejo")
    assert c2.get("/estado").status_code == 401 and c2.get("/estado", headers=auth("viejo")).status_code == 200


def test_api_token_unico_sigue_valiendo_con_equipo(tmp_path: Path) -> None:
    c = client(tmp_path, token="viejo-token")
    assert c.get("/equipo/yo", headers=auth("viejo-token")).json()["usuario"] == "admin"


def test_actividad_de_acciones_existentes(tmp_path: Path) -> None:
    c = client(tmp_path)
    assert c.put("/capital", headers=auth(TC), json={"valor": 5000}).json() == {"enviado": True, "valor": 5000}
    assert c.put("/modo", headers=auth(TS), json={"modo": "simulacion"}).json()["modo"] == "simulacion"
    assert c.post("/kill-switch", headers=auth(TS), json={"motivo": "prueba"}).json()["enviado"]
    assert c.post("/kill-switch/desactivar", headers=auth(TC), json={"quien": "carlos"}).json() == {"enviado": True}
    act = c.get("/equipo/actividad", headers=auth(TC)).json()
    assert [(a["usuario"], a["accion"]) for a in reversed(act["actividad"])] == [
        ("carlos", "capital"),
        ("sebas", "modo"),
        ("sebas", "kill_switch_on"),
        ("carlos", "kill_switch_off"),
    ]
    assert c.get("/equipo/actividad?usuario=sebas", headers=auth(TC)).json()["total"] == 2
    assert c.get("/equipo/actividad?accion=capital", headers=auth(TC)).json()["total"] == 1


def test_presencia_y_notas_por_rutas(tmp_path: Path) -> None:
    c = client(tmp_path)
    latido = c.post("/equipo/latido", headers=auth(TC), json={"pantalla": "Diario"}).json()
    assert latido == {"ok": True, "usuario": "carlos"}
    c.post("/equipo/latido", headers=auth(TS), json={})
    con = c.get("/equipo/conectados", headers=auth(TS)).json()["conectados"]
    assert {x["usuario"]: x["pantalla"] for x in con} == {"carlos": "Diario", "sebas": None}

    r = c.post("/equipo/notas", headers=auth(TC), json={"texto": "Ojo con QQQ", "tipo": "activo", "ref": "QQQ"})
    assert r.status_code == 201
    nid = r.json()["id"]
    assert c.post("/equipo/notas", headers=auth(TC), json={"texto": "x", "tipo": "raro", "ref": "a"}).status_code == 422
    assert c.get("/equipo/notas?tipo=activo&ref=QQQ", headers=auth(TS)).json()["total"] == 1
    assert c.get("/equipo/notas/conteo?tipo=activo", headers=auth(TS)).json()["conteos"] == {"QQQ": 1}
    assert c.get("/equipo/notas/conteo?tipo=raro", headers=auth(TS)).status_code == 422
    assert c.put(f"/equipo/notas/{nid}", headers=auth(TS), json={"texto": "x"}).status_code == 403
    assert c.put(f"/equipo/notas/{nid}", headers=auth(TC), json={"texto": "Ojo con QQQ y SPY"}).json()["editada"]
    assert c.post(f"/equipo/notas/{nid}/archivar", headers=auth(TS)).status_code == 403
    assert c.post(f"/equipo/notas/{nid}/archivar", headers=auth(TC)).json()["archivada"] is True
    assert c.get("/equipo/notas", headers=auth(TC)).json()["total"] == 0
    assert c.get("/equipo/notas?archivadas=true", headers=auth(TC)).json()["total"] == 1
    assert c.post("/equipo/notas/nada/archivar?restaurar=true", headers=auth(TC)).status_code == 404
