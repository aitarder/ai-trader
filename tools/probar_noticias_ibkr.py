"""Comprueba qué noticias da IBKR a la cuenta **paper** por la API (proveedores, titulares y un artículo).

Uso (con IB Gateway o TWS abierto y la API activada; ``.env`` como en ``execution/``)::

    python -m tools.probar_noticias_ibkr                      # SPY y AAPL, 10 titulares por símbolo
    python -m tools.probar_noticias_ibkr --simbolos MSFT NVDA --titulares 20
    python -m tools.probar_noticias_ibkr --puerto 4002        # puerto a mano (IB Gateway paper)

Solo LEE: no envía órdenes ni cambia nada en la cuenta. Usa un ``clientId`` propio (el de ``.env`` + ``--desfase``)
para no chocar con el motor si está en marcha. Guarda el resultado en ``docs/pruebas/noticias_ibkr_<fecha>.md``.

Sirve para decidir si merece la pena un lector de noticias de IBKR en ``events/news`` (propuesta en
``docs/propuestas/noticias_ibkr.md``). Proveedores gratis por API según IBKR: BRFUPDN, BRFG y DJNL.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from execution.settings import IbkrSettings


@dataclass(frozen=True, slots=True)
class Headline:
    """Un titular tal como lo da IBKR (``time`` en UTC)."""

    time: datetime
    provider: str
    article_id: str
    text: str


@dataclass(frozen=True, slots=True)
class SymbolNews:
    """Titulares de un símbolo (o el error si IBKR no los dio)."""

    symbol: str
    headlines: tuple[Headline, ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class NewsCheck:
    """Resultado completo de la comprobación."""

    providers: tuple[tuple[str, str], ...]
    symbols: tuple[SymbolNews, ...]
    article_sample: str = ""
    notes: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        """Hay proveedores y al menos un titular."""
        return bool(self.providers) and any(s.headlines for s in self.symbols)


class NewsApi(Protocol):
    """Lo mínimo que se pide a IBKR. Los tests usan uno falso."""

    def providers(self) -> Sequence[tuple[str, str]]: ...

    def headlines(self, symbol: str, provider_codes: Sequence[str], count: int) -> Sequence[Headline]: ...

    def article(self, provider: str, article_id: str) -> str: ...


def run_check(
    api: NewsApi, symbols: Sequence[str], count: int, *, log: Callable[[str], None] = lambda _t: None
) -> NewsCheck:
    """Pide proveedores, titulares por símbolo y el texto del titular más reciente."""
    providers = tuple(api.providers())
    log(f"Proveedores: {', '.join(code for code, _ in providers) or 'ninguno'}")
    notes: list[str] = []
    if not providers:
        notes.append("La cuenta no ve proveedores: revisa en IB Gateway la configuración de noticias de la API.")
        return NewsCheck(providers, (), notes=tuple(notes))
    codes = [code for code, _ in providers]
    per_symbol: list[SymbolNews] = []
    for symbol in symbols:
        try:
            items = tuple(api.headlines(symbol, codes, count))
        except Exception as exc:
            per_symbol.append(SymbolNews(symbol, error=f"{type(exc).__name__}: {exc}"))
            log(f"{symbol}: error {exc}")
            continue
        per_symbol.append(SymbolNews(symbol, items))
        log(f"{symbol}: {len(items)} titulares")
    newest = max((h for s in per_symbol for h in s.headlines), key=lambda h: h.time, default=None)
    sample = ""
    if newest is not None:
        try:
            sample = api.article(newest.provider, newest.article_id)
        except Exception as exc:
            notes.append(f"No se pudo leer el artículo {newest.article_id}: {type(exc).__name__}: {exc}")
    return NewsCheck(providers, tuple(per_symbol), sample, tuple(notes))


def report(check: NewsCheck, now: datetime) -> str:
    """Informe en Markdown para ``docs/pruebas``."""
    lines = [f"# Noticias de IBKR en la cuenta paper ({now:%Y-%m-%d %H:%M} UTC)", ""]
    lines.append("Resultado: **" + ("hay noticias" if check.ok else "sin noticias") + "**")
    lines += ["", "## Proveedores", ""]
    lines += [f"- `{code}`: {name}" for code, name in check.providers] or ["- ninguno"]
    for sym in check.symbols:
        lines += ["", f"## {sym.symbol}", ""]
        if sym.error:
            lines.append(f"- Error: {sym.error}")
            continue
        if not sym.headlines:
            lines.append("- Sin titulares")
        by_provider: dict[str, int] = {}
        for h in sym.headlines:
            by_provider[h.provider] = by_provider.get(h.provider, 0) + 1
            lines.append(f"- {h.time:%Y-%m-%d %H:%M} `{h.provider}` {h.text}")
        if by_provider:
            lines.append("")
            lines.append("Por proveedor: " + ", ".join(f"{k} {v}" for k, v in sorted(by_provider.items())))
    if check.article_sample:
        lines += ["", "## Muestra del artículo más reciente (primeros 600 caracteres)", "", check.article_sample[:600]]
    if check.notes:
        lines += ["", "## Notas", ""] + [f"- {n}" for n in check.notes]
    return "\n".join(lines) + "\n"


def _utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


class IbAsyncNewsApi:  # pragma: no cover - red real, nunca en tests
    """``NewsApi`` sobre ``ib_async`` (solo lectura)."""

    def __init__(self, host: str, port: int, client_id: int, timeout: float) -> None:
        try:
            self._lib: Any = importlib.import_module("ib_async")
        except ImportError as exc:
            raise RuntimeError('falta ib_async: pip install -e ".[ibkr]"') from exc
        self._ib: Any = self._lib.IB()
        self._ib.connect(host, port, clientId=client_id, timeout=timeout, readonly=True)

    def close(self) -> None:
        self._ib.disconnect()

    def providers(self) -> Sequence[tuple[str, str]]:
        return [(str(p.code), str(p.name)) for p in self._ib.reqNewsProviders()]

    def headlines(self, symbol: str, provider_codes: Sequence[str], count: int) -> Sequence[Headline]:
        contracts = self._ib.qualifyContracts(self._lib.Stock(symbol, "SMART", "USD"))
        if not contracts or not contracts[0].conId:
            raise ValueError(f"IBKR no reconoce {symbol}")
        rows = self._ib.reqHistoricalNews(contracts[0].conId, "+".join(provider_codes), "", "", count)
        return [Headline(_utc(r.time), str(r.providerCode), str(r.articleId), str(r.headline)) for r in rows or []]

    def article(self, provider: str, article_id: str) -> str:
        return str(self._ib.reqNewsArticle(provider, article_id).articleText)


def main(argv: Sequence[str] | None = None, *, api: NewsApi | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.probar_noticias_ibkr", description=__doc__.splitlines()[0])
    parser.add_argument("--simbolos", nargs="+", default=["SPY", "AAPL"])
    parser.add_argument("--titulares", type=int, default=10, help="titulares por símbolo (IBKR da hasta 300)")
    parser.add_argument("--puerto", type=int, default=None, help="puerto de la API (por defecto el de .env)")
    parser.add_argument("--desfase", type=int, default=7, help="se suma al clientId de .env para no chocar")
    parser.add_argument("--salida", type=Path, default=Path("docs/pruebas"))
    args = parser.parse_args(argv)
    if not 1 <= args.titulares <= 300:
        print("--titulares debe estar entre 1 y 300", file=sys.stderr)
        return 2
    real: IbAsyncNewsApi | None = None
    try:
        if api is None:
            settings = IbkrSettings.load()
            port = args.puerto or settings.port
            real = IbAsyncNewsApi(settings.host, port, settings.client_id + args.desfase, settings.connect_timeout_s)
            api = real
        check = run_check(api, [s.upper() for s in args.simbolos], args.titulares, log=lambda t: print(t, flush=True))
    except Exception as exc:
        print(f"No se pudo hacer la prueba: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        if real is not None:
            real.close()
    now = datetime.now(UTC)
    text = report(check, now)
    args.salida.mkdir(parents=True, exist_ok=True)
    path = args.salida / f"noticias_ibkr_{now:%Y-%m-%d}.md"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Guardado en {path}. Pásaselo a Claude.")
    return 0 if check.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
