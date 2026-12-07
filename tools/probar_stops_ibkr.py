"""S15b: prueba en la cuenta **paper** de IBKR que acepta los stops que manda ``IbkrBroker`` (``TRAIL`` y ``STP LMT``).

Uso (con TWS o IB Gateway abierto en modo paper y la API activada; ``.env`` como en ``execution/``)::

    python -m tools.probar_stops_ibkr                       # SPY (TRAIL) y BTC (STP LMT)
    python -m tools.probar_stops_ibkr --accion QQQ --cripto ETH

Qué hace, sin riesgo de ejecutarse: envía órdenes de COMPRA con el disparo muy lejos del precio (``--lejania``, 50 %
por defecto: un TRAIL de compra al 50 % y un STP LMT de compra a +50 %), espera a que IBKR diga si las acepta, y las
cancela. Usa los mismos campos que ``IbkrBroker`` (``orderType``, ``tif`` GTC, ``trailingPercent``, ``auxPrice``,
``lmtPrice``) y una referencia propia (``s15bprueba``) que el motor trata como ajena. Guarda el resultado en
``docs/pruebas/S15b_<fecha>.md``. Solo paper: las guardas de ``execution/settings.py`` rechazan puertos reales y la
cuenta debe empezar por DU/DF.
"""

from __future__ import annotations

import argparse
import math
import sys
import time as time_module
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from core.contracts import AssetClass, Instrument
from execution.ibkr_client import (
    IbkrClient,
    OrderAction,
    OrderRequest,
    OrderStatus,
    instrument_to_contract,
)
from execution.settings import IbkrSettings

REF_PREFIX = "s15bprueba"  # distinto de order_ref_prefix: el motor no la toma como suya
TIF = "GTC"  # el mismo que los stops protectores del broker


@dataclass(frozen=True, slots=True)
class StopCheck:
    """Resultado de una orden de prueba."""

    order_type: str
    symbol: str
    accepted: bool
    cancelled: bool
    detail: str

    @property
    def ok(self) -> bool:
        return self.accepted and self.cancelled


def _round_tick(value: float, tick: float) -> float:
    return round(round(value / tick) * tick, 10)


def build_requests(
    client: IbkrClient, settings: IbkrSettings, account: str, stock: str, crypto: str, crypto_qty: float, far: float
) -> list[OrderRequest]:
    """Las dos órdenes de prueba: TRAIL (acción/ETF) y STP LMT (cripto), de compra y con el disparo lejos."""
    requests: list[OrderRequest] = []
    stamp = datetime.now(UTC).strftime("%H%M%S")
    stk = instrument_to_contract(
        Instrument(stock, AssetClass.ETF, settings.base_currency),
        base_currency=settings.base_currency,
        crypto_exchange=settings.crypto_exchange,
    )
    requests.append(
        OrderRequest(
            f"{REF_PREFIX}-{stamp}-trail",
            account,
            stk,
            OrderAction.BUY,
            1.0,
            "TRAIL",
            TIF,
            trailing_percent=round(far * 100, 6),
        )
    )
    cry = instrument_to_contract(
        Instrument(crypto, AssetClass.CRYPTO, settings.base_currency),
        base_currency=settings.base_currency,
        crypto_exchange=settings.crypto_exchange,
    )
    price = client.market_price(cry)
    if price is None or not (math.isfinite(price) and price > 0):
        raise RuntimeError(f"sin precio de mercado para {cry.key}: ¿tienes datos de cripto en la cuenta paper?")
    tick = client.min_tick(cry)
    stop = _round_tick(price * (1 + far), tick)
    limit = _round_tick(stop * (1 + settings.crypto_limit_slippage), tick)
    requests.append(
        OrderRequest(
            f"{REF_PREFIX}-{stamp}-stplmt",
            account,
            cry,
            OrderAction.BUY,
            crypto_qty,
            "STP LMT",
            TIF,
            limit_price=limit,
            stop_price=stop,
        )
    )
    return requests


def _status(client: IbkrClient, ref: str) -> tuple[OrderStatus | None, str]:
    for update in client.order_updates():
        if update.order_ref == ref:
            return update.status, update.message
    return None, ""


def _wait(
    client: IbkrClient,
    ref: str,
    done: Callable[[OrderStatus | None], bool],
    timeout_s: float,
    sleep: Callable[[float], None],
) -> tuple[OrderStatus | None, str]:
    waited = 0.0
    while True:
        client.pump()
        status, message = _status(client, ref)
        if done(status) or waited >= timeout_s:
            return status, message
        sleep(0.5)
        waited += 0.5


