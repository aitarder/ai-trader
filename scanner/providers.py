"""Fuentes del escáner (C25): lista amplia de la config, escáner de IBKR (``ib_async``) y datos diarios de Yahoo.

Todo lo que toca red se importa al usarlo y falla con ``DataSourceUnavailableError`` (el escáner entonces usa la
siguiente fuente o la última lista guardada). La parte de cálculo (``candidate_from_rows``) es pura y es la que
garantiza el point-in-time: solo cuenta sesiones ya CERRADAS antes de ``now``.
"""

from __future__ import annotations

import importlib
import math
import os
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from typing import Any

from core.contracts import AssetClass, Instrument
from data.exchanges import canonical_exchange
from data.models import DataSourceUnavailableError
from data.sources.yahoo import download_table
from scanner.daily import NY, CandidateSource, DailyScanner, SpreadSource, SymbolSource
from scanner.model import Candidate, ScannerConfig

DailyRow = tuple[date, float, float, float, float, float]  # fecha, open, high, low, close, volume

# Espera máxima de cada petición al IB Gateway (``IB.RequestTimeout`` de ib_async; su valor de fábrica, 0, espera para
# siempre). Al despertar el ordenador de una suspensión, el Gateway acepta la conexión pero puede no contestar nunca al
# escáner: el 30-12-2026 el motor se quedó así 6 minutos, sin error y sin dar pasos, hasta que se relanzó a mano.
REQUEST_TIMEOUT_S = 30.0


def scan_location(instrument: str, location: str) -> str:
    """Ubicación válida para el tipo de escaneo: los ETF de IBKR van en ``ETF.EQ.US.MAJOR``, no en ``STK.US.MAJOR``.

    Con la misma ubicación para los dos, IBKR respondía «Market Scanner is not configured for one of the chosen
    locations» y el escáner entero caía a la lista de respaldo.
    """
    if instrument.startswith("ETF.") and location.startswith("STK."):
        return instrument + location.removeprefix("STK.US")
    return location


class ConfigSymbols:
    """Respaldo: la lista amplia de ``scanner.fallback`` (acciones y ETF de EE. UU.)."""

    def __init__(self, config: ScannerConfig) -> None:
        self._config = config

    def symbols(self, now: datetime) -> list[Instrument]:
        out = [Instrument(s, AssetClass.STOCK, "USD", None) for s in self._config.stocks]
        out += [Instrument(s, AssetClass.ETF, "USD", "ARCA") for s in self._config.etfs]
        return out


class IbkrScannerSymbols:
    """Escáner de IBKR (``reqScannerData``): gratis con la conexión del IB Gateway. Solo lectura."""

    def __init__(
        self, config: ScannerConfig, host: str | None = None, port: int | None = None, client_id: int | None = None
    ) -> None:
        self._config = config
        self._host = host or os.environ.get("IBKR_HOST") or "127.0.0.1"
        self._port = port or int(os.environ.get("IBKR_PORT") or 7497)
        self._client_id = client_id or int(os.environ.get("IBKR_CLIENT_ID_ESCANER") or 33)

    def symbols(self, now: datetime) -> list[Instrument]:
        try:
            lib: Any = importlib.import_module("ib_async")
        except ImportError as exc:
            raise DataSourceUnavailableError('falta ib_async: ejecuta  pip install -e ".[ibkr]"') from exc
        ib: Any = lib.IB()
        ib.RequestTimeout = REQUEST_TIMEOUT_S
        try:
            ib.connect(self._host, self._port, clientId=self._client_id, timeout=10)
        except Exception as exc:  # noqa: BLE001 - cualquier fallo de conexión = fuente no disponible
            raise DataSourceUnavailableError(f"IBKR no responde en {self._host}:{self._port}: {exc}") from exc
        found: dict[str, Instrument] = {}
        errors: list[str] = []
        try:
            for kind in self._config.ibkr_instruments:
                for code in self._config.ibkr_scan_codes:
                    sub = lib.ScannerSubscription(
                        instrument=kind,
                        locationCode=scan_location(kind, self._config.ibkr_location),
                        scanCode=code,
                        numberOfRows=self._config.ibkr_rows,
                        abovePrice=self._config.min_price,
                    )
                    try:
                        rows = ib.reqScannerData(sub)
                    except TimeoutError as exc:  # el Gateway no contesta: los demás escaneos tampoco contestarían
                        raise DataSourceUnavailableError(
                            f"el escáner de IBKR no contesta en {REQUEST_TIMEOUT_S:.0f} s ({kind}/{code})"
                        ) from exc
                    except Exception as exc:  # noqa: BLE001 - un escaneo que falla no tumba los demás
                        errors.append(f"{kind}/{code}: {exc}")
                        continue
                    for row in rows:
                        contract = row.contractDetails.contract
                        symbol = str(contract.symbol).strip().upper()
                        if not symbol or str(contract.currency) != "USD":
                            continue
                        asset = AssetClass.ETF if kind.startswith("ETF") else AssetClass.STOCK
                        exchange = canonical_exchange(str(contract.primaryExchange or "") or None)
                        found.setdefault(symbol, Instrument(symbol, asset, "USD", exchange))
        except DataSourceUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DataSourceUnavailableError(f"el escáner de IBKR falló: {exc}") from exc
        finally:
            ib.disconnect()
        if not found:
            detail = f": {errors[0]}" if errors else " (¿mercado cerrado o sin permisos?)"
            raise DataSourceUnavailableError(f"el escáner de IBKR no devolvió nada{detail}")
        return list(found.values())


