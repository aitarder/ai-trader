"""Ajustes de ``IbkrBroker``: conexión desde ``.env`` y comportamiento desde ``config/execution.example.yaml``."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.config import load_config
from core.paths import project_root

ROOT = project_root()  # S22: la carpeta del repo, o AI_TRADER_HOME si está definida

# Guardas fijas de dinero real: la config solo puede AÑADIR puertos prohibidos o RESTRINGIR prefijos, nunca
# quitarlas (un YAML mal copiado no debe poder abrir la puerta a la cuenta real).
REAL_MONEY_PORTS: frozenset[int] = frozenset({7496, 4001})  # TWS y Gateway en real
PAPER_ACCOUNT_PREFIXES: frozenset[str] = frozenset({"DU", "DF"})  # cuentas paper de IBKR
TRADING212_DEMO_PREFIX = "T212DEMO"  # S49: la pone ``trading212_client``, que solo habla con la demo
BROKERS = ("ibkr", "trading212")


def dotenv_text(path: Path) -> str:
    """Texto de un ``.env``. El Bloc de notas puede dejarlo con una marca invisible al principio o en la codificación
    antigua de Windows, y PowerShell en UTF-16: leído solo como UTF-8 se perdía la primera clave, o no se podía guardar
    otra desde la app."""
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _dotenv_value(raw: str) -> str:
    """Valor de una línea: lo que va entre comillas, tal cual; si no, sin el comentario del final.

    El comentario se busca en la línea sin recortar: en «CLAVE=      # para qué sirve» el valor está vacío.
    """
    value = raw.strip()
    if value[:1] in ('"', "'") and (end := value.find(value[0], 1)) > 0:
        return value[1:end]
    return raw.split(" #", 1)[0].split("\t#", 1)[0].strip().strip('"').strip("'")


def dotenv_line(name: str, value: str) -> str:
    """``NOMBRE=valor`` que :func:`read_dotenv` devuelve idéntico (entre comillas si hace falta). ``ValueError`` si no
    hay manera."""
    for text in (value, f'"{value}"', f"'{value}'"):
        if _dotenv_value(text) == value:
            return f"{name}={text}"
    raise ValueError(f"{name}: el valor no se puede guardar en un .env")


def read_dotenv(path: Path) -> dict[str, str]:
    """Lee ``KEY=valor`` de un ``.env`` (ignora líneas vacías, comentarios y comentarios al final de línea)."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in dotenv_text(path).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = _dotenv_value(value)
    return values


def parse_symbols(*sources: Any) -> frozenset[str]:
    """Une listas o textos separados por comas o espacios (``"NVDA, aapl"``) en un conjunto en mayúsculas."""
    out: set[str] = set()
    for source in sources:
        items = re.split(r"[,\s]+", source) if isinstance(source, str) else [str(x) for x in source]
        out.update(item.strip().upper() for item in items if item.strip())
    return frozenset(out)


