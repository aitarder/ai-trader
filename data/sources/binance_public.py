"""Lector del archivo público de Binance (data.binance.vision) para listados y velas diarias de cripto (C17).

Incluye pares ya retirados, así que sirve para un universo cripto sin supervivientes. Las funciones ``parse_*``
trabajan sobre texto/bytes ya descargados (así se prueban sin red). ``fetch_text`` descarga con ``urllib`` y se
puede sustituir por otra función (``fetch=``) para tests o para cachear.

Limitaciones: la fecha de alta/baja sale de los ficheros MENSUALES (precisión de mes: primer día del primer mes y
último día del último mes publicado); un par se da por vivo si publicó el mes en curso o el anterior. La hora de
las velas diarias son 00:00 UTC; el timestamp de ``RawBar`` es el CIERRE (apertura + 1 día).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote as url_quote
from urllib.request import urlopen

from core.contracts import AssetClass, Instrument
from data.models import RawBar
from data.universe import Listing

BUCKET_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
KLINES_PREFIX = "data/spot/monthly/klines/"
QUOTE_ASSETS = ("USDT", "USDC", "BUSD", "FDUSD", "TUSD", "EUR", "BTC", "ETH", "BNB")  # de más a menos específico
EXCHANGE = "BINANCE"

_PREFIX_RE = re.compile(r"<Prefix>([^<]+)</Prefix>")
_KEY_RE = re.compile(r"<Key>([^<]+)</Key>")
_MONTH_RE = re.compile(r"-(\d{4})-(\d{2})\.zip$")
_NEXT_RE = re.compile(r"<NextMarker>([^<]+)</NextMarker>")


def fetch_text(url: str, timeout: float = 30.0) -> str:
    """Descarga un texto por HTTPS (solo ``https://``)."""
    if not url.startswith("https://"):
        raise ValueError("solo se permiten URLs https")
    with urlopen(url, timeout=timeout) as response:  # noqa: S310 - esquema comprobado arriba
        return str(response.read().decode("utf-8"))


def split_pair(symbol: str) -> tuple[str, str]:
    """``BTCUSDT`` → (``BTC``, ``USDT``). Error si la cotizada no es una conocida."""
    for quote in QUOTE_ASSETS:
        if symbol.endswith(quote) and len(symbol) > len(quote):
            return symbol[: -len(quote)], quote
    raise ValueError(f"par con cotizada desconocida: {symbol}")


def parse_symbols(listing_xml: str) -> list[str]:
    """Pares (``BTCUSDT``...) de un listado S3 con ``delimiter=/`` bajo ``data/spot/monthly/klines/``."""
    symbols = []
    for prefix in _PREFIX_RE.findall(listing_xml):
        if prefix.startswith(KLINES_PREFIX) and prefix.endswith("/"):
            name = prefix[len(KLINES_PREFIX) : -1]
            if name and "/" not in name:
                symbols.append(name)
    return sorted(set(symbols))


def parse_months(listing_xml: str) -> list[tuple[int, int]]:
    """Meses (año, mes) de los ficheros ``.zip`` de un listado S3 de un par."""
    months = {
        (int(m.group(1)), int(m.group(2))) for key in _KEY_RE.findall(listing_xml) if (m := _MONTH_RE.search(key))
    }
    return sorted(months)


def listing_from_months(symbol: str, months: list[tuple[int, int]], today: date) -> Listing:
    """``Listing`` de un par a partir de sus meses publicados (precisión de mes, ver docstring del módulo)."""
    if not months:
        raise ValueError(f"{symbol}: sin ficheros mensuales")
    base, quote = split_pair(symbol)
    first_year, first_month = months[0]
    last_year, last_month = months[-1]
    prev = today.replace(day=1) - timedelta(days=1)
    alive = (last_year, last_month) >= (prev.year, prev.month)
    listed_to = None
    if not alive:
        next_month = date(last_year + (last_month == 12), last_month % 12 + 1, 1)
        listed_to = next_month - timedelta(days=1)
    return Listing(
        id=f"{EXCHANGE}:{symbol}",
        instrument=Instrument(f"{base}/{quote}", AssetClass.CRYPTO, currency=quote, exchange=EXCHANGE),
        listed_from=date(first_year, first_month, 1),
        listed_to=listed_to,
        delist_reason="" if alive else "retirado de Binance (último mes publicado)",
    )


def _to_utc(raw: int) -> datetime:
    # Binance spot pasó de milisegundos a microsegundos en 2025.
    seconds = raw / 1_000_000 if raw > 10**14 else raw / 1000
    return datetime.fromtimestamp(seconds, tz=UTC)


def parse_klines_csv(text: str) -> list[RawBar]:
    """Velas diarias (``open_time, open, high, low, close, volume, ...``) → ``RawBar`` fechadas por CIERRE."""
    bars: list[RawBar] = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0].strip().isdigit():  # cabecera o línea vacía
            continue
        opened = _to_utc(int(row[0]))
        bars.append(
            RawBar(
                timestamp=opened + timedelta(days=1),
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=float(row[5]),
            )
        )
    return bars


def parse_klines_zip(data: bytes) -> list[RawBar]:
    """Lo mismo que ``parse_klines_csv`` sobre un ``.zip`` de Binance (un solo CSV dentro)."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = [n for n in zf.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise ValueError("se esperaba un único CSV dentro del zip")
        if zf.getinfo(names[0]).file_size > 50_000_000:
            raise ValueError("CSV demasiado grande")
        return parse_klines_csv(zf.read(names[0]).decode("utf-8"))


def _index_pages(fetch: Callable[[str], str]) -> Iterator[str]:
    """El listado de pares, página a página: S3 da como mucho 1.000 por petición y Binance tiene más de 3.000."""
    marker = ""
    while True:
        page = fetch(
            f"{BUCKET_URL}?delimiter=/&prefix={KLINES_PREFIX}" + (f"&marker={url_quote(marker)}" if marker else "")
        )
        yield page
        found = _NEXT_RE.search(page)
        if found is None or "<IsTruncated>true</IsTruncated>" not in page:
            return
        if found.group(1) <= marker:
            raise ValueError("el listado de Binance no avanza: la lista de pares saldría incompleta")
        marker = found.group(1)


def load_listings(
    quote: str = "USDT", *, today: date | None = None, fetch: Callable[[str], str] = fetch_text
) -> list[Listing]:
    """Descarga los listados de todos los pares con cotizada ``quote`` (una petición por par: tarda)."""
    now = today or datetime.now(UTC).date()
    symbols = {symbol for page in _index_pages(fetch) for symbol in parse_symbols(page)}
    listings: list[Listing] = []
    for symbol in sorted(symbols):
        if not symbol.endswith(quote):
            continue
        xml = fetch(f"{BUCKET_URL}?prefix={KLINES_PREFIX}{url_quote(symbol)}/1d/")  # hay pares con letras chinas
        months = parse_months(xml)
        if months:
            listings.append(listing_from_months(symbol, months, now))
    return listings