class IbkrSpreads:
    """Spread relativo ``(ask-bid)/medio`` de un grupo pequeño de símbolos (``reqTickers``)."""

    def __init__(self, host: str | None = None, port: int | None = None, client_id: int | None = None) -> None:
        self._host = host or os.environ.get("IBKR_HOST") or "127.0.0.1"
        self._port = port or int(os.environ.get("IBKR_PORT") or 7497)
        self._client_id = client_id or int(os.environ.get("IBKR_CLIENT_ID_ESCANER") or 33)

    def spreads(self, instruments: Sequence[Instrument]) -> dict[str, float]:
        try:
            lib: Any = importlib.import_module("ib_async")
            ib: Any = lib.IB()
            ib.RequestTimeout = REQUEST_TIMEOUT_S  # sin él, reqTickers puede esperar para siempre (ver arriba)
            ib.connect(self._host, self._port, clientId=self._client_id + 1, timeout=10)
        except Exception:  # noqa: BLE001 - sin spread no se filtra por spread
            return {}
        out: dict[str, float] = {}
        try:
            contracts = [lib.Stock(i.symbol, "SMART", "USD") for i in instruments]
            for ticker in ib.reqTickers(*contracts):
                bid, ask = ticker.bid, ticker.ask
                if bid and ask and bid > 0 and ask >= bid and math.isfinite(bid) and math.isfinite(ask):
                    out[str(ticker.contract.symbol)] = (ask - bid) / ((ask + bid) / 2)
        except Exception:  # noqa: BLE001
            return out
        finally:
            ib.disconnect()
        return out


# ------------------------------------------------------------------------------------------------ cálculo puro


