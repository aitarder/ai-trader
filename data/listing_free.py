"""Listado gratuito de valores (cotizados y deslistados) de Alpha Vantage → CSV de universo de C16 (bloque C18).

Versión gratuita (decisión del 7 dic: nada de Sharadar). La función ``LISTING_STATUS`` de Alpha Vantage devuelve un
CSV con ``symbol, name, exchange, assetType, ipoDate, delistingDate, status``: ``state=active`` (valores cotizados
hoy) y ``state=delisted`` (deslistados). Con ``listing_status_rows`` / ``build_universe_csv`` se obtiene el CSV
``id, symbol, asset_class, exchange, currency, listed_from, listed_to`` que lee ``data.universe.load_universe_csv``.

LIMITACIONES (importantes, para no fiarse de más):

- **``listed_from`` es la ``ipoDate`` de Alpha Vantage**, la fecha de salida a bolsa que da la fuente; no hemos podido
  comprobar que sea el primer día de cotización con ese ticker (puede ser la fecha de la OPV original de una empresa
  que cambió de ticker o de bolsa). Se marca en la columna extra ``listed_from_quality``: ``av_ipo_date``, o
  ``assumed`` si la fuente no da fecha y se pidió suponer una (``missing_ipo_date``). Sin fecha y sin suposición, la
  fila se OMITE y se cuenta en el informe (no se inventa que existía antes de tiempo).
- **No hay identificador permanente real.** El ``id`` es ``av:<SÍMBOLO>:<ipoDate>`` (estable mientras la fuente no
  corrija la fecha). Dos empresas que reutilizan un ticker tienen fechas distintas y por tanto ids distintos, pero
  un cambio de ticker de la misma empresa aparece como dos valores sin vínculo entre sí.
- Solo da la lista, no precios (para eso, ver I2). Solo acciones y ETF de EE. UU. Cobertura histórica de los
  deslistados sin verificar (la documentación pública no la indica). El plan gratis permite 25 peticiones al día
  (``build_universe_csv`` hace 2).
- Los periodos de un mismo ticker y bolsa que se solapan (dato sucio) no caben en ``MemoryUniverse``: se queda el
  primero por fecha de inicio y el resto se omite y se cuenta en el informe.

La clave de API se lee de la variable de entorno ``ALPHAVANTAGE_API_KEY``; nunca va en el repo. Alpha Vantage solo
admite la clave como parámetro de la URL: los mensajes de error no incluyen la URL.
"""

from __future__ import annotations

import csv
import io
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from core.contracts import AssetClass
from data.universe import CSV_COLUMNS

EXTRA_COLUMNS = ("delist_reason", "listed_from_quality")
QUALITY_SOURCE = "av_ipo_date"
QUALITY_ASSUMED = "assumed"
_ASSET_TYPES = {"stock": AssetClass.STOCK, "etf": AssetClass.ETF}
_EXPECTED_HEADER = {"symbol", "exchange", "assettype", "ipodate", "delistingdate"}


class ListingUnavailable(Exception):  # noqa: N818 - nombre de la API pública del bloque
    """El listado no se pudo leer (sin red, límite de peticiones, clave rechazada, respuesta ilegible)."""


class ListingStatusClient(Protocol):
    """Lo mínimo que se pide a un cliente: el texto CSV de ``LISTING_STATUS`` para ``state`` (active | delisted)."""

    def listing_status(self, state: str) -> str: ...


