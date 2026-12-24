"""Apartado Noticias: fuentes juntas sin duplicados, tipos y tonos, fuentes caídas y rutas. Sin red (HTTP falso)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
from fastapi.testclient import TestClient

from engine_ai.client import ClaudeReply, LabConfig
from events.news.store import NewsItem, NewsStore
from product_api.app import ApiSettings, create_app
from product_api.noticias import Noticia, NoticiasService, classify, merge, read_store

NOW = datetime(2026, 12, 21, 16, 0, tzinfo=UTC)
TS = int((NOW - timedelta(hours=1)).timestamp())

YAHOO = f"""<?xml version="1.0"?><rss><channel>
<item><title>Apple shares jump after record iPhone sales</title><link>https://finance.yahoo.com/a1</link>
<guid>a1</guid><pubDate>{(NOW - timedelta(minutes=30)).strftime("%a, %d %b %Y %H:%M:%S +0000")}</pubDate></item>
<item><title>Goldman upgrades Apple to Buy</title><link>javascript:alert(1)</link><guid>a2</guid>
<pubDate>{(NOW - timedelta(minutes=50)).strftime("%a, %d %b %Y %H:%M:%S +0000")}</pubDate></item>
</channel></rss>"""

SEC = f"""<?xml version="1.0" encoding="ISO-8859-1" ?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>8-K - Current report</title><link href="https://www.sec.gov/Archives/x.htm"/>
<summary type="html">&lt;b&gt;Items 2.02&lt;/b&gt; Results of Operations</summary>
<updated>{(NOW - timedelta(hours=2)).isoformat()}</updated><id>urn:sec:1</id></entry></feed>"""


class FakeHttp:
    def __init__(self, fail: set[str] | None = None, error: Exception | None = None) -> None:
        self.urls: list[str] = []
        self.fail = fail or set()
        self.error = error or OSError("caída")

    def __call__(self, url: str, headers: Mapping[str, str]) -> str:
        self.urls.append(url)
        for part in self.fail:
            if part in url:
                raise self.error
        if "finnhub.io/api/v1/news?" in url:
            return json.dumps([{"id": 1, "headline": "Fed holds rates steady", "datetime": TS, "source": "Reuters"}])
        if "company-news" in url:
            return json.dumps(
                [{"id": 7, "headline": "Goldman upgrades Apple to Buy", "datetime": TS, "url": "https://x/7"}]
            )
        if "recommendation" in url:
            return json.dumps([{"period": "2026-12-01", "strongBuy": 10, "buy": 20, "hold": 8, "sell": 1}])
        if "calendar/earnings" in url:
            return json.dumps(
                {
                    "earningsCalendar": [
                        {"symbol": "AAPL", "date": "2027-01-02", "hour": "amc", "epsEstimate": 2.1},
                        {"symbol": "ZZZ", "date": "2027-01-01"},
                    ]
                }
            )
        if "yahoo" in url:
            return YAHOO
        if "sec.gov" in url:
            return SEC
        raise AssertionError(url)


def _store(tmp: Path) -> Path:
    path = tmp / "news.sqlite"
    s = NewsStore(path)
    s.add(
        NewsItem(
            "BRFUPDN:9",
            "ibkr",
            NOW - timedelta(hours=3),
            "Microsoft target raised to $600 at Morgan Stanley",
            "[BRFUPDN] A:800015:L:en:K:0.80:C:0.9",
            ("MSFT",),
        ),
        NOW - timedelta(hours=3),
    )
    s.add(
        NewsItem("old", "finnhub", NOW - timedelta(days=10), "Very old news", "", ("MSFT",)), NOW - timedelta(days=10)
    )
    s.close()
    return path


def _svc(tmp: Path, http: FakeHttp, key: str | None = "k", held: tuple[str, ...] = ("AAPL",)) -> NoticiasService:
    return NoticiasService(
        lambda: _store(tmp), lambda: held, lambda: key, http_get=http, clock=lambda: NOW, background=False
    )


def test_junta_fuentes_sin_duplicados_y_explica(tmp_path: Path) -> None:
    v = _svc(tmp_path, FakeHttp()).vista()
    titulares = [n["titular"] for n in v["noticias"]]
    assert titulares.count("Goldman upgrades Apple to Buy") == 1  # Finnhub + Yahoo = una
    up = next(n for n in v["noticias"] if n["titular"] == "Goldman upgrades Apple to Buy")
    assert up["tipo"] == "analistas" and up["tono"] == "positiva" and up["en_cartera"]
    assert len(up["fuentes"]) == 2 and up["url"] == "https://x/7" and "analista" in up["explicacion"]
    ms = next(n for n in v["noticias"] if n["simbolos"] == ["MSFT"])
    assert ms["fuentes"] == ["Briefing.com · analistas"] and ms["sentimiento_ibkr"] == 0.8 and ms["resumen"] == ""
    assert "Very old news" not in titulares  # fuera de las 72 h
    assert any(n["tipo"] == "oficial" and n["simbolos"] == ["AAPL"] for n in v["noticias"])
    assert any(n["tipo"] == "macro" for n in v["noticias"])
    assert v["consenso"][0]["resumen"] == "30 de 39 analistas dicen comprar"
    assert [r["simbolo"] for r in v["proximos_resultados"]] == ["AAPL"]
    assert v["proximos_resultados"][0]["hora"] == "tras el cierre"
    assert {f["id"]: f["estado"] for f in v["fuentes"]} == {
        "motor": "activa",
        "finnhub": "activa",
        "yahoo": "activa",
        "sec": "activa",
    }
    assert [n["hora"] for n in v["noticias"]] == sorted((n["hora"] for n in v["noticias"]), reverse=True)


def test_enlaces_solo_https(tmp_path: Path) -> None:
    v = _svc(tmp_path, FakeHttp(), key=None).vista()
    assert all(n["url"] == "" or n["url"].startswith("https://") for n in v["noticias"])


def test_sin_clave_y_fuente_caida_no_paran_lo_demas(tmp_path: Path) -> None:
    v = _svc(tmp_path, FakeHttp(fail={"sec.gov"}), key=None).vista()
    st = {f["id"]: f for f in v["fuentes"]}
    assert st["finnhub"]["estado"] == "sin_clave" and st["sec"]["estado"] == "error"
    assert st["yahoo"]["estado"] == "activa" and v["consenso"] == []
    assert any("Yahoo Finanzas" in n["fuentes"] for n in v["noticias"])


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (URLError("getaddrinfo failed"), "sin conexión"),
        (HTTPError("https://x", 401, "Unauthorized", Message(), None), "la clave no vale"),
        (HTTPError("https://x", 429, "Too Many Requests", Message(), None), "demasiadas peticiones seguidas"),
        (HTTPError("https://x", 502, "Bad Gateway", Message(), None), "su servidor da error 502"),
        (json.JSONDecodeError("Expecting value", "<html>", 0), "su respuesta no se entiende"),
    ],
)
def test_por_que_falla_una_fuente_se_dice_en_palabras(tmp_path: Path, error: Exception, reason: str) -> None:
    """La pantalla enseñaba el nombre del error de Python («AAPL: URLError»)."""
    http = FakeHttp(fail={"finnhub", "yahoo"}, error=error)
    details = {f["id"]: f["detalle"] for f in _svc(tmp_path, http).vista()["fuentes"]}
    assert details["yahoo"] == f"AAPL: {reason}" and details["finnhub"].startswith(f"mercado: {reason}; ")


def test_filtros(tmp_path: Path) -> None:
    svc = _svc(tmp_path, FakeHttp())
    assert {n["tipo"] for n in svc.vista(tipo="analistas")["noticias"]} == {"analistas"}
    assert all(n["en_cartera"] for n in svc.vista(solo_cartera=True)["noticias"])
    assert all("MSFT" in n["simbolos"] for n in svc.vista(simbolo="msft")["noticias"])


def test_buscar_un_valor_lo_anade_a_la_red(tmp_path: Path) -> None:
    http = FakeHttp()
    svc = _svc(tmp_path, http, held=())
    svc.vista()
    assert not any("TSLA" in u for u in http.urls)
    svc.vista(simbolo="TSLA")  # fuerza una pasada con TSLA aunque la caché sea reciente
    assert any("symbol=TSLA" in u for u in http.urls)


def test_simbolo_raro_rechazado(tmp_path: Path) -> None:
    svc = _svc(tmp_path, FakeHttp())
    for bad in ("../x", "A B", "a" * 20):
        try:
            svc.vista(simbolo=bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_almacen_ausente_y_solo_lectura(tmp_path: Path) -> None:
    assert read_store(tmp_path / "no.sqlite", since=NOW) == []
    assert not (tmp_path / "no.sqlite").exists()


def test_merge_y_classify_son_deterministas() -> None:
    a = Noticia("x:1", "Acme to be acquired by Big Co", NOW, ("A",), ("ACME",))
    b = Noticia("y:2", "ACME to be acquired by Big Co!", NOW - timedelta(minutes=5), ("B",))
    out = merge([[a], [b]])
    assert len(out) == 1 and out[0].fuentes == ("A", "B") and out[0].hora == b.hora and out[0].tipo == "fusiones"
    assert classify(a) == classify(a)
    down = classify(Noticia("z", "Citi downgrades Tesla to Sell", NOW, ("C",)))
    assert down.tipo == "analistas" and down.tono == "negativa"


def test_mismo_titular_otro_dia_es_otra_noticia() -> None:
    """«Stock market today» sale cada día: juntas, la de hoy tomaba la hora de la de ayer y desaparecía de la lista."""
    today = Noticia("x:2", "Stock market today: live updates", NOW, ("Yahoo",))
    older = Noticia("x:1", "Stock market today: live updates", NOW - timedelta(days=1), ("Yahoo",))
    assert [n.hora for n in merge([[today, older]])] == [today.hora, older.hora]
    # Los titulares sin letras latinas (o solo con signos) tampoco se juntan entre sí
    raros = [
        Noticia("a", "東京株式市場", NOW, ("A",)),
        Noticia("b", "日本銀行", NOW, ("A",)),
        Noticia("c", "…", NOW, ()),
    ]
    assert len(merge([[*raros, Noticia("d", "!!", NOW, ())]])) == 4


def test_la_hora_del_pacifico_no_es_un_precio_objetivo() -> None:
    call = Noticia("x", "Nvidia to host quarterly earnings call", NOW, ("A",), resumen="Today at 2:00 p.m. PT")
    assert classify(call).tipo == "resultados"
    for text, tono in (("PT raised to $200 at Citi", "positiva"), ("Citi cuts PT on Tesla", "negativa")):
        assert (classify(Noticia("y", text, NOW, ("A",))).tipo, classify(Noticia("y", text, NOW, ("A",))).tono) == (
            "analistas",
            tono,
        )


def test_una_caida_momentanea_no_vacia_la_pantalla(tmp_path: Path) -> None:
    """Si una fuente falla en una pasada, se enseña lo último que dio (marcada como caída), no una pantalla vacía."""
    http = FakeHttp()
    now = [NOW]
    svc = NoticiasService(
        lambda: None, lambda: ("AAPL",), lambda: "k", http_get=http, clock=lambda: now[0], background=False
    )
    before = svc.vista()
    http.fail = {"finnhub", "yahoo", "sec.gov"}
    now[0] += timedelta(minutes=6)
    after = svc.vista()
    assert {f["estado"] for f in after["fuentes"] if f["id"] != "motor"} == {"error"}
    assert [n["id"] for n in after["noticias"]] == [n["id"] for n in before["noticias"]] != []
    assert after["consenso"] == before["consenso"] != [] and after["proximos_resultados"] != []


def test_buscar_con_una_pasada_en_marcha_no_se_pierde(tmp_path: Path) -> None:
    """El valor buscado mientras se actualizaba (o el 13.º buscado) no salía hasta 5 minutos después."""
    http = FakeHttp()
    svc = _svc(tmp_path, http, held=())
    svc._running = True  # hay una pasada en marcha que salió sin TSLA
    svc.vista(simbolo="TSLA")
    svc._running = False
    svc.vista(simbolo="TSLA")
    assert any("symbol=TSLA" in u for u in http.urls)
    for i in range(14):
        svc.vista(simbolo=f"AA{i}")
        assert any(f"symbol=AA{i}&" in u for u in http.urls), i
    n = len(http.urls)
    svc.vista(simbolo="AA13")  # ya está: no se vuelve a pedir hasta que toque
    assert len(http.urls) == n


def test_almacen_danado_no_impide_explicar(tmp_path: Path) -> None:
    bad = tmp_path / "news.sqlite"
    bad.write_bytes(b"esto no es una base de datos" * 50)
    svc = NoticiasService(
        lambda: bad, lambda: ("AAPL",), lambda: "k", http_get=FakeHttp(), clock=lambda: NOW, background=False
    )
    v = svc.vista()
    assert next(f for f in v["fuentes"] if f["id"] == "motor")["estado"] == "error"
    assert svc.buscar(v["noticias"][0]["id"]) is not None


def test_los_contadores_cuentan_con_los_demas_filtros(tmp_path: Path) -> None:
    v = _svc(tmp_path, FakeHttp()).vista(solo_cartera=True)
    assert sum(v["tipos"].values()) == v["total"]


class FakeClaude:
    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
        return ClaudeReply("Un banco cree que Apple subirá.", "claude-opus-5-5", 100, 10)


def test_rutas(tmp_path: Path) -> None:
    st = ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", runs_dir=tmp_path / "runs")
    lab = LabConfig(monthly_budget_usd=5, spend_path=tmp_path / "spend.json")
    c = TestClient(
        create_app(
            st, chat_factory=lambda cfg: FakeClaude(), lab_config=lab, noticias_service=_svc(tmp_path, FakeHttp())
        )
    )
    body = c.get("/noticias", params={"tipo": "analistas"}).json()
    assert body["total"] >= 2 and body["comparativa"]
    assert c.get("/noticias", params={"tipo": "nada"}).status_code == 422
    nid = body["noticias"][0]["id"]
    r = c.post("/noticias/explicar", json={"id": nid})
    assert r.status_code == 200 and r.json()["explicacion"] == "Un banco cree que Apple subirá."
    assert c.post("/noticias/explicar", json={"id": "no-existe"}).status_code == 404
