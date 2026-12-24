"""Apartado «Noticias» de la app: todas las fuentes gratis juntas, en un solo sitio y explicadas en sencillo.

Solo informa: no decide ni toca el riesgo (principio 6). Junta, sin duplicados:

- El almacén de noticias del motor (``config/events`` → ``news_v1.store_path``), que se lee en modo solo lectura: ahí
  graba el motor los titulares gratis de IBKR (BRFUPDN subidas/bajadas de analistas, BRFG, DJNL) y los de Finnhub.
- Finnhub (clave gratis): noticias generales del mercado, noticias de cada valor en cartera, consenso de analistas y
  calendario de resultados.
- Yahoo Finanzas (RSS, sin clave): titulares de cada valor en cartera.
- SEC EDGAR (sin clave): avisos oficiales 8-K de las empresas en cartera (hechos relevantes, la fuente original de
  muchas noticias de pago).

Lo que llega de la red se pide en segundo plano (``refresh``) cada ``ttl``: la ruta nunca espera a la red y devuelve
lo último que tenga. Cada fuente que falla se marca en ``fuentes`` y las demás siguen.

Tipo, tono e importancia salen de ``events.live.rules.RuleClassifier`` (las mismas reglas que usa el motor), más una
regla propia para analistas. Es determinista y se equivoca con negaciones e ironía: por eso solo se enseña.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import partial
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from events.live.rules import RuleClassifier
from events.news.store import NewsItem

HttpGet = Callable[[str, Mapping[str, str]], str]

TIPOS = ("analistas", "resultados", "fusiones", "legal", "macro", "oficial", "movimiento", "otras")

EXPLICACION: dict[str, str] = {
    "analistas": "Un banco o analista cambia su opinión o su precio objetivo. Suele mover el precio a corto plazo, "
    "sobre todo si es un banco grande, pero el efecto se diluye en días.",
    "resultados": "La empresa da sus cuentas o su previsión. Es de lo que más mueve una acción: importa más si "
    "supera o falla lo esperado que el número en sí.",
    "fusiones": "Compra, venta o fusión de empresas. La comprada suele subir hacia el precio ofrecido; la que "
    "compra a veces baja porque paga mucho.",
    "legal": "Demandas, multas, investigaciones o permisos (p. ej. la FDA). Pueden pesar mucho si amenazan el "
    "negocio principal.",
    "macro": "Datos o decisiones que afectan a todo el mercado (tipos de interés, inflación, empleo, aranceles). "
    "Mueven casi todas las acciones a la vez.",
    "oficial": "Aviso oficial que la empresa entrega al regulador de EE. UU. (SEC). Es la fuente original: muchas "
    "noticias de pago salen de aquí minutos después.",
    "movimiento": "La noticia cuenta que el precio ya se ha movido con fuerza. Llega tarde para entrar: sirve "
    "para entender qué ha pasado.",
    "otras": "Noticia general de la empresa o del mercado, sin un efecto claro esperado.",
}

TONO_TEXTO = {"positiva": "suele leerse como buena noticia", "negativa": "suele leerse como mala noticia"}

IBKR_PROVEEDORES = {
    "BRFUPDN": "Briefing.com · analistas",
    "BRFG": "Briefing.com · mercado",
    "DJNL": "Dow Jones",
    "DJ-N": "Dow Jones",
}

# Lo que dan las noticias de pago de IBKR y si aquí se iguala (se enseña tal cual en la pantalla).
COMPARATIVA: tuple[dict[str, str], ...] = (
    {
        "que": "Subidas y bajadas de analistas",
        "estado": "igual",
        "detalle": "Briefing.com (BRFUPDN) llega gratis por IBKR con el motor encendido.",
    },
    {
        "que": "Resultados y calendario de resultados",
        "estado": "igual",
        "detalle": "Finnhub da la fecha y la previsión; los titulares llegan por Finnhub, Yahoo y Dow Jones.",
    },
    {
        "que": "Hechos relevantes oficiales (8-K)",
        "estado": "igual",
        "detalle": "Directos de la SEC, la fuente original que reescriben Benzinga y Fly on the Wall.",
    },
    {
        "que": "Consenso de analistas (comprar / mantener / vender)",
        "estado": "igual",
        "detalle": "Finnhub gratis, por mes.",
    },
    {
        "que": "Velocidad",
        "estado": "casi",
        "detalle": "Las de pago llegan en segundos; aquí, en 1-5 minutos. Para un bot de horas o días basta.",
    },
    {
        "que": "Precio objetivo exacto de cada analista",
        "estado": "parcial",
        "detalle": "Solo cuando el titular lo dice (BRFUPDN suele decirlo). La lista completa es de pago.",
    },
    {
        "que": "«Por qué se mueve» escrito al momento (Benzinga, Fly on the Wall)",
        "estado": "no",
        "detalle": "Es trabajo de sus redactores. Aquí, el botón «Explícamelo» lo explica con Claude si hay clave.",
    },
    {
        "que": "Rumores, opciones inusuales y operaciones de bloque",
        "estado": "no",
        "detalle": "Solo existen en servicios de pago.",
    },
    {"que": "Artículo completo de Dow Jones o Reuters", "estado": "no", "detalle": "Gratis solo llega el titular."},
)

_ANALYST = re.compile(
    r"\b(upgrade[sd]?|downgrade[sd]?|initiat(es|ed|ing)|reiterat(es|ed)|price target|target (raised|cut|lowered)|"
    # «PT» es precio objetivo («PT raised to $200»), pero también la hora del Pacífico («2:00 p.m. PT»)
    r"pt (raised|cut|lowered|to \$?\d+)|(raise[sd]?|cuts?|lower(s|ed)?) pt|"
    r"outperform|underperform|overweight|underweight|coverage|rating)\b",
    re.IGNORECASE,
)
_ANALYST_UP = re.compile(
    r"\b(upgrade[sd]?|raise[sd]? (price target|target|pt)|(target|pt) raised|to (buy|outperform|overweight))\b",
    re.IGNORECASE,
)
_ANALYST_DOWN = re.compile(
    r"\b(downgrade[sd]?|(cuts?|lower(s|ed)?) (price target|target|pt)|(target|pt) (cut|lowered)|"
    r"to (sell|underperform|underweight))\b",
    re.IGNORECASE,
)
_CATEGORY_TO_TIPO = {
    "resultados": "resultados",
    "guia_beneficios": "resultados",
    "fusion_adquisicion": "fusiones",
    "litigio": "legal",
    "regulatorio": "legal",
    "fraude_contabilidad": "legal",
    "suspension_cotizacion": "legal",
    "macro": "macro",
    "geopolitica": "macro",
}
_MOVE = re.compile(
    r"\b(plunge[sd]?|crash(es|ed)?|tumble[sd]?|sinks?|slump(s|ed)?|plummet(s|ed)?|surge[sd]?|soar(s|ed)?|jump(s|ed)?|"
    r"rall(y|ies|ied)|shares (rise|fall|drop|climb)|stock (rises|falls|drops|climbs)|movers?)\b",
    re.IGNORECASE,
)
_RULES = RuleClassifier()
_SAFE_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_USER_AGENT = "AI-Trader/1.0 (app de escritorio; lector de noticias)"


@dataclass(frozen=True, slots=True)
class Noticia:
    """Una noticia ya lista para la pantalla."""

    id: str
    titular: str
    hora: datetime
    fuentes: tuple[str, ...]
    simbolos: tuple[str, ...] = ()
    resumen: str = ""
    url: str = ""
    llegada: datetime | None = None
    sentimiento_ibkr: float | None = None
    tipo: str = "otras"
    tono: str = "neutra"
    importancia: float = 0.0

    def to_json(self, cartera: Iterable[str]) -> dict[str, Any]:
        held = set(cartera)
        tono = TONO_TEXTO.get(self.tono)
        return {
            "id": self.id,
            "titular": self.titular,
            "resumen": self.resumen,
            "hora": self.hora.isoformat(),
            "llegada": None if self.llegada is None else self.llegada.isoformat(),
            "fuentes": list(self.fuentes),
            "simbolos": list(self.simbolos),
            "url": self.url,
            "tipo": self.tipo,
            "tono": self.tono,
            "importancia": round(self.importancia, 2),
            "sentimiento_ibkr": self.sentimiento_ibkr,
            "en_cartera": any(s in held for s in self.simbolos),
            "explicacion": EXPLICACION[self.tipo] + (f" En general, {tono}." if tono else ""),
        }


def classify(n: Noticia) -> Noticia:
    """Pone tipo, tono e importancia con las reglas del motor (deterministas) y una regla para analistas."""
    item = NewsItem(news_id=n.id or "x", provider="app", published_at=n.hora, headline=n.titular, summary=n.resumen)
    cls = _RULES.classify(item, classified_at=n.hora)
    text = f"{n.titular} {n.resumen}"
    tono = cls.direction
    if any(f.startswith("SEC") for f in n.fuentes):
        tipo = "oficial"
    elif "BRFUPDN" in n.id or _ANALYST.search(text):
        tipo = "analistas"
        if _ANALYST_UP.search(text):
            tono = "positiva"
        elif _ANALYST_DOWN.search(text):
            tono = "negativa"
    elif cls.category in _CATEGORY_TO_TIPO:
        tipo = _CATEGORY_TO_TIPO[cls.category]
    elif _MOVE.search(text):
        tipo = "movimiento"
    else:
        tipo = "otras"
    importancia = cls.severity
    if tipo == "analistas":
        importancia = max(importancia, 0.55)
    elif tipo == "oficial":
        importancia = max(importancia, 0.5)
    if n.sentimiento_ibkr is not None and tono == "neutra" and abs(n.sentimiento_ibkr) >= 0.5:
        tono = "positiva" if n.sentimiento_ibkr > 0 else "negativa"
    return replace(n, tipo=tipo, tono=tono, importancia=importancia)


def _key(titular: str) -> str:
    return re.sub(r"[\W_]+", " ", titular.lower()).strip()[:90]


# El mismo titular con más horas de diferencia es otra noticia: hay secciones que se titulan igual cada día.
SAME_STORY = timedelta(hours=20)


def merge(groups: Iterable[Iterable[Noticia]]) -> list[Noticia]:
    """Junta las noticias de todas las fuentes: el mismo titular (o el mismo id) cuenta una vez, con todas sus
    fuentes y símbolos. Gana la hora más temprana. De la más reciente a la más antigua."""
    out: dict[str, Noticia] = {}
    alias: dict[str, str] = {}
    for group in groups:
        for n in group:
            k = alias.get(n.id)
            if k is None:
                k = alias.get(_key(n.titular))
                if k is not None and abs(out[k].hora - n.hora) > SAME_STORY:
                    k = None
            if k is None:
                k = n.id
                out[k] = n
            else:
                old = out[k]
                out[k] = replace(
                    old,
                    fuentes=tuple(dict.fromkeys((*old.fuentes, *n.fuentes))),
                    simbolos=tuple(dict.fromkeys((*old.simbolos, *n.simbolos))),
                    hora=min(old.hora, n.hora),
                    resumen=old.resumen or n.resumen,
                    url=old.url or n.url,
                    llegada=old.llegada or n.llegada,
                    sentimiento_ibkr=old.sentimiento_ibkr if old.sentimiento_ibkr is not None else n.sentimiento_ibkr,
                )
            alias[n.id] = k
            alias[_key(n.titular) or n.id] = k
    return sorted((classify(n) for n in out.values()), key=lambda n: (n.hora, n.id), reverse=True)


# ---------------------------------------------------------------------------------------------------- almacén


def _parse_dt(text: str | None) -> datetime | None:
    if not text:
        return None
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _ibkr_meta(summary: str) -> tuple[str, float | None]:
    """``[BRFUPDN] A:800015:L:en:K:-0.97:C:0.97`` → (``BRFUPDN``, -0.97)."""
    m = re.match(r"^\[([A-Z0-9\-]+)\]\s*(.*)$", summary)
    if m is None:
        return "", None
    code, meta = m.group(1), m.group(2)
    k = re.search(r"(?:^|:)K:(-?\d+(?:\.\d+)?)", meta)
    return code, (float(k.group(1)) if k else None)


def read_store(path: Path, *, since: datetime, limit: int = 2000) -> list[Noticia]:
    """Lee el almacén del motor en solo lectura (nunca lo crea ni lo bloquea). Sin archivo → ``[]``."""
    if not path.exists():
        return []
    uri = "file:" + urllib.parse.quote(str(path.resolve()).replace("\\", "/")) + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=2)
    try:
        rows = db.execute(
            "SELECT news_id, provider, published_at, received_at, headline, summary, symbols, url FROM news "
            "WHERE COALESCE(received_at, published_at) >= ? ORDER BY published_at DESC LIMIT ?",
            (since.astimezone(UTC).isoformat(), int(limit)),
        ).fetchall()
    finally:
        db.close()
    out: list[Noticia] = []
    for news_id, provider, published, received, headline, summary, symbols, url in rows:
        hora = _parse_dt(str(published))
        if hora is None:
            continue
        resumen, sent = str(summary or ""), None
        if provider == "ibkr":
            code, sent = _ibkr_meta(resumen)
            fuente = IBKR_PROVEEDORES.get(code, f"IBKR {code}".strip())
            resumen = ""
        else:
            fuente = {"finnhub": "Finnhub"}.get(str(provider), str(provider))
        out.append(
            Noticia(
                id=f"{provider}:{news_id}",
                titular=str(headline),
                hora=hora,
                fuentes=(fuente,),
                simbolos=tuple(json.loads(symbols or "[]")),
                resumen=resumen,
                url=str(url or ""),
                llegada=_parse_dt(received),
                sentimiento_ibkr=sent,
            )
        )
    return out


# ---------------------------------------------------------------------------------------------------- red


def _http_get(url: str, headers: Mapping[str, str]) -> str:  # pragma: no cover - red real, nunca en tests
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, **headers})  # noqa: S310 - https fijas
    with urllib.request.urlopen(req, timeout=10) as response:  # noqa: S310
        return str(response.read(3_000_000).decode("utf-8", errors="replace"))


def _reason(exc: Exception) -> str:
    """Por qué no ha contestado una fuente, en palabras: «URLError» no le dice nada a nadie."""
    if isinstance(exc, urllib.error.HTTPError):
        known = {401: "la clave no vale", 403: "no da permiso", 429: "demasiadas peticiones seguidas"}
        return known.get(exc.code, f"su servidor da error {exc.code}")
    return "sin conexión" if isinstance(exc, OSError) else "su respuesta no se entiende"


def _safe_xml(text: str) -> ElementTree.Element:
    """XML de una fuente externa: sin DOCTYPE ni entidades (evita las «bombas» de entidades)."""
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("XML con DOCTYPE/ENTITY rechazado")
    return ElementTree.fromstring(text)  # noqa: S314 - DOCTYPE y entidades rechazados arriba


def _https(url: str) -> str:
    return url if url.startswith("https://") else ""


def finnhub_market(http: HttpGet, key: str) -> list[Noticia]:
    rows = json.loads(
        http("https://finnhub.io/api/v1/news?" + urllib.parse.urlencode({"category": "general", "token": key}), {})
    )
    return [
        Noticia(
            id=f"finnhub:general:{r['id']}",
            titular=str(r["headline"]),
            hora=datetime.fromtimestamp(int(r["datetime"]), UTC),
            fuentes=(f"Finnhub · {r.get('source') or 'mercado'}",),
            resumen=str(r.get("summary") or "")[:600],
            url=_https(str(r.get("url") or "")),
        )
        for r in rows
        if r.get("headline") and "id" in r and "datetime" in r
    ]


def finnhub_company(http: HttpGet, key: str, symbol: str, today: date) -> list[Noticia]:
    query = {"symbol": symbol, "from": (today - timedelta(days=3)).isoformat(), "to": today.isoformat(), "token": key}
    rows = json.loads(http("https://finnhub.io/api/v1/company-news?" + urllib.parse.urlencode(query), {}))
    return [
        Noticia(
            id=f"finnhub:{symbol}:{r['id']}",
            titular=str(r["headline"]),
            hora=datetime.fromtimestamp(int(r["datetime"]), UTC),
            fuentes=(f"Finnhub · {r.get('source') or symbol}",),
            simbolos=(symbol,),
            resumen=str(r.get("summary") or "")[:600],
            url=_https(str(r.get("url") or "")),
        )
        for r in rows[:30]
        if r.get("headline") and "id" in r and "datetime" in r
    ]


def finnhub_consensus(http: HttpGet, key: str, symbol: str) -> dict[str, Any] | None:
    rows = json.loads(
        http(
            "https://finnhub.io/api/v1/stock/recommendation?"
            + urllib.parse.urlencode({"symbol": symbol, "token": key}),
            {},
        )
    )
    if not rows:
        return None
    r = rows[0]
    counts = {k: int(r.get(k) or 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
    total = sum(counts.values())
    if total == 0:
        return None
    buy, sell = counts["strongBuy"] + counts["buy"], counts["sell"] + counts["strongSell"]
    texto = (
        f"{buy} de {total} analistas dicen comprar"
        if buy >= max(counts["hold"], sell)
        else f"{counts['hold']} de {total} analistas dicen mantener"
        if counts["hold"] >= sell
        else f"{sell} de {total} analistas dicen vender"
    )
    return {
        "simbolo": symbol,
        "periodo": str(r.get("period", "")),
        "compra_fuerte": counts["strongBuy"],
        "compra": counts["buy"],
        "mantener": counts["hold"],
        "venta": counts["sell"],
        "venta_fuerte": counts["strongSell"],
        "resumen": texto,
    }


def finnhub_earnings(http: HttpGet, key: str, symbols: Sequence[str], today: date) -> list[dict[str, Any]]:
    query = {"from": today.isoformat(), "to": (today + timedelta(days=14)).isoformat(), "token": key}
    data = json.loads(http("https://finnhub.io/api/v1/calendar/earnings?" + urllib.parse.urlencode(query), {}))
    wanted = set(symbols)
    hours = {"bmo": "antes de abrir", "amc": "tras el cierre", "dmh": "durante la sesión"}
    out = [
        {
            "simbolo": str(r["symbol"]),
            "fecha": str(r["date"]),
            "hora": hours.get(str(r.get("hour") or ""), "hora sin confirmar"),
            "eps_estimado": r.get("epsEstimate"),
        }
        for r in (data.get("earningsCalendar") or [])
        if r.get("symbol") in wanted and r.get("date")
    ]
    return sorted(out, key=lambda r: (r["fecha"], r["simbolo"]))


def yahoo_rss(http: HttpGet, symbol: str) -> list[Noticia]:
    query = urllib.parse.urlencode({"s": symbol, "region": "US", "lang": "en-US"})
    root = _safe_xml(http(f"https://feeds.finance.yahoo.com/rss/2.0/headline?{query}", {}))
    out: list[Noticia] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        when = item.findtext("pubDate")
        if not title or not when:
            continue
        link = _https((item.findtext("link") or "").strip())
        out.append(
            Noticia(
                id=f"yahoo:{(item.findtext('guid') or link or title)[:200]}",
                titular=title,
                hora=parsedate_to_datetime(when).astimezone(UTC),
                fuentes=("Yahoo Finanzas",),
                simbolos=(symbol,),
                resumen=(item.findtext("description") or "").strip()[:600],
                url=link,
            )
        )
    return out[:20]


_ATOM = "{http://www.w3.org/2005/Atom}"


def sec_filings(http: HttpGet, symbol: str) -> list[Noticia]:
    query = urllib.parse.urlencode(
        {"action": "getcompany", "CIK": symbol, "type": "8-K", "owner": "include", "count": "10", "output": "atom"}
    )
    root = _safe_xml(http(f"https://www.sec.gov/cgi-bin/browse-edgar?{query}", {"Accept": "application/atom+xml"}))
    out: list[Noticia] = []
    for entry in root.iter(f"{_ATOM}entry"):
        title = (entry.findtext(f"{_ATOM}title") or "").strip()
        updated = entry.findtext(f"{_ATOM}updated")
        link = entry.find(f"{_ATOM}link")
        if not title or not updated:
            continue
        summary = re.sub(r"<[^>]+>", " ", entry.findtext(f"{_ATOM}summary") or "")
        out.append(
            Noticia(
                id=f"sec:{entry.findtext(f'{_ATOM}id') or title}",
                titular=f"{symbol}: aviso oficial {title}",
                hora=datetime.fromisoformat(updated).astimezone(UTC),
                fuentes=("SEC (oficial)",),
                simbolos=(symbol,),
                resumen=re.sub(r"\s+", " ", summary).strip()[:400],
                url=_https(link.get("href", "") if link is not None else ""),
            )
        )
    return out


# ---------------------------------------------------------------------------------------------------- servicio


@dataclass
class _Fuente:
    id: str
    nombre: str
    estado: str = "pendiente"  # activa · sin_clave · sin_datos · error · pendiente
    detalle: str = ""
    noticias: int = 0
    hora: datetime | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "nombre": self.nombre,
            "estado": self.estado,
            "detalle": self.detalle,
            "noticias": self.noticias,
            "hora": None if self.hora is None else self.hora.isoformat(),
        }


@dataclass
class _Cache:
    noticias: list[Noticia] = field(default_factory=list)
    consenso: list[dict[str, Any]] = field(default_factory=list)
    resultados: list[dict[str, Any]] = field(default_factory=list)
    simbolos: tuple[str, ...] = ()
    hora: datetime | None = None


class NoticiasService:
    """Junta las fuentes. ``vista`` responde al momento; la red se pide en un hilo aparte cada ``ttl``."""

    def __init__(
        self,
        store_path: Callable[[], Path | None],
        cartera: Callable[[], Sequence[str]],
        finnhub_key: Callable[[], str | None],
        *,
        http_get: HttpGet = _http_get,
        ttl: timedelta = timedelta(minutes=5),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        background: bool = True,
        max_symbols: int = 12,
    ) -> None:
        self._store_path = store_path
        self._cartera = cartera
        self._key = finnhub_key
        self._http = http_get
        self._ttl = ttl
        self._clock = clock
        self._background = background
        self._max = max_symbols
        self._cache = _Cache()
        self._last: dict[str, Any] = {}  # lo último que respondió cada fuente (la usa solo ``refresh``)
        self._extra: dict[str, datetime] = {}  # valores buscados, el último buscado al final
        self._lock = threading.Lock()
        self._running = False
        self._fuentes: dict[str, _Fuente] = {
            f.id: f
            for f in (
                _Fuente("motor", "IBKR gratis (Briefing.com, Dow Jones) vía el motor"),
                _Fuente("finnhub", "Finnhub (clave gratis)"),
                _Fuente("yahoo", "Yahoo Finanzas"),
                _Fuente("sec", "SEC EDGAR (avisos oficiales 8-K)"),
            )
        }

    # -- red

    def _symbols(self) -> tuple[str, ...]:
        now = self._clock()
        with self._lock:
            for s, t in list(self._extra.items()):
                if now - t > timedelta(hours=2):
                    del self._extra[s]
            extra = tuple(reversed(self._extra))  # el último buscado, el primero: el tope no lo deja fuera
        held = tuple(s for s in self._cartera() if _SAFE_SYMBOL.match(s))
        return tuple(dict.fromkeys((*extra, *held)))[: self._max]

    def _mark(self, fid: str, estado: str, detalle: str = "", n: int = 0) -> None:
        f = self._fuentes[fid]
        f.estado, f.detalle, f.noticias, f.hora = estado, detalle, n, self._clock()

    def refresh(self) -> None:
        """Pide todo a la red (bloquea). La fuente que falla se marca, se queda con lo último que dio y no para a las
        demás."""
        now = self._clock()
        symbols = self._symbols()
        groups: list[list[Noticia]] = []
        consenso: list[dict[str, Any]] = []
        resultados: list[dict[str, Any]] = []
        last: dict[str, Any] = {}

        def ask(slot: str, label: str, call: Callable[[], Any], errors: list[str]) -> Any:
            try:
                last[slot] = call()
            except Exception as exc:  # noqa: BLE001 - una fuente caída no tapa a las demás
                errors.append(f"{label}: {_reason(exc)}")
                if slot in self._last:
                    last[slot] = self._last[slot]
            return last.get(slot)

        key = self._key()
        if not key:
            self._mark("finnhub", "sin_clave", "Pon la clave gratis de finnhub.io en Configuración del bot.")
        else:
            got: list[Noticia] = []
            errors: list[str] = []
            calls: list[tuple[str, Callable[[], Any]]] = [("mercado", lambda: finnhub_market(self._http, key))]
            calls += [(s, partial(finnhub_company, self._http, key, s, now.date())) for s in symbols]
            for name, call in calls:
                got += ask(f"finnhub:{name}", name, call, errors) or []
            for s in symbols:
                c = ask(f"consenso:{s}", f"consenso {s}", partial(finnhub_consensus, self._http, key, s), errors)
                if c:
                    consenso.append(c)
            if symbols:
                earnings = partial(finnhub_earnings, self._http, key, symbols, now.date())
                found = ask("resultados", "resultados", earnings, errors) or []
                resultados = [r for r in found if r["simbolo"] in symbols and r["fecha"] >= now.date().isoformat()]
            groups.append(got)
            ok = len(errors) < len(calls) + len(symbols) + (1 if symbols else 0)
            self._mark("finnhub", "activa" if ok else "error", "; ".join(errors[:3]), len(got))

        for fid, fetch in (("yahoo", yahoo_rss), ("sec", sec_filings)):
            if not symbols:
                self._mark(fid, "sin_datos", "No hay posiciones abiertas: busca un valor para verlo aquí.")
                continue
            got, errors = [], []
            for s in symbols:
                got += ask(f"{fid}:{s}", s, partial(fetch, self._http, s), errors) or []
            groups.append(got)
            self._mark(fid, "error" if len(errors) == len(symbols) else "activa", "; ".join(errors[:3]), len(got))

        self._last = last
        with self._lock:
            self._cache = _Cache(merge(groups), consenso, resultados, symbols, now)

    def _maybe_refresh(self, force: bool = False) -> bool:
        """Lanza ``refresh`` en segundo plano si toca. Devuelve True si hay uno en marcha."""
        with self._lock:
            stale = self._cache.hora is None or self._clock() - self._cache.hora >= self._ttl
            if self._running or not (stale or force):
                return self._running
            self._running = True

        def run() -> None:
            try:
                self.refresh()
            finally:
                with self._lock:
                    self._running = False

        if self._background:
            threading.Thread(target=run, name="noticias", daemon=True).start()
        else:
            run()
        return self._background

    # -- vista

    def vista(
        self,
        *,
        simbolo: str | None = None,
        tipo: str | None = None,
        solo_cartera: bool = False,
        importantes: bool = False,
        horas: int = 72,
        limite: int = 150,
    ) -> dict[str, Any]:
        force = False
        if simbolo:
            simbolo = simbolo.strip().upper()
            if not _SAFE_SYMBOL.match(simbolo):
                raise ValueError("símbolo no válido")
            with self._lock:
                # Mientras no haya entrado en una pasada, se pide otra (si había una en marcha, salió sin él).
                force = simbolo not in self._cache.simbolos
                self._extra.pop(simbolo, None)
                self._extra[simbolo] = self._clock()
        if tipo is not None and tipo not in TIPOS:
            raise ValueError(f"tipo debe ser uno de {', '.join(TIPOS)}")
        actualizando = self._maybe_refresh(force)
        now = self._clock()
        since = now - timedelta(hours=max(1, min(horas, 24 * 14)))

        motor = self._del_motor(since)
        with self._lock:
            cache = self._cache
        cartera = tuple(self._cartera())
        elegidas = [
            n
            for n in merge([motor, cache.noticias])
            if n.hora >= since
            and (simbolo is None or simbolo in n.simbolos)
            and (not solo_cartera or any(s in cartera for s in n.simbolos))
            and (not importantes or n.importancia >= 0.6)
        ]
        conteo = {t: 0 for t in TIPOS}  # cuántas saldrían al pulsar cada tipo, con los demás filtros puestos
        for n in elegidas:
            conteo[n.tipo] += 1
        rows = [n for n in elegidas if tipo is None or n.tipo == tipo]
        return {
            "actualizado": None if cache.hora is None else cache.hora.isoformat(),
            "actualizando": actualizando,
            "total": len(rows),
            "noticias": [n.to_json(cartera) for n in rows[: max(1, min(limite, 500))]],
            "tipos": conteo,
            "cartera": list(cartera),
            "fuentes": [f.to_json() for f in self._fuentes.values()],
            "consenso": [c for c in cache.consenso if simbolo is None or c["simbolo"] == simbolo],
            "proximos_resultados": cache.resultados,
            "comparativa": list(COMPARATIVA),
        }

    def _del_motor(self, since: datetime) -> list[Noticia]:
        """Lo grabado por el motor. Si el almacén no se puede leer (ocupado, dañado) se marca y sigue sin él."""
        path = self._store_path()
        try:
            if path is None or not path.exists():
                self._mark("motor", "sin_datos", "El motor aún no ha grabado noticias (se activan con ibkr_news).")
                return []
            motor = read_store(path, since=since)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self._mark("motor", "error", f"{type(exc).__name__}: {exc}")
            return []
        self._mark("motor", "activa" if motor else "sin_datos", "" if motor else "Sin noticias recientes.", len(motor))
        return motor

    def buscar(self, noticia_id: str, *, horas: int = 24 * 14) -> Noticia | None:
        motor = self._del_motor(self._clock() - timedelta(hours=horas))
        with self._lock:
            cache = self._cache
        return next((n for n in merge([motor, cache.noticias]) if n.id == noticia_id), None)


def explain_prompt(n: Noticia) -> tuple[str, dict[str, Any]]:
    """Pregunta para Claude: explicar una noticia en sencillo, en español. Solo explica (principio 6)."""
    prompt = (
        "Explica esta noticia financiera en español sencillo, para alguien que empieza, en 3-4 frases: qué ha pasado, "
        "por qué puede importar al precio y qué NO sabemos todavía. No des consejos de compra o venta."
    )
    return prompt, {
        "noticia": {
            "titular": n.titular,
            "resumen": n.resumen,
            "fuentes": list(n.fuentes),
            "valores": list(n.simbolos),
            "hora_utc": n.hora.isoformat(),
            "tipo_por_reglas": n.tipo,
        }
    }


def default_store_path() -> Path | None:  # pragma: no cover - lee la config real
    """``news_v1.store_path`` de ``config/events`` (relativa = desde la carpeta de trabajo, como el motor)."""
    from core.paths import project_root
    from events.news.settings import load_news_settings

    try:
        path = load_news_settings().store_path
    except (OSError, ValueError):
        return None
    return path if path.is_absolute() else project_root() / path


class ExplicarIn(BaseModel):
    id: str = Field(min_length=1, max_length=400)


def add_routes(
    app: FastAPI,
    svc: NoticiasService,
    deps: Sequence[Any],
    explain: Callable[[str, dict[str, Any]], str],
) -> None:
    """``GET /noticias`` (todo junto, filtrable) y ``POST /noticias/explicar`` (Claude lo explica en sencillo)."""
    guard = list(deps)

    @app.get("/noticias", dependencies=guard)
    def noticias(
        simbolo: str | None = None,
        tipo: str | None = None,
        cartera: bool = False,
        importantes: bool = False,
        horas: int = 72,
        limite: int = 150,
    ) -> dict[str, Any]:
        try:
            return svc.vista(
                simbolo=simbolo or None,
                tipo=tipo or None,
                solo_cartera=cartera,
                importantes=importantes,
                horas=horas,
                limite=limite,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/noticias/explicar", dependencies=guard)
    def explicar(body: ExplicarIn) -> dict[str, Any]:
        n = svc.buscar(body.id)
        if n is None:
            raise HTTPException(404, "esa noticia ya no está en la lista")
        prompt, context = explain_prompt(n)
        return {"id": n.id, "explicacion": explain(prompt, context)}