class AlphaVantageListingClient:
    """Cliente real de ``LISTING_STATUS`` (plan gratis)."""

    def __init__(self, api_key: str, *, base_url: str = "https://www.alphavantage.co/query", timeout: float = 30.0):
        if not api_key:
            raise ValueError("AlphaVantageListingClient necesita una clave de API")
        if not base_url.startswith("https://"):
            raise ValueError("base_url debe empezar por https://")
        self._api_key = api_key
        self._base_url = base_url
        self._timeout = timeout

    @classmethod
    def from_env(cls, env_var: str = "ALPHAVANTAGE_API_KEY", **kwargs: Any) -> AlphaVantageListingClient:
        key = os.environ.get(env_var, "").strip()
        if not key:
            raise ValueError(f"falta la variable de entorno {env_var} con la clave de Alpha Vantage")
        return cls(key, **kwargs)

    def listing_status(self, state: str) -> str:
        if state not in ("active", "delisted"):
            raise ValueError("state debe ser 'active' o 'delisted'")
        query = urllib.parse.urlencode({"function": "LISTING_STATUS", "state": state, "apikey": self._api_key})
        request = urllib.request.Request(f"{self._base_url}?{query}")  # noqa: S310 - https validado
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                return str(response.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            raise ListingUnavailable(f"Alpha Vantage respondió HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ListingUnavailable(f"Alpha Vantage no disponible ({type(exc).__name__})") from None


def parse_listing_csv(text: str) -> list[dict[str, str]]:
    """Filas del CSV de ``LISTING_STATUS`` con las claves en minúsculas.

    Si la respuesta no es el CSV esperado (Alpha Vantage devuelve un JSON con un aviso de límite de peticiones o de
    clave inválida) lanza ``ListingUnavailable``.
    """
    reader = csv.DictReader(io.StringIO(text.strip()))
    names = {(n or "").strip().lower() for n in (reader.fieldnames or ())}
    if not names >= _EXPECTED_HEADER:
        raise ListingUnavailable("respuesta de Alpha Vantage sin cabecera de LISTING_STATUS (¿límite de peticiones?)")
    return [{(k or "").strip().lower(): (v or "").strip() for k, v in row.items()} for row in reader]


@dataclass(slots=True)
class ConversionReport:
    """Qué se convirtió y qué se omitió (con el motivo), para no perder filas en silencio."""

    converted: int = 0
    assumed_listed_from: int = 0
    skipped: dict[str, list[str]] = field(default_factory=dict)

    def skip(self, reason: str, symbol: str) -> None:
        self.skipped.setdefault(reason, []).append(symbol)

    @property
    def skipped_count(self) -> int:
        return sum(len(v) for v in self.skipped.values())


def _date(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        return None  # vacío, "null" u otro formato


def listings_to_universe_rows(
    active: Sequence[Mapping[str, str]],
    delisted: Sequence[Mapping[str, str]],
    *,
    missing_ipo_date: date | None = None,
) -> tuple[list[dict[str, str]], ConversionReport]:
    """Convierte las filas de Alpha Vantage a filas del CSV de universo de C16 (orden estable por id).

    ``missing_ipo_date``: fecha a suponer cuando la fuente no da ``ipoDate`` (marcada ``assumed``); ``None`` = omitir.
    Los cotizados dejan ``listed_to`` vacío. Un valor cotizado cuya fila dice ``delistingDate`` se trata como
    deslistado en esa fecha.
    """
    report = ConversionReport()
    candidates: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for source, rows in (("active", active), ("delisted", delisted)):
        for raw in rows:
            symbol = raw.get("symbol", "").strip()
            if not symbol:
                report.skip("sin símbolo", "?")
                continue
            asset = _ASSET_TYPES.get(raw.get("assettype", "").strip().lower())
            if asset is None:
                report.skip(f"tipo de activo no soportado ({raw.get('assettype', '')!r})", symbol)
                continue
            start = _date(raw.get("ipodate", ""))
            quality = QUALITY_SOURCE
            if start is None:
                if missing_ipo_date is None:
                    report.skip("sin ipoDate", symbol)
                    continue
                start, quality = missing_ipo_date, QUALITY_ASSUMED
            end = _date(raw.get("delistingdate", ""))
            if source == "delisted" and end is None:
                report.skip("deslistado sin delistingDate", symbol)
                continue
            if end is not None and end < start:
                report.skip("delistingDate anterior a ipoDate", symbol)
                continue
            row_id = f"av:{symbol.upper()}:{start.isoformat() if quality == QUALITY_SOURCE else 'unknown'}"
            if row_id in seen_ids:
                report.skip("id repetido", symbol)
                continue
            seen_ids.add(row_id)
            candidates.append(
                {
                    "id": row_id,
                    "symbol": symbol.upper(),
                    "asset_class": asset.value,
                    "exchange": raw.get("exchange", "").strip(),
                    "currency": "USD",
                    "listed_from": start.isoformat(),
                    "listed_to": end.isoformat() if end else "",
                    "delist_reason": "delisted (Alpha Vantage)" if end else "",
                    "listed_from_quality": quality,
                }
            )
    rows_out = _drop_overlaps(candidates, report)
    report.converted = len(rows_out)
    report.assumed_listed_from = sum(1 for r in rows_out if r["listed_from_quality"] == QUALITY_ASSUMED)
    return rows_out, report


def _drop_overlaps(rows: list[dict[str, str]], report: ConversionReport) -> list[dict[str, str]]:
    """Quita los periodos solapados de un mismo ticker y bolsa (se queda el de fecha de inicio más antigua)."""
    kept: list[dict[str, str]] = []
    last_end: dict[tuple[str, str], date] = {}
    for row in sorted(rows, key=lambda r: (r["symbol"], r["exchange"], r["listed_from"], r["id"])):
        key = (row["symbol"], row["exchange"])
        start = date.fromisoformat(row["listed_from"])
        if key in last_end and start <= last_end[key]:
            report.skip("periodo solapado con otro del mismo ticker y bolsa", row["symbol"])
            continue
        last_end[key] = date.fromisoformat(row["listed_to"]) if row["listed_to"] else date.max
        kept.append(row)
    return sorted(kept, key=lambda r: r["id"])


def write_universe_csv(rows: Sequence[Mapping[str, str]], path: str | Path) -> None:
    """Escribe el CSV de universo (``CSV_COLUMNS`` + ``delist_reason`` y ``listed_from_quality``)."""
    columns = (*CSV_COLUMNS, *EXTRA_COLUMNS)
    with Path(path).open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def build_universe_csv(
    client: ListingStatusClient, path: str | Path, *, missing_ipo_date: date | None = None
) -> ConversionReport:
    """Pide cotizados y deslistados (2 peticiones), los convierte y escribe el CSV. Devuelve el informe."""
    active = parse_listing_csv(client.listing_status("active"))
    delisted = parse_listing_csv(client.listing_status("delisted"))
    rows, report = listings_to_universe_rows(active, delisted, missing_ipo_date=missing_ipo_date)
    write_universe_csv(rows, path)
    return report