def run_checks(
    client: IbkrClient,
    settings: IbkrSettings,
    *,
    stock: str = "SPY",
    crypto: str = "BTC",
    crypto_qty: float = 0.0001,
    far: float = 0.5,
    timeout_s: float = 15.0,
    sleep: Callable[[float], None] = time_module.sleep,
) -> list[StopCheck]:
    """Conecta, comprueba que la cuenta es paper, envía cada orden, espera la respuesta y la cancela."""
    client.connect(settings.host, settings.port, settings.client_id, settings.connect_timeout_s)
    accounts = client.managed_accounts()
    account = settings.account or (accounts[0] if len(accounts) == 1 else "")
    if not account:
        raise RuntimeError(f"hay varias cuentas {accounts}: pon IBKR_ACCOUNT en .env")
    if not account.startswith(settings.paper_account_prefixes):
        raise RuntimeError(f"la cuenta {account} no es paper (debe empezar por {settings.paper_account_prefixes})")
    results: list[StopCheck] = []
    for request in build_requests(client, settings, account, stock, crypto, crypto_qty, far):
        try:
            client.place_order(request)
        except Exception as exc:
            results.append(
                StopCheck(request.order_type, request.contract.symbol, False, True, f"error al enviar: {exc}")
            )
            continue
        status, message = _wait(
            client, request.order_ref, lambda s: s is not None and s is not OrderStatus.SENDING, timeout_s, sleep
        )
        accepted = status is OrderStatus.SUBMITTED
        detail = f"IBKR: {status.value if status else 'sin respuesta'}" + (f" ({message})" if message else "")
        cancelled = True
        if status is not None and not status.is_terminal:
            try:
                client.cancel_order(request.order_ref)
            except Exception as exc:
                detail += f"; no se pudo cancelar: {exc}"
            status, _ = _wait(client, request.order_ref, lambda s: s is not None and s.is_terminal, timeout_s, sleep)
            cancelled = status is OrderStatus.CANCELLED
            detail += "; cancelada" if cancelled else f"; SIGUE VIVA ({status}): cancélala a mano en TWS"
        elif status is OrderStatus.FILLED:
            detail += "; ¡SE EJECUTÓ! revisa la posición en TWS"
            cancelled = False
        results.append(StopCheck(request.order_type, request.contract.symbol, accepted, cancelled, detail))
    return results


def report(results: Sequence[StopCheck], now: datetime) -> str:
    """Informe en Markdown para ``docs/pruebas``."""
    lines = [
        f"# S15b: stops en IBKR paper ({now:%Y-%m-%d %H:%M} UTC)",
        "",
        "| Orden | Activo | Aceptada | Cancelada | Detalle |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(
            f"| {r.order_type} | {r.symbol} | {'sí' if r.accepted else 'NO'} | {'sí' if r.cancelled else 'NO'} "
            f"| {r.detail} |"
        )
    verdict = "TODO BIEN" if results and all(r.ok for r in results) else "HAY PROBLEMAS: revisar antes de operar"
    lines += ["", f"**Resultado:** {verdict}", ""]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, client: IbkrClient | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.probar_stops_ibkr", description=__doc__.splitlines()[0])
    parser.add_argument("--accion", default="SPY", help="acción o ETF en USD para el TRAIL (por defecto SPY)")
    parser.add_argument("--cripto", default="BTC", help="cripto para el STP LMT (por defecto BTC)")
    parser.add_argument("--cantidad-cripto", type=float, default=0.0001)
    parser.add_argument("--lejania", type=float, default=0.5, help="distancia del disparo (0,5 = 50 %%)")
    parser.add_argument("--salida", type=Path, default=Path("docs/pruebas"))
    args = parser.parse_args(argv)
    if not 0.05 <= args.lejania < 1:
        print("--lejania debe estar entre 0,05 y 1", file=sys.stderr)
        return 2
    try:
        settings = IbkrSettings.load()
        if client is None:
            from execution.ib_async_client import IbAsyncClient

            client = IbAsyncClient()
        results = run_checks(
            client, settings, stock=args.accion, crypto=args.cripto, crypto_qty=args.cantidad_cripto, far=args.lejania
        )
    except Exception as exc:
        print(f"No se pudo hacer la prueba: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        if client is not None and client.is_connected():
            client.disconnect()
    now = datetime.now(UTC)
    text = report(results, now)
    args.salida.mkdir(parents=True, exist_ok=True)
    path = args.salida / f"S15b_{now:%Y-%m-%d}.md"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Guardado en {path}. Súbelo al repo (o pásaselo a Claude) para cerrar S15b.")
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