@dataclass(frozen=True, slots=True)
class IbkrSettings:
    host: str = "127.0.0.1"
    port: int = 7497
    client_id: int = 1
    account: str = ""  # vacío = la única cuenta que gestione la sesión
    base_currency: str = "USD"
    crypto_exchange: str = "PAXOS"
    order_ref_prefix: str = "aitrader"
    connect_timeout_s: float = 10.0
    reconnect_attempts: int = 3
    reconnect_backoff_s: float = 2.0
    commission_timeout_s: float = 60.0
    quantity_tolerance: float = 1e-6
    live_ports: tuple[int, ...] = (7496, 4001)
    paper_account_prefixes: tuple[str, ...] = ("DU", "DF")
    on_startup_mismatch: str = "halt"
    stock_tif: str = "DAY"
    crypto_limit_slippage: float = 0.01
    # Decisión #29: cada posición lleva su stop VIVO en IBKR. Solo se apaga en los tests de otras piezas.
    protective_stops: bool = True
    # Segundos que se espera tras enviar una entrada a que IBKR la ejecute para dejar su stop vivo en el mismo paso, y
    # tras pedir una cancelación a que la confirme para enviar lo que dependía de ella (cierre, parcial, stop nuevo).
    # 0 = como antes: sale en la siguiente sincronización, normalmente la del paso siguiente.
    entry_fill_wait_s: float = 5.0
    ledger_path: Path | None = None  # None = libro solo en memoria (tests)
    # Posiciones de la cuenta que NO son del sistema (p. ej. acciones que ya había en la paper): no se concilian, no
    # entran en el libro ni en el capital asignado, y el sistema nunca las opera. Símbolos en mayúsculas.
    ignore_symbols: frozenset[str] = frozenset()
    # S49: con qué broker opera este motor. ``trading212`` = su demo: admite fracciones de acción (IBKR, por API, no).
    broker: str = "ibkr"
    # S33: dinero real. Solo con ``for_real`` y la puerta de ``execution.real_mode`` ABIERTA (los dos confirmaron).
    real_money: bool = False
    real_gate: Any = None  # execution.real_mode.Gate con la que se abrió (se comprueba aquí)

    def __post_init__(self) -> None:
        if self.broker not in BROKERS:
            raise ValueError(f"broker debe ser uno de {BROKERS}, no {self.broker!r}")
        if self.broker != "ibkr" and self.real_money:
            raise ValueError("Trading 212 solo se usa en su demo: con dinero real, no")
        if self.on_startup_mismatch not in ("halt", "adopt"):
            raise ValueError("on_startup_mismatch debe ser 'halt' o 'adopt'")
        if not self.entry_fill_wait_s >= 0:
            raise ValueError("entry_fill_wait_s no puede ser negativo")
        if self.real_money:
            gate = self.real_gate
            if gate is None or getattr(gate, "open", False) is not True:
                why = "; ".join(getattr(gate, "reasons", ()) or ("sin la puerta del modo real",))
                raise ValueError(f"dinero real BLOQUEADO: {why}")
            if self.port not in REAL_MONEY_PORTS:
                raise ValueError(f"modo real: el puerto debe ser el de dinero real (7496 o 4001), no {self.port}")
            if not self.account or self.account.startswith(tuple(PAPER_ACCOUNT_PREFIXES)):
                raise ValueError("modo real: IBKR_ACCOUNT_REAL debe ser la cuenta real (U...), no una paper")
        elif self.port in REAL_MONEY_PORTS or self.port in self.live_ports:
            raise ValueError(f"el puerto {self.port} es de dinero REAL: S4 solo opera en paper (7497 o 4002)")
        if self.reconnect_attempts < 1:
            raise ValueError("reconnect_attempts debe ser al menos 1")
        if not 0 < self.crypto_limit_slippage < 0.1:
            raise ValueError("crypto_limit_slippage debe estar entre 0 y 0,1")
        if not self.order_ref_prefix or "-" in self.order_ref_prefix:
            raise ValueError("order_ref_prefix no puede estar vacío ni llevar '-'")
        if any(not sym or sym != sym.upper() for sym in self.ignore_symbols):
            raise ValueError("ignore_symbols: símbolos en mayúsculas y sin vacíos")
        if not self.paper_account_prefixes:
            raise ValueError("hace falta al menos un prefijo de cuenta paper")
        allowed = PAPER_ACCOUNT_PREFIXES if self.broker == "ibkr" else frozenset({TRADING212_DEMO_PREFIX})
        extra = [p for p in self.paper_account_prefixes if p not in allowed]
        if extra:
            raise ValueError(f"prefijos de cuenta no paper: {extra} (solo {sorted(allowed)})")

    def for_real(self, gate: Any, *, port: int, account: str, ledger_path: Path | None) -> IbkrSettings:
        """Copia para el motor REAL (S33). ``ValueError`` si la puerta no está abierta o los datos no son reales."""
        from dataclasses import replace

        return replace(self, real_money=True, real_gate=gate, port=port, account=account, ledger_path=ledger_path)

    @classmethod
    def load(
        cls,
        env: Mapping[str, str] | None = None,
        config: Mapping[str, Any] | None = None,
        root: Path = ROOT,
    ) -> IbkrSettings:
        """Variables de entorno (o ``.env``) para la conexión + sección ``ibkr`` de la config ``execution``."""
        merged: dict[str, str] = read_dotenv(root / ".env")
        merged.update(os.environ if env is None else env)
        whole = load_config("execution") if config is None else config
        cfg = dict(whole.get("ibkr") or {})
        broker = str(whole.get("broker") or "ibkr")
        ledger = cfg.get("ledger_path")
        ledger_path = None if ledger is None else (root / str(ledger))
        return cls(
            host=merged.get("IBKR_HOST") or "127.0.0.1",
            port=int(merged.get("IBKR_PORT") or 7497),
            client_id=int(merged.get("IBKR_CLIENT_ID") or 1),
            account=(merged.get("IBKR_ACCOUNT") or "") if broker == "ibkr" else "",
            base_currency=str(cfg.get("base_currency", "USD")).upper(),
            crypto_exchange=str(cfg.get("crypto_exchange", "PAXOS")),
            order_ref_prefix=str(cfg.get("order_ref_prefix", "aitrader")),
            connect_timeout_s=float(cfg.get("connect_timeout_s", 10.0)),
            reconnect_attempts=int(cfg.get("reconnect_attempts", 3)),
            reconnect_backoff_s=float(cfg.get("reconnect_backoff_s", 2.0)),
            commission_timeout_s=float(cfg.get("commission_timeout_s", 60.0)),
            quantity_tolerance=float(cfg.get("quantity_tolerance", 1e-6)),
            live_ports=tuple(int(p) for p in cfg.get("live_ports", (7496, 4001))),
            paper_account_prefixes=(
                tuple(str(p) for p in cfg.get("paper_account_prefixes", ("DU", "DF")))
                if broker == "ibkr"
                else (TRADING212_DEMO_PREFIX,)
            ),
            on_startup_mismatch=str(cfg.get("on_startup_mismatch", "halt")),
            stock_tif=str(cfg.get("stock_tif", "DAY")),
            crypto_limit_slippage=float(cfg.get("crypto_limit_slippage", 0.01)),
            protective_stops=bool(cfg.get("protective_stops", True)),
            entry_fill_wait_s=float(cfg.get("entry_fill_wait_s", 5.0)),
            ledger_path=ledger_path,
            ignore_symbols=parse_symbols(cfg.get("ignore_symbols") or [], merged.get("IBKR_IGNORAR") or "")
            if broker == "ibkr"
            else frozenset(),
            broker=broker,
        )