def candidate_from_rows(
    instrument: Instrument, rows: Sequence[DailyRow], now: datetime, config: ScannerConfig, *, intraday: bool = False
) -> Candidate | None:
    """Métricas del día anterior. Solo entran sesiones cuya fecha (Nueva York) sea anterior a la de ``now``.

    Devuelve ``None`` si no hay historia suficiente o hay datos inválidos. ``as_of`` = cierre de la última sesión usada.

    ``intraday`` (rotación): precio, hueco, momentum y volumen salen de la sesión de HOY, todavía a medias, y
    ``as_of`` es ``now``; las medias (volumen y ATR) siguen siendo de sesiones cerradas. ``None`` si hoy no ha cotizado.
    El volumen relativo va sin ajustar por la hora: la puntuación solo compara valores entre sí en el mismo momento.
    """
    today = now.astimezone(NY).date()
    valid = [r for r in rows if all(math.isfinite(x) for x in r[1:]) and r[4] > 0]
    clean = [r for r in valid if r[0] < today]
    clean.sort(key=lambda r: r[0])
    need = max(config.avg_window_days, config.momentum_days) + 2
    if len(clean) < need:
        return None
    window = clean[-config.avg_window_days :]
    last, prev = clean[-1], clean[-2]
    avg_dollar = sum(r[4] * r[5] for r in window) / len(window)
    avg_vol = sum(r[5] for r in window) / len(window)
    if avg_vol <= 0 or prev[4] <= 0:
        return None
    trs = [
        max(a[2] - a[3], abs(a[2] - p[4]), abs(a[3] - p[4])) for p, a in zip(clean[-21:-1], clean[-20:], strict=False)
    ]
    atr = sum(trs) / len(trs) if trs else 0.0
    if intraday:
        current = next((r for r in valid if r[0] == today), None)
        if current is None or current[5] <= 0:
            return None
        return Candidate(
            instrument=instrument,
            as_of=now.astimezone(UTC),
            price=current[4],
            avg_dollar_volume=avg_dollar,
            volume_ratio=current[5] / avg_vol,
            momentum=current[4] / clean[-config.momentum_days][4] - 1.0,
            atr_pct=atr / last[4],
            gap_pct=current[1] / last[4] - 1.0,
        )
    base = clean[-1 - config.momentum_days][4]
    as_of = datetime.combine(last[0], time(16, 0), tzinfo=NY).astimezone(UTC)
    return Candidate(
        instrument=instrument,
        as_of=as_of,
        price=last[4],
        avg_dollar_volume=avg_dollar,
        volume_ratio=last[5] / avg_vol,
        momentum=last[4] / base - 1.0,
        atr_pct=atr / last[4],
        gap_pct=last[1] / prev[4] - 1.0,
    )


class YahooDailyCandidates:
    """Velas diarias de Yahoo (``yfinance``, descarga por lotes). Gratis, sin clave.

    ``intraday=True`` (rotación): cuenta la sesión de hoy tal como va hasta ahora."""

    def __init__(self, batch: int = 100, *, intraday: bool = False) -> None:
        self._batch = batch
        self._intraday = intraday

    def candidates(self, instruments: Sequence[Instrument], now: datetime, config: ScannerConfig) -> list[Candidate]:
        out: list[Candidate] = []
        for start in range(0, len(instruments), self._batch):
            chunk = list(instruments[start : start + self._batch])
            try:
                frame = download_table([i.symbol for i in chunk], period="3mo", interval="1d")
            except DataSourceUnavailableError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise DataSourceUnavailableError(f"Yahoo no respondió: {exc}") from exc
            for inst in chunk:
                try:
                    sub = frame[inst.symbol].dropna()
                    rows = [
                        (
                            idx.date(),
                            float(r["Open"]),
                            float(r["High"]),
                            float(r["Low"]),
                            float(r["Close"]),
                            float(r["Volume"]),
                        )
                        for idx, r in sub.iterrows()
                    ]
                except (KeyError, ValueError, AttributeError):
                    continue
                cand = candidate_from_rows(inst, rows, now, config, intraday=self._intraday)
                if cand is not None:
                    out.append(cand)
        if not out and instruments:
            raise DataSourceUnavailableError("Yahoo no devolvió datos de ningún símbolo")
        return out


def build_scanner(
    config: ScannerConfig | None = None, *, held_symbols: Any = None, with_spreads: bool = True
) -> DailyScanner:
    """Escáner real: IBKR primero (si está encendido) y la lista de la config como respaldo."""
    from scanner.model import load_scanner_config

    cfg = config or load_scanner_config()
    sources: list[tuple[str, SymbolSource]] = []
    if cfg.ibkr_enabled:
        sources.append(("ibkr", IbkrScannerSymbols(cfg)))
    sources.append(("lista", ConfigSymbols(cfg)))
    candidates: CandidateSource = YahooDailyCandidates()
    spreads: SpreadSource | None = IbkrSpreads() if (with_spreads and cfg.ibkr_enabled) else None
    return DailyScanner(
        cfg,
        sources,
        candidates,
        spread_source=spreads,
        held_symbols=held_symbols,
        rotation_candidates=YahooDailyCandidates(intraday=True),
    )


__all__ = [
    "ConfigSymbols",
    "IbkrScannerSymbols",
    "IbkrSpreads",
    "YahooDailyCandidates",
    "build_scanner",
    "candidate_from_rows",
]
