"""Operar en IBKR **paper** cada sesión (bloque S19): ``python -m engine.live --una-vez`` o ``--bucle``.

Ejecuta el MISMO ``Engine.step(now)`` que el backtest, con ``IbkrBroker`` en vez de ``SimBroker`` y el reloj de
pared como ``now``. En ``--bucle`` da un paso cada ``interval_minutes`` mientras algún mercado del universo esté
abierto (cripto: siempre; bolsa: de la apertura al cierre + retraso de ``data/``, para recoger la vela de cierre).
En cada paso entran las ejecuciones de IBKR, se vigila el drawdown y el kill-switch y se decide sobre cada activo
que tenga una vela NUEVA: con velas diarias una decisión al día por activo (tras el cierre); con velas de 1 h
(``source: yahoo:1h`` / ``ibkr:1h`` para bolsa, C23; ``ccxt:<exchange>:1h`` para cripto) una por hora durante toda la
sesión (bloque S24). La frecuencia de decisión la marca la vela de cada activo, no el reloj del bucle; los stops
viven en IBKR y actúan en cualquier momento de la sesión.

Velas de 1 h y diarias NUNCA se mezclan en el mismo archivo del almacén: con fuentes de 1 h se usa un almacén propio
(``store_path`` de ``config/live``) y, si el almacén ya tiene velas de otro marco temporal para un activo, el motor
no arranca (código 2) y explica qué cambiar. Cada paso:

1. Candado (``lock_path``): si otro proceso del motor está corriendo, no hace nada (evita órdenes duplicadas).
2. Actualiza las velas del universo con ``data/`` (``refresh_data``); un fallo de descarga en un activo se apunta
   en el diario y los demás siguen. Avisa si la última vela de un activo es demasiado vieja (``max_bar_age_hours``):
   el motor solo decide sobre velas nuevas, así que ese activo no opera ese día.
3. ``Engine.step(now)``: ejecuciones de IBKR → estado → riesgo → decisiones → órdenes → diario. El estado, el
   kill-switch y el diario se guardan en disco (``config/engine``), así que un reinicio sigue donde lo dejó.

Seguridad: solo modo ``paper``. Los puertos y cuentas de dinero real los rechaza ``execution/settings.py`` (no se
tocan aquí). Las cuestiones abiertas (universo, capital, cortos, umbrales) salen de la configuración, no de aquí.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import sys
import threading
import time as time_module
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.config import load_config
from core.contracts import AssetClass, Bar, Instrument
from core.files import remove_file
from core.interfaces import BarReader, CostEstimator, EventSource
from core.market_calendar import NEW_YORK, UsMarketCalendar
from data.config import DataConfig, load_data_config
from data.corporate_actions import (
    CSV_COLUMNS,
    AdjustedReader,
    CorporateActionSource,
    MemoryCorporateActions,
    load_actions_csv,
)
from data.exchanges import canonical_exchange
from data.ingest import build_source, ingest
from data.intraday import SESSION_TIMEFRAMES
from data.models import DataSourceUnavailableError
from data.sources.base import DataSource
from data.sources.yahoo import HUNG_S
from data.store import BarStore, PointInTimeReader
from engine.backtest import default_strategies
from engine.bar_watch import BarWatch, bar_late
from engine.clock import GuardedReader, require_utc
from engine.control import KILL_SWITCH_DONE, CommandInbox, take_commands, write_status
from engine.daily_report import AFTER_DAILY_BARS, DEFAULT_AFTER, DailyReportRunner
from engine.earnings_dates import CachedEarningsDates
from engine.journal import EngineJournal, JsonlJournal, Note
from engine.live_analysis import ImportantNewsSource, LiveAnalysis, LiveAnalysisConfig, Trigger
from engine.live_bars import CheckedSource, LiveBars, LiveBarsConfig, start_live_bars
from engine.live_pro import BriefingRunner, LiveProConfig, NewsRecorder, build_pro
from engine.live_splits import OVERLAP, LiveSplits, SplitCheckedSource, is_jump
from engine.ml_train import learns_from, ml_config
from engine.realtime import LinePlan, RealtimeConfig, RealtimeUniverse, WatchlistSource, us_market_open
from engine.runner import Engine, EngineConfig, StepResult
from engine.strategy_bench_job import backtest_simulator, run_weekly_bench, run_weekly_selection
from engine.timeframes import (
    DAILY_FRAME,
    SCANNER_TIMEFRAMES,
    TimeframeRoutedBackend,
    bar_frame,
    journal_reader,
    scanner_source_for,
    source_frame,
)
from engine.watchdog import Watchdog, watchdog_timeout
from execution.ibkr_broker import IbkrBroker, ReconciliationError
from execution.ibkr_client import instrument_to_contract
from execution.ledger import Ledger
from execution.order_style import DAILY_SPACING, OrderStyle
from execution.real_mode import Gate, RealMode, RealModeConfig, periods_from_equity
from execution.settings import ROOT, IbkrSettings, parse_symbols, read_dotenv
from portfolio.director import VotingDirector
from portfolio.ml_weights import MLConfig, ModelStore, WeightModel, apply_weights, retrain, shadow_samples
from portfolio.params import load_params
from portfolio.strategy_bench import BenchConfig
from portfolio.strategy_selection import SelectionConfig
from risk.costs import CostModel
from risk.entry_filters import EntryFilters
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits, load_risk_limits
from risk.risk_engine import RiskEngine
from risk.vol_target import PortfolioVolTarget

MODE = "paper"  # S19 solo opera en paper; el paso a real es una decisión de Carlos y Sebastián
REAL_MODE = "live"  # ``--real`` (S33), con el nombre que admite ``Engine``: con «real» no llegaba a arrancar


class LockedError(RuntimeError):
    """Otro proceso del motor tiene el candado."""


@dataclass(frozen=True, slots=True)
class LiveAsset:
    """Un activo del universo y la fuente de la que se actualizan sus velas."""

    instrument: Instrument
    source: str


@dataclass(frozen=True, slots=True)
class LiveConfig:
    """Parámetros de ``config/live.example.yaml``."""

    assets: tuple[LiveAsset, ...]
    refresh_data: bool = True
    refresh_days: int = 10
    history_start: datetime = datetime(2018, 1, 1, tzinfo=UTC)
    max_bar_age: timedelta = timedelta(hours=96)
    interval_minutes: float = 5.0
    lock_path: Path = field(default=Path("engine_state/live.lock"))
    store_path: Path | None = None  # almacén de velas propio (S24); None = el de config/data
    analysis: LiveAnalysisConfig = field(default_factory=LiveAnalysisConfig)  # S34: apagado por defecto
    pro: LiveProConfig = field(default_factory=LiveProConfig)  # S36: noticias C29, calendario, informes (apagado)
    realtime: RealtimeConfig = field(default_factory=RealtimeConfig)  # S29: escáner + calendario real (apagado)
    live_bars: LiveBarsConfig = field(default_factory=LiveBarsConfig)  # velas en directo de Finnhub (con clave)
    daily_report: bool = True  # informe diario tras el cierre (engine.daily_report); encendido si no se dice

    def __post_init__(self) -> None:
        if not self.assets:
            raise ValueError("live: el universo está vacío")
        instruments = [a.instrument for a in self.assets]
        if len(set(instruments)) != len(instruments):
            raise ValueError("live: el universo tiene activos repetidos")
        if self.refresh_days < 1:
            raise ValueError("live: refresh_days debe ser al menos 1")
        if self.interval_minutes <= 0:
            raise ValueError("live: interval_minutes debe ser positivo")
        if self.max_bar_age <= timedelta(0):
            raise ValueError("live: max_bar_age_hours debe ser positivo")

    @property
    def universe(self) -> tuple[Instrument, ...]:
        return tuple(a.instrument for a in self.assets)

    @property
    def us_calendar(self) -> UsMarketCalendar | None:
        """Con el motor en tiempo real (S29), los festivos y los cierres a las 13:00 de Nueva York; si no, ``None``."""
        return UsMarketCalendar() if self.realtime.enabled else None

    def source_of(self, instrument: Instrument) -> str:
        """Fuente de velas de un activo: la del universo fijo o, si no está, la que le toca con el escáner (#47)."""
        fixed = next((a.source for a in self.assets if a.instrument.symbol == instrument.symbol), None)
        rt = self.realtime
        return fixed or scanner_source_for(instrument, rt.scanner_source, rt.scanner_timeframes)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LiveConfig:
        raw_universe = data.get("universe") or []
        if not isinstance(raw_universe, list):
            raise ValueError("live: 'universe' debe ser una lista")
        assets: list[LiveAsset] = []
        for entry in raw_universe:
            if not isinstance(entry, Mapping) or not entry.get("symbol") or not entry.get("asset_class"):
                raise ValueError(f"live: cada activo necesita symbol y asset_class, recibido {entry!r}")
            instrument = Instrument(
                str(entry["symbol"]),
                AssetClass(str(entry["asset_class"])),
                str(entry.get("currency") or "USD").upper(),
                canonical_exchange(entry.get("exchange")),
            )
            assets.append(LiveAsset(instrument, str(entry.get("source") or "yahoo")))
        refresh = data.get("refresh_data", True)
        if not isinstance(refresh, bool):
            raise ValueError(f"live: refresh_data debe ser true o false, recibido {refresh!r}")
        start = date.fromisoformat(str(data.get("history_start") or "2018-01-01"))
        return cls(
            assets=tuple(assets),
            refresh_data=refresh,
            refresh_days=int(data.get("refresh_days", 10)),
            history_start=datetime.combine(start, time(0), tzinfo=UTC),
            max_bar_age=timedelta(hours=float(data.get("max_bar_age_hours", 96))),
            interval_minutes=float(data.get("interval_minutes", 5)),
            lock_path=Path(str(data.get("lock_path") or "engine_state/live.lock")),
            store_path=Path(str(data["store_path"])) if data.get("store_path") else None,
            analysis=LiveAnalysisConfig.from_dict(data.get("live_analysis")),
            pro=LiveProConfig.from_dict(data.get("live_pro")),
            realtime=RealtimeConfig.from_dict(data.get("realtime")),
            live_bars=LiveBarsConfig.from_dict(data.get("live_bars")),
            daily_report=_flag(data.get("daily_report", True), "daily_report"),
        )

    @classmethod
    def from_config(cls) -> LiveConfig:
        return cls.from_dict(load_config("live"))


def _flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"live: {name} debe ser true o false, recibido {value!r}")
    return value


def source_timeframe(spec: str) -> timedelta | None:
    """Marco temporal de una fuente de ``data.ingest``: ``yahoo`` → 1 día, ``yahoo:1h`` → 1 h; ``None`` si no se sabe.

    Formatos: ``yahoo[:1h]`` · ``ibkr[:1h]`` (``ibkr`` solo = 1 h) · ``ccxt:<exchange>[:<tf>]`` · ``csv:<ruta>``.
    """
    kind, _, rest = spec.partition(":")
    if kind == "yahoo":
        frame = rest or "1d"
    elif kind == "ibkr":
        frame = rest or "1h"
    elif kind == "ccxt":
        frame = rest.partition(":")[2] or "1d"
    else:
        return None
    match = re.fullmatch(r"(\d+)([mhdw])", frame.strip().lower())
    if match is None:
        return None
    unit = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}[match.group(2)]
    return timedelta(**{unit: int(match.group(1))})


def daily_assets(assets: Sequence[LiveAsset]) -> list[Instrument]:
    """Los activos que deciden una vez al día: sus velas son de 1 día o más."""
    return [a.instrument for a in assets if (source_timeframe(a.source) or timedelta(0)) >= DAILY_SPACING]


def bar_grace(config: LiveConfig, data_config: DataConfig) -> timedelta:
    """Lo que puede tardar una vela en estar guardada tras su cierre sin que sea un fallo (``engine.bar_watch``)."""
    return data_config.intraday_margin + 3 * timedelta(minutes=config.interval_minutes)


def stored_spacing(bars: Sequence[Bar]) -> timedelta | None:
    """Menor separación entre velas seguidas ya guardadas (marca su marco temporal); ``None`` con menos de 2."""
    gaps = [b.timestamp - a.timestamp for a, b in zip(bars, bars[1:], strict=False)]
    positive = [g for g in gaps if g > timedelta(0)]
    return min(positive) if positive else None


def check_store_timeframes(assets: Sequence[LiveAsset], store: BarStore, store_path: Path | str) -> None:
    """Falla al arrancar si el almacén tiene, para algún activo, velas de otro marco temporal que su fuente.

    Mezclar velas diarias y de 1 h del mismo activo en un archivo rompería las estrategias (medias, ATR y Monte Carlo
    cuentan velas) sin que nada avise. Se miran las últimas 30 velas: diarias → separación mínima de ~1 día o más
    (la del viernes al lunes es mayor); de 1 h → 1 h (o la media hora final de la sesión).
    """
    problems: list[str] = []
    for asset in assets:
        frame = source_timeframe(asset.source)
        if frame is None:
            continue
        spacing = stored_spacing(store._all_bars(asset.instrument)[-30:])  # tarea de mantenimiento
        if spacing is None:
            continue
        intraday_source = frame < timedelta(hours=20)
        intraday_store = spacing < timedelta(hours=20)
        if intraday_source != intraday_store:
            stored = "de 1 h (o menos)" if intraday_store else "diarias"
            problems.append(f"{asset.instrument.symbol}: el almacén tiene velas {stored} y la fuente es {asset.source}")
    if problems:
        raise ValueError(
            f"el almacén de velas {store_path} mezclaría marcos temporales ("
            + "; ".join(problems)
            + "). Pon en config/live.yaml un store_path propio para este marco (p. ej. data_store/bars_1h)"
        )


def route_assets(
    routes: TimeframeRoutedBackend,
    assets: Sequence[LiveAsset],
    store: BarStore,
    store_path: Path | str,
    *,
    previous: Sequence[LiveAsset] | None = None,
) -> None:
    """Manda cada activo a la carpeta de su marco (#47) y comprueba que no se mezclen marcos.

    Si la comprobación falla se vuelve al reparto ``previous`` (el universo que sigue operando).
    """
    routes.set_assets(assets)
    try:
        check_store_timeframes(assets, store, store_path)
    except ValueError:
        if previous is not None:
            routes.set_assets(previous)
        raise


def check_tradable(universe: Sequence[Instrument], settings: IbkrSettings) -> None:
    """Falla al arrancar si algún activo no se puede operar en IBKR (mejor que descubrirlo con una orden)."""
    for instrument in universe:
        instrument_to_contract(
            instrument, base_currency=settings.base_currency, crypto_exchange=settings.crypto_exchange
        )


def pid_alive(pid: int) -> bool:
    """¿Sigue vivo el proceso ``pid``? Ante la duda, sí (el candado no se roba nunca a un motor vivo).

    En Windows NO se usa ``os.kill(pid, 0)``: allí mataría el proceso. Se pregunta con ``OpenProcess``.
    """
    if pid <= 0:
        return False
    if sys.platform == "win32":  # pragma: no cover - solo Windows
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return bool(kernel32.GetLastError() == 5)  # acceso denegado: existe
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_started(pid: int) -> float | None:
    """Cuándo arrancó el proceso ``pid`` (segundos de ``time.time()``), o ``None`` si no se puede saber.

    En Windows, si no deja mirarlo (un servicio del sistema), se devuelve cuándo arrancó el equipo: antes no pudo ser.
    """
    if sys.platform == "win32":  # pragma: no cover - solo Windows
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                created, ended, in_kernel, in_user = (ctypes.c_ulonglong() for _ in range(4))
                times = (ctypes.byref(created), ctypes.byref(ended), ctypes.byref(in_kernel), ctypes.byref(in_user))
                if kernel32.GetProcessTimes(handle, *times):
                    return created.value / 1e7 - 11_644_473_600  # FILETIME: décimas de µs desde 1601
            finally:
                kernel32.CloseHandle(handle)
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        return time_module.time() - kernel32.GetTickCount64() / 1000
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        uptime = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        return time_module.time() - uptime + int(fields[19]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):  # Mac: sin /proc
        return None


def _lock_owner_pid(text: str) -> int | None:
    match = re.match(r"pid (\d+)", text)
    return int(match.group(1)) if match else None


LOCK_WRITE_S = 10.0  # el dueño se escribe nada más crear el candado: más viejo que esto y sin dueño, nadie lo tiene
LOCK_CLOCK_MARGIN_S = 30.0  # margen por ajustes del reloj al comparar el arranque de un proceso con la hora del candado
_held_locks: set[Path] = set()  # candados que tiene ahora mismo este proceso


def _abandoned_lock(path: Path, owner: str) -> str | None:
    """Por qué el candado ``path`` es un resto de un motor que ya no está; ``None`` si puede estar en uso."""
    try:
        taken = path.stat().st_mtime
    except OSError:
        return None  # acaban de soltarlo (o no se puede mirar): lo dirá el siguiente intento
    pid = _lock_owner_pid(owner)
    if pid is None:
        # Un corte de luz justo al crearlo deja el archivo vacío o con basura: sin dueño no se recuperaba nunca.
        return "no dice de quién es" if time_module.time() - taken > LOCK_WRITE_S else None
    if pid == os.getpid():
        return None if path.absolute() in _held_locks else "era de este mismo motor o de otro con su mismo número"
    if not pid_alive(pid):
        return "ese proceso ya no existe"
    started = process_started(pid)
    if started is not None and started > taken + LOCK_CLOCK_MARGIN_S:
        return "su número de proceso lo tiene ahora otro programa"  # p. ej. tras apagarse el equipo de golpe
    return None


@contextmanager
def process_lock(path: Path, now: datetime) -> Iterator[None]:
    """Candado de archivo (vale en Mac, Windows y Linux).

    Si el motor que lo dejó ya no está (se cerró de golpe: al actualizar la app a mitad de un paso o al quedarse el
    equipo sin batería), el candado está huérfano y se recupera solo: antes el motor no volvía a arrancar (código 3)
    hasta borrarlo a mano. Ver :func:`_abandoned_lock`.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        try:
            owner = path.read_text(encoding="utf-8", errors="replace").strip("\x00 \r\n")
        except OSError:  # lo sueltan en este instante
            owner = ""
        why = _abandoned_lock(path, owner)
        if why is None:
            raise LockedError(
                f"ya hay un motor en marcha ({owner or 'sin datos'}). Si no es así (se cerró de golpe), borra {path}"
            ) from exc
        print(f"Candado huérfano ({owner or 'sin datos'}): {why}, se recupera.", file=sys.stderr)
        remove_file(path)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as again:  # otro motor lo cogió justo ahora
            raise LockedError(f"ya hay un motor en marcha (recién arrancado). Si no es así, borra {path}") from again
    held = path.absolute()
    _held_locks.add(held)
    try:
        try:
            os.write(fd, f"pid {os.getpid()} desde {now.isoformat(timespec='seconds')}".encode())
        finally:
            os.close(fd)
        yield
    finally:
        _held_locks.discard(held)
        try:
            remove_file(path)
        except OSError as exc:  # lo tiene abierto otro programa: el paso ya está hecho y el siguiente lo recupera
            print(f"AVISO: no se pudo borrar el candado {path.name} (se recupera solo): {exc}", file=sys.stderr)


# Descargas de Yahoo a la vez en cada paso. Pocas: Yahoo corta a quien pide demasiado y la Surface va justa de RAM.
YAHOO_WORKERS = 4
YAHOO_SILENCE_S = 60.0  # si en este tiempo no ha contestado a nadie, no se le pide nada más en este paso
YAHOO_MAX_S = 480.0  # y aunque conteste, lo que falte tras esto se deja para el siguiente (el vigilante da 20 min)
DAILY_RETRY = timedelta(minutes=30)  # con la bolsa cerrada, cada cuánto se reintenta la decisión diaria pendiente
DAILY_TRIES = 3  # reintentos que se le dan a un valor que no consigue su vela (uno suspendido no la va a tener)
# Órdenes que esperan a la apertura (velas de 1 día): un paso nada más abrir y otro cada poco, hasta que se ejecuten.
OPEN_LOOK = timedelta(seconds=10)
QUEUED_POLL = timedelta(seconds=20)
OPENING = timedelta(minutes=10)  # después, el ritmo de siempre: un valor suspendido puede no abrir en todo el día
# Tras cada múltiplo de ``interval_minutes`` (reloj de pared) el paso espera esto: las velas de 15/30/60 min cierran en
# esos múltiplos y se pueden leer a partir de su cierre + ``intraday_margin``; así se recogen en cuanto salen.
STEP_OFFSET = timedelta(seconds=20)


def last_daily_close(instrument: Instrument, now: datetime, data_config: DataConfig) -> datetime | None:
    """Cierre de la última sesión cuya vela diaria ya se puede guardar. ``None`` en lo que no tiene sesión (cripto...).

    Fuera de EE. UU. no se conocen los festivos y cuentan como sesión: se pide de más, nunca de menos."""
    if instrument.asset_class not in _SESSION_CLASSES:
        return None
    session = data_config.sessions.close_for(instrument)
    calendar = UsMarketCalendar() if session.timezone == NEW_YORK else None
    delay = data_config.delay_for(instrument.asset_class)
    day = now.astimezone(ZoneInfo(session.timezone)).date()
    for _ in range(10):  # ningún cierre de la bolsa dura tanto
        trading = calendar.is_trading_day(day) if calendar is not None else day.weekday() < 5
        if trading and session.close_utc(day) + delay <= now:
            return session.close_utc(day)
        day -= timedelta(days=1)
    return None


def bar_due(
    last_close: datetime | None, spacing: timedelta | None, now: datetime, daily_close: datetime | None = None
) -> bool:
    """¿Puede haber una vela nueva? Sin velas o sin marco conocido, sí; si no, solo desde ``último cierre + marco``.

    La vela siguiente a una que cierra a las 15:00 en 15 min cierra como pronto a las 15:15: pedirla antes es una
    descarga perdida (con 99 valores, la mayor parte del paso). En velas de 1 h se mira cada 30 min: la última vela
    de la sesión de EE. UU. (15:30-16:00) y la de los días de cierre temprano duran media hora. Si faltan velas (motor
    parado, hueco), la última guardada es vieja y se descarga como siempre.

    ``daily_close`` (:func:`last_daily_close`), en velas diarias de bolsa: la última que ya se puede guardar. Un lunes,
    la del viernes tiene más de un día y se pedían los 90 valores en cada paso, sin nada nuevo hasta el cierre."""
    if last_close is None or spacing is None:
        return True
    if daily_close is not None:
        return last_close < daily_close
    if spacing < DAILY_SPACING:
        spacing = min(spacing, timedelta(minutes=30))
    return now >= last_close + spacing


def session_bar_due(
    instrument: Instrument, frame: str, last_close: datetime | None, now: datetime, data_config: DataConfig
) -> bool:
    """Lo mismo que :func:`bar_due` para velas de bolsa de 15 min a 1 h, con el horario real de su sesión.

    Una vela no se guarda hasta ``intraday_margin`` después de cerrar (la última del día, hasta su retraso diario):
    bajarla antes es tiempo perdido justo cuando el paso tiene que decidir con las velas en directo recién cerradas."""
    session = data_config.sessions.close_for(instrument)
    if last_close is None or session.open_time is None:
        return True
    calendar = UsMarketCalendar() if session.timezone == NEW_YORK else None
    closing_delay = max(data_config.intraday_margin, data_config.delay_for(instrument.asset_class))
    zone = ZoneInfo(session.timezone)
    day, oldest = now.astimezone(zone).date(), last_close.astimezone(zone).date()
    while day >= oldest:
        real = calendar.session(day) if calendar is not None else None
        for start, close in session.hour_bars(day, SESSION_TIMEFRAMES[frame]):
            if calendar is not None and (real is None or start >= real[1]):
                continue  # festivo o tras un cierre a las 13:00: esa vela no existe
            delay = closing_delay if session.is_session_close(close) else data_config.intraday_margin
            if close > last_close and close + delay <= now:
                return True
        day -= timedelta(days=1)
    return False


def _parallel_kind(spec: str) -> bool:
    """Fuentes que se pueden descargar a la vez (cada hilo con su propia fuente). IBKR no: una conexión por paso."""
    return spec.partition(":")[0] == "yahoo"


def _failure_notes(failed: Mapping[str, str], not_updated: set[str], reported: set[str]) -> list[str]:
    """Avisos de descarga: los activos que empiezan a fallar, juntos, y la recuperación. Actualiza ``reported``.

    ``not_updated``: activos de la lista sin descarga buena en este paso. Uno que no tocaba descargar no cuenta como
    recuperado (sigue en ``reported``); uno que ya no está en la lista (rotación) se olvida.
    """
    fresh = [symbol for symbol in failed if symbol not in reported]
    was_failing = bool(reported)
    reported &= not_updated
    reported |= set(failed)
    if fresh:
        names = ", ".join(fresh[:6]) + (f" y {len(fresh) - 6} más" if len(fresh) > 6 else "")
        return [f"datos: no se pudo actualizar {names}: {failed[fresh[0]]}"]
    if was_failing and not reported:
        return ["datos: las velas vuelven a actualizarse en todos los activos"]
    return []


def _write_live_bars(store: BarStore, bars: Sequence[Bar]) -> None:
    """Guarda las velas en directo de un valor, salvo que salten como en un split: esas las trae Yahoo, que se
    comprueba (``SplitCheckedSource``)."""
    stored = store._all_bars(bars[0].instrument) if bars else []  # mantenimiento
    if stored and is_jump(bars[0].open, stored[-1].close):
        return
    store.write(bars)


def refresh_bars(
    assets: Sequence[LiveAsset],
    store: BarStore,
    data_config: DataConfig,
    now: datetime,
    *,
    refresh_days: int,
    history_start: datetime,
    source_factory: Callable[[str, DataConfig], DataSource] = build_source,
    reported_conflicts: dict[str, int] | None = None,
    reported_failures: set[str] | None = None,
    workers: int = YAHOO_WORKERS,
    clock: Callable[[], float] = time_module.monotonic,
    live: LiveBars | None = None,
    splits: LiveSplits | None = None,
) -> list[str]:
    """Descarga las velas recientes de cada activo. Devuelve los avisos (un activo que falla no para a los demás).

    Solo se descargan los activos que pueden tener una vela nueva (:func:`bar_due`), y los de Yahoo de ``workers``
    en ``workers`` a la vez; los demás (IBKR, cripto, csv), uno tras otro como siempre. Si Yahoo no contesta
    (``YAHOO_SILENCE_S``) o va muy lento (``YAHOO_MAX_S``), lo que falta se deja para el paso siguiente: recién
    arrancado el motor, 90 valores sin respuesta son media hora, y el vigilante lo cerraba a los 20 minutos en bucle.

    Se piden los últimos ``refresh_days`` días, o desde la última vela guardada si es más vieja: un valor que sale de
    la lista del día y vuelve semanas después se quedaba con un hueco, y los indicadores unían dos precios lejanos
    como si fueran seguidos.

    Yahoo retoca las velas de 1 h ya cerradas (sobre todo el volumen) durante un rato, así que al volver a bajarlas
    no cuadran con lo guardado. Se conserva lo guardado (es lo que vio el motor al decidir: point-in-time) y se
    resume en UN aviso. Con ``reported_conflicts`` (el motor en bucle pasa el suyo) solo se avisa cuando hay
    conflictos nuevos, no en cada paso de 5 min.

    Con ``live`` (velas en directo de Finnhub) primero se guardan las hechas y de fiar; esos valores no
    se piden a Yahoo salvo, de vez en cuando, para comprobar que siguen cuadrando. Los demás van por Yahoo como siempre.

    Con ``splits`` se comprueba en cada descarga si el valor ha hecho un split (``engine.live_splits``): se piden
    siempre unos días ya guardados para poder comparar, y se corrige lo guardado.

    Los fallos de descarga van en UN aviso, no uno por activo. Con ``reported_failures`` (símbolos ya avisados, lo
    guarda el motor en bucle) solo se avisa de los que empiezan a fallar y, una vez, cuando se recuperan todos: si
    Yahoo se cae toda la tarde, antes salían ~90 notas cada paso y vaciaban el cupo de avisos del móvil.
    """
    notes: list[str] = []
    conflicts: dict[str, int] = {}
    known = set(store.instruments())
    margin, recent = data_config.intraday_margin, now - timedelta(days=refresh_days)
    if live is not None:
        fresh = [a.instrument for a in assets if a.instrument in known]
        for instrument in fresh:
            _write_live_bars(store, live.ready(instrument, store.last_timestamp(instrument), now))
    due: list[tuple[LiveAsset, datetime]] = []
    for asset in assets:
        if asset.instrument in known:
            last, frame = store.last_timestamp(asset.instrument), source_frame(asset.source)
            if frame is not None and frame in SESSION_TIMEFRAMES:
                expected = session_bar_due(asset.instrument, frame, last, now, data_config)
            else:
                spacing = source_timeframe(asset.source)
                daily = spacing is not None and spacing >= DAILY_SPACING
                daily_close = last_daily_close(asset.instrument, now, data_config) if daily else None
                expected = bar_due(last, spacing, now, daily_close)
            behind = splits is not None and splits.data_behind(asset.instrument, now)
            if not (expected or behind) and not (live is not None and live.wants_check(asset.instrument, now, margin)):
                continue
            start = recent
            if last is not None:  # desde la última guardada si es más vieja (sin huecos); con splits, con solape
                start = min(recent, last if splits is None else last - OVERLAP)
            due.append((asset, start))
        else:
            due.append((asset, history_start))

    # Resultado de cada activo (aviso de fallo o velas retocadas), en el orden del universo aunque vayan en paralelo.
    failed: dict[Instrument, str] = {}
    retouched: dict[Instrument, int] = {}
    began, answered = clock(), threading.Event()  # ``answered``: Yahoo ha contestado a alguien en este paso

    def one(source: DataSource, asset: LiveAsset, start: datetime) -> None:
        try:
            if splits is not None:
                source = SplitCheckedSource(source, splits, store, now)
            if live is not None and source_frame(asset.source) in SESSION_TIMEFRAMES:
                source = CheckedSource(source, live, store._all_bars(asset.instrument), now, margin)  # mantenimiento
            report = ingest(source, asset.instrument, start, now, store, data_config, retrieved_at=now)
        except Exception as exc:  # red, proveedor caído, símbolo mal escrito...
            failed[asset.instrument] = f"{type(exc).__name__}: {exc}"
            return
        if report.cleaning.invalid_examples:  # si es la que toca, ese valor no decide: que el registro diga por qué
            reasons = "; ".join(report.cleaning.invalid_examples)
            print(f"velas descartadas de {asset.instrument.symbol}: {reasons}", file=sys.stderr, flush=True)
        if report.write.conflicts:
            retouched[asset.instrument] = report.write.conflicts
        if report.cleaning.received:
            answered.set()

    def parallel(asset: LiveAsset, start: datetime) -> None:
        asked = clock()
        try:
            if asked - began > (YAHOO_MAX_S if answered.is_set() else YAHOO_SILENCE_S):
                raise DataSourceUnavailableError("Yahoo no contesta a tiempo; se le pide en el siguiente paso")
            source = source_factory(asset.source, data_config)  # propia: la fuente guarda estado de la descarga
        except Exception as exc:
            failed[asset.instrument] = f"{type(exc).__name__}: {exc}"
            return
        one(source, asset, start)
        if clock() - asked < HUNG_S:
            answered.set()  # también si dice que no: solo cuenta el silencio

    pooled = [(a, st) for a, st in due if _parallel_kind(a.source)] if workers > 1 else []
    serial = [(a, st) for a, st in due if not (workers > 1 and _parallel_kind(a.source))]
    if pooled:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="velas") as pool:
            list(pool.map(lambda item: parallel(*item), pooled))
    # Una fuente por tipo (``ibkr:1h``...) para todo el paso y cerrada al final: cada fuente de IBKR abre su conexión
    # con el MISMO clientId de datos, así que una por activo daba «Error 326: client id is already in use».
    sources: dict[str, DataSource] = {}
    try:
        for asset, start in serial:
            try:
                if asset.source not in sources:
                    sources[asset.source] = source_factory(asset.source, data_config)
            except Exception as exc:
                failed[asset.instrument] = f"{type(exc).__name__}: {exc}"
                continue
            one(sources[asset.source], asset, start)
    finally:
        for source in sources.values():
            close = getattr(source, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):  # cerrar nunca debe tumbar el paso
                    close()
    for asset in assets:
        if asset.instrument in retouched:
            conflicts[asset.instrument.symbol] = retouched[asset.instrument]
    notes += _failure_notes(
        {a.instrument.symbol: failed[a.instrument] for a in assets if a.instrument in failed},
        {a.instrument.symbol for a in assets} - {a.instrument.symbol for a, _ in due if a.instrument not in failed},
        set() if reported_failures is None else reported_failures,
    )
    seen = {} if reported_conflicts is None else reported_conflicts
    if any(n > seen.get(symbol, 0) for symbol, n in conflicts.items()):
        detail = ", ".join(f"{symbol} ({n})" for symbol, n in conflicts.items())
        notes.append(
            f"datos: el proveedor ha retocado velas ya guardadas de {detail}. Se mantiene lo guardado (lo que vio el "
            "motor al decidir); es normal en las velas recientes y no frena las decisiones"
        )
    seen.update(conflicts)
    return notes


def next_step_pause(now: datetime, interval: timedelta, offset: timedelta = STEP_OFFSET) -> timedelta:
    """Pausa hasta el siguiente paso: el próximo múltiplo de ``interval`` del reloj + ``offset`` (nunca más de un
    ``interval``, como mínimo 5 s). Antes se esperaba ``interval`` DESPUÉS de cada paso, así que la vuelta duraba
    paso + 5 min y caía en cualquier minuto; ahora los pasos van a ritmo fijo justo cuando salen las velas."""
    span = interval.total_seconds()
    phase = (now.timestamp() - offset.total_seconds()) % span
    wait = span - phase
    return timedelta(seconds=min(span, max(5.0, wait)))


def opening_pause(session: LiveSession, now: datetime, pause: timedelta) -> timedelta:
    """``pause`` hasta el siguiente paso, o menos si hay órdenes esperando a que abra la bolsa.

    Con velas de 1 día las entradas se ejecutan todas al abrir, y su stop sale en el paso que las ve ejecutadas: con la
    pausa de siempre la posición podía pasar 5 minutos sin stop en IBKR, justo los más movidos del día."""
    engine = getattr(session, "engine", None)
    if engine is None:
        return pause
    opens, _ = UsMarketCalendar().next_session(now)
    if not any(i.asset_class in _SESSION_CLASSES and o.submitted_at < opens for i, o in engine.pending.items()):
        return pause
    if now < opens:
        return min(pause, opens - now + OPEN_LOOK)
    return min(pause, QUEUED_POLL) if now - opens < OPENING else pause


def stale_assets(
    reader: BarReader,
    universe: Sequence[Instrument],
    now: datetime,
    max_age: timedelta,
    daily_closes: Mapping[Instrument, datetime] | None = None,
) -> list[str]:
    """Activos cuya última vela conocida es más vieja que ``max_age`` (ese día no operan: no hay vela nueva).

    ``daily_closes``, de los que usan velas diarias: el último cierre que ya se puede tener. Con esa vela guardada no
    son viejos: tras un puente (jueves a lunes) la última tiene más de 4 días y es la que toca."""
    stale: list[str] = []
    for instrument in universe:
        last = reader.latest(instrument, as_of=now, count=1)
        if not last:
            stale.append(f"{instrument.symbol} (sin velas)")
        elif now - last[-1].timestamp > max_age and last[-1].timestamp < (daily_closes or {}).get(instrument, now):
            stale.append(f"{instrument.symbol} (última {last[-1].timestamp.isoformat(timespec='minutes')})")
    return stale


_ALWAYS_OPEN = frozenset({AssetClass.CRYPTO, AssetClass.FOREX})
_SESSION_CLASSES = frozenset({AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX})  # mercados con sesión diaria


def market_open(
    now: datetime,
    universe: Sequence[Instrument],
    data_config: DataConfig,
    *,
    grace: timedelta,
    calendar: UsMarketCalendar | None = None,
    daily: bool = False,
) -> bool:
    """True si toca dar pasos: algún activo es cripto/forex o la sesión de su bolsa está abierta.

    La ventana de una bolsa va de la apertura al cierre + retraso de ``data/`` + ``grace``, para recoger la vela de
    cierre en cuanto está disponible. Sin hora de apertura en ``config/data`` se toman las 8 h antes del cierre.
    Fines de semana fuera; los festivos se cuentan como sesión (un paso de más no hace nada: no hay vela nueva).
    Con ``calendar`` (S29, motor en tiempo real) las bolsas de Nueva York usan el calendario real: sin pasos en
    festivos y con el cierre anticipado de las 13:00. ``daily``: hay activos con velas diarias, que se fechan al cierre
    normal también esos días. Sin un paso a esa hora, la vela se leía en la sesión siguiente, ya tarde para decidir.
    """
    require_utc("now", now)
    for instrument in universe:
        if instrument.asset_class in _ALWAYS_OPEN:
            return True
        session = data_config.sessions.close_for(instrument)
        if calendar is not None and session.timezone == "America/New_York":
            delay = data_config.delay_for(instrument.asset_class) + grace
            if us_market_open(calendar, now, after_close=partial(_plus, delay)):
                return True
            today = calendar.local_day(now)
            if daily and calendar.is_early_close(today) and timedelta(0) <= now - session.close_utc(today) <= delay:
                return True
            continue
        local_day = now.astimezone(ZoneInfo(session.timezone)).date()
        for day in (local_day, local_day - timedelta(days=1)):
            if day.weekday() >= 5:
                continue
            close = session.close_utc(day)
            opens = session.open_utc(day) if session.open_time is not None else close - timedelta(hours=8)
            if opens <= now <= close + data_config.delay_for(instrument.asset_class) + grace:
                return True
    return False


def _plus(delta: timedelta, moment: datetime) -> datetime:
    return moment + delta


@dataclass(slots=True)
class LiveSession:
    """El motor montado para paper. Se construye con ``build_session``; los tests le pasan un cliente IBKR falso."""

    engine: Engine
    broker: IbkrBroker
    journal: EngineJournal
    config: LiveConfig
    store: BarStore
    data_config: DataConfig
    raw_reader: PointInTimeReader
    source_factory: Callable[[str, DataConfig], DataSource] = build_source
    state_dir: Path | None = None  # S6: foto de estado y buzón de órdenes de la API (None = sin API)
    price_sources: dict[Instrument, str] = field(default_factory=dict)  # última fuente apuntada en el diario
    reported_conflicts: dict[str, int] = field(default_factory=dict)  # velas retocadas ya avisadas (por símbolo)
    reported_failures: set[str] = field(default_factory=set)  # símbolos sin poder actualizar ya avisados
    analysis: LiveAnalysis | None = None  # S34: precios en directo y disparadores (None = apagado)
    briefing: BriefingRunner | None = None  # S36: informes de apertura y cierre (None = apagado)
    daily_report: DailyReportRunner | None = None  # informe diario tras el cierre de Nueva York (None = apagado)
    news_recorder: NewsRecorder | None = None  # noticias gratis de IBKR grabadas en sombra (None = apagado)
    splits: LiveSplits | None = None  # splits vistos en las velas o en IBKR
    live_bars: LiveBars | None = None  # velas en directo de Finnhub (None = solo Yahoo)
    bar_watch: BarWatch = field(default_factory=BarWatch)  # avisa si dejan de llegar velas con la bolsa abierta
    daily_try: datetime | None = None  # último paso dado con la bolsa cerrada para decidir sobre las velas diarias
    daily_tries: dict[tuple[Instrument, datetime], int] = field(default_factory=dict)  # sin decidir → reintentos dados

    @property
    def inbox(self) -> CommandInbox | None:
        return CommandInbox(self.state_dir / "commands.jsonl") if self.state_dir is not None else None

    def has_commands(self) -> bool:
        inbox = self.inbox
        return inbox is not None and inbox.pending()

    def continue_from(self, previous: LiveSession) -> None:
        """Al rotar la lista del día: lo que la sesión anterior ya avisó no se vuelve a avisar."""
        self.price_sources = previous.price_sources
        self.reported_conflicts = previous.reported_conflicts
        self.reported_failures = previous.reported_failures
        self.bar_watch = previous.bar_watch
        self.daily_try, self.daily_tries = previous.daily_try, previous.daily_tries
        if previous.live_bars is not None:
            self.use_live_bars(previous.live_bars)
        if self.engine.earnings is not None and previous.engine.earnings is not None:
            self.engine.earnings = previous.engine.earnings  # si no, a media sesión se volvían a pedir una a una
        if self.analysis is not None and previous.analysis is not None:
            self.analysis.continue_from(previous.analysis)

    def use_live_bars(self, live: LiveBars) -> None:
        """Las velas en directo pasan a seguir los valores de esta sesión, sin cortar la conexión."""
        self.live_bars = live
        live.set_assets((a.instrument, source_frame(a.source)) for a in self.config.assets)

    def run_once(self, now: datetime) -> StepResult:
        """Un paso completo (con candado). Los errores quedan en el diario y se relanzan."""
        require_utc("now", now)
        with process_lock(self.config.lock_path, now):
            notes: list[str] = []
            inbox = self.inbox
            # Órdenes de la app (kill-switch, capital): antes del paso, con el candado.
            applied = take_commands(inbox, self.engine, now) if inbox is not None else []
            # El botón de parada cierra ya: no espera a bajar las velas de todo el universo (minutos con 99 valores).
            stopping = KILL_SWITCH_DONE in applied and self.engine.kill_switch.active
            if self.config.refresh_data and not stopping:
                notes += refresh_bars(
                    self.config.assets,
                    self.store,
                    self.data_config,
                    now,
                    refresh_days=self.config.refresh_days,
                    history_start=self.config.history_start,
                    source_factory=self.source_factory,
                    reported_conflicts=self.reported_conflicts,
                    reported_failures=self.reported_failures,
                    live=self.live_bars,
                    splits=self.splits,
                )
                if self.live_bars is not None:
                    notes += self.live_bars.notes(now)
            closes = self._daily_closes(now)
            stale = stale_assets(self.raw_reader, self.config.universe, now, self.config.max_bar_age, closes)
            if stale:
                notes.append("datos viejos, hoy no operan: " + ", ".join(stale))
            missing = self.bar_watch.check(self._late_bars(now), now) if self.config.refresh_data else None
            if missing is not None:
                notes.append(missing)
            for text in notes:
                self.journal.record_note(Note(now, text), self.engine.mode)
            result = self.engine.step(now)
            if now == self.daily_try:  # los de justo tras el cierre no cuentan: gastaban los tres en 10 minutos
                self.daily_tries = {left: self.daily_tries.get(left, 0) + 1 for left in self._undecided(now)}
            self._note_price_sources(now)
            self._note_missing_earnings(now)
            if self.state_dir is not None:
                write_status(self.state_dir / "status.json", self.engine, result)
            return result

    def _note_missing_earnings(self, now: datetime) -> None:
        earnings = self.engine.earnings
        warning = earnings.outage(now) if isinstance(earnings, CachedEarningsDates) else None
        if warning is not None:
            self.journal.record_note(Note(now, warning), self.engine.mode)

    def _daily_closes(self, now: datetime) -> dict[Instrument, datetime]:
        """De los activos con velas diarias: el último cierre cuya vela ya se puede tener en ``now``."""
        found = ((i, last_daily_close(i, now, self.data_config)) for i in daily_assets(self.config.assets))
        return {instrument: close for instrument, close in found if close is not None}

    def _undecided(self, now: datetime) -> list[tuple[Instrument, datetime]]:
        """Activos con velas diarias sin decidir sobre la del último cierre, cada uno con la fecha de ese cierre."""
        found = ((i, close, self.engine.last_decided(i)) for i, close in self._daily_closes(now).items())
        return [(i, close) for i, close, seen in found if seen is None or seen < close]

    def wants_daily_step(self, now: datetime) -> bool:
        """Con la bolsa cerrada: ¿toca un paso para decidir sobre las velas diarias del último cierre?

        Se decide una vez al día y hay tiempo hasta la apertura siguiente, pero el bucle solo da pasos unos minutos tras
        el cierre. Con el equipo apagado, Yahoo o IBKR caídos en ese rato, o un valor que entra en la lista por la
        noche, al abrir ya era tarde y se perdía la decisión del día. Se reintenta cada ``DAILY_RETRY``: por cada valor,
        ``DAILY_TRIES`` veces; si les pasa a la mitad o más no es cosa de ellos, y se sigue hasta que abra.
        """
        left = self._undecided(now)
        tired = all(self.daily_tries.get(one, 0) >= DAILY_TRIES for one in left)
        if not left or (tired and 2 * len(left) < len(daily_assets(self.config.assets))):
            return False
        if self.daily_try is not None and now - self.daily_try < DAILY_RETRY:
            return False
        self.daily_try = now
        return True

    def _late_bars(self, now: datetime) -> dict[str, bool]:
        """Símbolo → si le falta la vela que ya debería tener, de los activos en los que se puede saber ahora."""
        grace = bar_grace(self.config, self.data_config)
        closes = self._daily_closes(now - grace)
        out: dict[str, bool] = {}
        for asset in self.config.assets:
            bars = self.raw_reader.latest(asset.instrument, as_of=now, count=1)
            last = bars[-1].timestamp if bars else None
            spacing = source_timeframe(asset.source)
            close = closes.get(asset.instrument)
            late = bar_late(asset.instrument, spacing, last, now, self.data_config.sessions, grace, close)
            if late is not None:
                out[asset.instrument.symbol] = late
        return out

    def analyze(self, now: datetime) -> list[Trigger]:
        """S34: un ciclo de análisis entre velas. Cada disparador pide una decisión extra (mismo director y ``risk/``).

        Nunca lanza: un fallo se apunta en el diario y el motor sigue. Sin ``analysis`` o fuera de sesión no hace nada.
        """
        require_utc("now", now)
        if self.analysis is None or not market_open(
            now, self.config.universe, self.data_config, grace=timedelta(0), calendar=self.config.us_calendar
        ):
            return []
        try:
            triggers = self.analysis.poll(now)
        except Exception as exc:
            self.journal.record_note(
                Note(now, f"análisis en directo: error {type(exc).__name__}: {exc}"), self.engine.mode
            )
            return []
        if not triggers:
            return []
        with process_lock(self.config.lock_path, now):
            for trigger in triggers:
                self._run_trigger(trigger, now)
        return triggers

    def report(self, now: datetime) -> str | None:
        """S36: lanza el informe de apertura o de cierre si toca (ver ``engine.live_pro.BriefingRunner``). No lanza."""
        require_utc("now", now)
        if self.daily_report is not None and self.daily_report.tick(now) is not None:
            return "diario"
        return self.briefing.tick(now) if self.briefing is not None else None

    def _run_trigger(self, trigger: Trigger, now: datetime) -> None:
        assert self.analysis is not None
        instrument = trigger.instrument
        self.journal.record_note(
            Note(now, f"disparador {trigger.kind}: {trigger.reason}", instrument), self.engine.mode
        )
        try:
            quote = self.analysis.last_quotes.get(instrument)
            if quote is None:
                self.journal.record_note(
                    Note(now, "disparador sin precio en directo: no se decide", instrument), self.engine.mode
                )
                return
            if self._price_split(instrument, quote.price, now):
                note = Note(now, "el salto es un split, no un movimiento: no se decide", instrument)
                self.journal.record_note(note, self.engine.mode)
                return
            analysis = self.analysis
            record = self.engine.decide_extra(
                instrument,
                now,
                quote.price,
                f"{trigger.kind}: {trigger.reason}",
                provisional=lambda last: analysis.provisional_bar(instrument, last, now),
            )
            if record is None:
                self.journal.record_note(Note(now, "decisión extra: nada que hacer", instrument), self.engine.mode)
        except Exception as exc:
            self.journal.record_note(
                Note(now, f"decisión extra fallida: {type(exc).__name__}: {exc}", instrument), self.engine.mode
            )

    def _price_split(self, instrument: Instrument, price: float, now: datetime) -> bool:
        """¿El precio en directo salta frente a la última vela por un split? Se mira con Yahoo antes de decidir nada y,
        si ya se puede, se corrigen las velas. Si Yahoo no contesta, tampoco se decide con un precio así."""
        bars = self.raw_reader.latest(instrument, as_of=now, count=1)
        asset = next((a for a in self.config.assets if a.instrument == instrument), None)
        if self.splits is None or asset is None or not bars or not is_jump(price, bars[-1].close):
            return False
        source = self.source_factory(asset.source, self.data_config)
        try:
            since = bars[-1].timestamp - OVERLAP
            SplitCheckedSource(source, self.splits, self.store, now).fetch(instrument, since, now)
        except DataSourceUnavailableError:
            return True
        finally:
            close = getattr(source, "close", None)
            if callable(close):
                close()
        return not is_jump(price, self.raw_reader.latest(instrument, as_of=now, count=1)[-1].close)

    def _note_price_sources(self, now: datetime) -> None:
        """Apunta en el diario de dónde sale el precio de cada posición, solo cuando cambia (no en cada paso)."""
        current = self.broker.price_sources
        for instrument, source in sorted(current.items(), key=lambda kv: kv[0].symbol):
            if self.price_sources.get(instrument) != source:
                text = f"precio de {instrument.symbol}: {source}"
                self.journal.record_note(Note(now, text, instrument), self.engine.mode)
        self.price_sources = current


def build_session(
    *,
    client: Any,
    config: LiveConfig,
    store: BarStore,
    data_config: DataConfig,
    journal: EngineJournal,
    settings: IbkrSettings | None = None,
    engine_config: EngineConfig | None = None,
    limits: RiskLimits | None = None,
    costs: CostEstimator | None = None,
    actions: CorporateActionSource | None = None,
    event_sources: Sequence[EventSource] = (),
    capital: float | None = None,
    source_factory: Callable[[str, DataConfig], DataSource] = build_source,
    ml_model: WeightModel | None = None,
    mode: str = MODE,
    strategy_ids: frozenset[str] | None = None,
) -> LiveSession:
    """Monta el motor de paper con las piezas reales (las mismas que ``engine.backtest``) e ``IbkrBroker``."""
    settings = settings or IbkrSettings.load()
    check_tradable(config.universe, settings)
    limits = limits or load_risk_limits()
    costs = costs or CostModel.from_config()
    engine_config = engine_config or EngineConfig.from_config()
    state_dir = engine_config.state_path.parent if engine_config.state_path is not None else None
    # Los splits del CSV más los que se noten en vivo (en las velas o en IBKR), que se recuerdan entre reinicios.
    splits = LiveSplits(
        actions if actions is not None else MemoryCorporateActions(),
        state_dir / "splits.json" if state_dir is not None else None,
    )
    allocated = capital or engine_config.allocated_capital or limits.allocated_capital

    # S20: con un modelo de pesos APROBADO, sus pesos multiplican a los de régimen; sin él, votación de S2/S9.
    director_params = apply_weights(load_params(), ml_model)
    raw = PointInTimeReader(store)
    # Estrategias y director: precios ajustados point-in-time (C3); IBKR ejecuta a precios reales.
    reader = GuardedReader(AdjustedReader(raw, splits.for_reader()))
    kill_switch = KillSwitch()
    # S31: órdenes limitadas / al cierre (apagado por defecto); «diarias» = activos con velas de 1 día o más.
    style = OrderStyle.from_config().with_daily(daily_assets(config.assets))
    broker = IbkrBroker(client, costs, settings, initial_cash=allocated, universe=config.universe, order_style=style)
    engine = Engine(
        reader=reader,
        universe=config.universe,
        # S33: en real solo las estrategias aprobadas (validación y paper); None = todas (paper)
        strategies=[
            s
            for s in default_strategies(reader, config.universe)
            if strategy_ids is None or s.strategy_id in strategy_ids
        ],
        director=VotingDirector(
            reader,
            costs,
            director_params,
            allow_short=limits.allow_short,
            bench_path=_bench_path(),  # banquillo: estrategias en mala racha en real no votan
            strategy_state_path=_selection_path(),  # validación continua: cuánto pesa el voto de cada una
        ),
        risk=RiskEngine(
            limits,
            costs,
            kill_switch,
            vol_target=PortfolioVolTarget(reader),
            entry_filters=EntryFilters(reader, config.universe),
        ),
        broker=broker,
        journal=journal,
        kill_switch=kill_switch,
        allocated_capital=allocated,
        mode=mode,
        config=engine_config,
        event_sources=tuple(event_sources) + _market_type_sources(director_params, data_config, source_factory),
        corporate_actions=splits,  # S17: splits y dividendos del día cuadrados con IBKR
        sessions=data_config.sessions,
        # Decisión #50: fechas de resultados de Yahoo para no abrir en días de resultados (solo en vivo).
        earnings=CachedEarningsDates() if engine_config.earnings_blackout_days > 0 else None,
    )
    return LiveSession(
        engine, broker, journal, config, store, data_config, raw, source_factory, state_dir, splits=splits
    )


def _market_type_sources(
    params: Any, data_config: DataConfig, source_factory: Callable[[str, DataConfig], DataSource]
) -> tuple[EventSource, ...]:
    """S36: con ``market_type.enabled`` (config/portfolio), el tipo de mercado de C30 llega al director.

    Se mide con velas DIARIAS de SPY y del VIX, que el almacén del motor (1 h, sin VIX) no tiene: van en su propia
    carpeta y se ponen al día solas (``engine.market_type_feed``)."""
    if not params.market_type.enabled:
        return ()
    from engine.market_type_feed import SUBFOLDER, DailyContextReader
    from events.fear import VIX
    from events.regime import SPY, MarketTypeEventSource

    feed = DailyContextReader(data_config.store_path / SUBFOLDER, (SPY, VIX), data_config, source_factory)
    return (MarketTypeEventSource(feed),)


def _load_actions(data_config: DataConfig, store: BarStore) -> MemoryCorporateActions:
    path = data_config.corporate_actions_path
    if path is not None and not path.exists():
        # Primera vez: CSV vacío con sus columnas. Sin filas = ningún split ni dividendo conocido (lo mismo que antes,
        # pero ya está el sitio donde apuntarlos).
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(",".join(CSV_COLUMNS) + "\n", encoding="utf-8")
        print(
            f"Creado {path} (vacío). Los splits se notan solos; si quieres ajustar también los dividendos, añade una "
            "fila por cada uno (symbol,ex_date,kind,value; ver data/README.md).",
            file=sys.stderr,
        )
    if path is not None and path.exists():
        return load_actions_csv(path, store.instruments(), sessions=data_config.sessions)
    print(
        "AVISO: sin archivo de acciones corporativas (corporate_actions_path vacío en config/data): los dividendos no "
        "se ajustan (los splits sí: se notan solos).",
        file=sys.stderr,
    )
    return MemoryCorporateActions()


def _wait(
    session: LiveSession,
    interval: timedelta,
    sleep: Callable[[float], None],
    beat: Callable[[], None] = lambda: None,
    tick: Callable[[], None] | None = None,
    tick_every: float = 30.0,
) -> None:
    """Espera ``interval``, pero vuelve antes si la app ha mandado una orden (el kill-switch no espera 5 min).

    ``beat`` avisa al vigilante de que el bucle sigue vivo mientras espera."""
    remaining = interval.total_seconds()
    since_tick = 0.0
    while remaining > 0:
        chunk = min(5.0, remaining)
        sleep(chunk)
        remaining -= chunk
        since_tick += chunk
        beat()
        if tick is not None and since_tick >= tick_every:  # S34: análisis entre velas
            since_tick = 0.0
            tick()
            beat()
        if session.has_commands():
            return


def _build_analysis(
    client: Any,
    config: LiveConfig,
    settings: IbkrSettings,
    journal: EngineJournal,
    now: datetime,
    news: ImportantNewsSource | None = None,
    mode: str = MODE,
) -> LiveAnalysis | None:
    """S34: precios en directo (sin cripto, máx. ``max_lines``) de Yahoo (gratis) o de IBKR (``live_analysis.source``).

    Con ``source: ibkr`` y un cliente sin precios en directo → None. Yahoo no usa el cliente: sin suscripción de datos
    de EE. UU., IBKR no da ticks a la cuenta paper (error 10197) y Yahoo sí (velas de 1 min casi al momento).
    """
    from execution.live_quotes import IbkrQuoteFeed
    from execution.yahoo_quotes import YahooQuoteFeed

    # Un valor del escáner con velas de 1 día decide solo tras el cierre: un disparador a media sesión abriría entradas
    # sobre una vela a medias, y con ellas no se ha medido nada.
    watched = [a.instrument for a in config.assets if source_frame(a.source) != DAILY_FRAME]
    if not watched:
        journal.record_note(Note(now, "análisis en directo: apagado, todos los valores deciden tras el cierre"), mode)
        return None
    feed: IbkrQuoteFeed | YahooQuoteFeed
    if config.analysis.source == "yahoo":
        feed = YahooQuoteFeed(watched, max_lines=config.analysis.max_lines)
    else:
        if not all(hasattr(client, name) for name in ("subscribe_quote", "unsubscribe_quote", "read_tick")):
            print("AVISO: el cliente de IBKR no da precios en directo: análisis entre velas apagado.", file=sys.stderr)
            return None
        feed = IbkrQuoteFeed(client, watched, base_currency=settings.base_currency, max_lines=config.analysis.max_lines)
    names = ", ".join(i.symbol for i in feed.instruments)
    journal.record_note(
        Note(now, f"análisis en directo activado ({config.analysis.source}): {len(feed.instruments)} líneas ({names})"),
        mode,
    )
    if feed.skipped:
        skipped = ", ".join(i.symbol for i in feed.skipped)
        journal.record_note(
            Note(now, f"análisis en directo: sin línea para {skipped} (cripto, no operable o tope)"), mode
        )
    return LiveAnalysis(config.analysis, feed, news)  # news: noticias de C29 (S36, ``engine.live_pro``) o ninguna


def _analysis_tick(
    session: LiveSession, config: LiveConfig, clock: Callable[[], datetime]
) -> tuple[Callable[[], None] | None, float]:
    if getattr(session, "analysis", None) is None:
        return None, 30.0
    return (lambda: _safe_analyze(session, clock())), config.analysis.poll_seconds


def _safe_analyze(session: LiveSession, now: datetime) -> None:
    try:
        for trigger in session.analyze(now):
            print(
                f"{now.isoformat(timespec='minutes')}: disparador {trigger.kind} en {trigger.instrument.symbol}",
                flush=True,
            )
    except LockedError:
        pass  # el paso normal tiene el candado: el siguiente ciclo lo intenta
    except Exception as exc:
        print(f"Error en el análisis en directo: {type(exc).__name__}: {exc}", file=sys.stderr)


def _bench_path() -> Path | None:
    """Archivo del banquillo si está encendido (``config/strategy_bench``); config rota → sin banquillo."""
    try:
        cfg = BenchConfig.from_config()
    except (ValueError, OSError) as exc:
        print(f"Banquillo apagado: config/strategy_bench no vale ({exc})", file=sys.stderr)
        return None
    return cfg.state_path if cfg.enabled else None


def _selection_path() -> Path | None:
    """Pesos de la validación continua si está encendida (``config/strategy_selection``); config rota → sin ella."""
    try:
        cfg = SelectionConfig.from_config()
    except (ValueError, OSError) as exc:
        print(f"Validación continua apagada: config/strategy_selection no vale ({exc})", file=sys.stderr)
        return None
    return cfg.state_path if cfg.enabled else None


def _safe_selection(session: LiveSession, journal_path: Path, now: datetime) -> None:
    """Revisión semanal de los pesos (solo paper, con los mercados cerrados). Nunca para el motor."""
    try:
        for text in run_weekly_selection(journal_path=journal_path, now=now, journal=session.journal, mode=MODE):
            print(f"{now.isoformat(timespec='minutes')}: {text}", flush=True)
    except Exception as exc:  # nunca debe parar el motor
        print(f"Error en la validación continua: {type(exc).__name__}: {exc}", file=sys.stderr)


def _safe_bench(session: LiveSession, journal_path: Path, now: datetime, beat: Callable[[], None]) -> None:
    """Revisión semanal del banquillo (solo paper, con los mercados cerrados). Nunca para el motor."""
    try:
        engine = session.engine
        simulate = backtest_simulator(
            session.raw_reader,
            session.config.universe,
            engine.allocated_capital,
            sessions=session.data_config.sessions,
            beat=beat,
        )
        for text in run_weekly_bench(
            journal_path=journal_path,
            voting=[s.strategy_id for s in engine.strategies],
            simulate=simulate,
            now=now,
            journal=session.journal,
            mode=MODE,
        ):
            print(f"{now.isoformat(timespec='minutes')}: {text}", flush=True)
    except Exception as exc:  # el banquillo nunca debe parar el motor
        print(f"Error en el banquillo: {type(exc).__name__}: {exc}", file=sys.stderr)


def _safe_report(session: LiveSession, now: datetime) -> None:
    report = getattr(session, "report", None)
    if report is None:
        return
    try:
        kind = report(now)
        if kind is not None:
            print(f"{now.isoformat(timespec='minutes')}: informe de {kind} guardado", flush=True)
    except Exception as exc:  # un informe nunca debe parar el motor
        print(f"Error en el informe: {type(exc).__name__}: {exc}", file=sys.stderr)


def _connect_for_news(broker: Any, client: Any, settings: IbkrSettings) -> None:
    """Abre la conexión con IBKR para leer noticias si no la hay (los analistas publican antes de la apertura).

    Un solo intento, para no frenar el bucle. ``broker.disconnect()`` antes de conectar obliga al broker a hacer su
    comprobación completa (cuenta, órdenes y posiciones) en el siguiente paso, igual que si reconectara él.
    """
    if client.is_connected():
        return
    broker.disconnect()
    client.connect(settings.host, settings.port, settings.client_id, settings.connect_timeout_s)


def _safe_warm_earnings(session: LiveSession, now: datetime, beat: Callable[[], None]) -> None:
    """Pide antes de abrir las fechas de resultados del universo del día (``CachedEarningsDates.warm``). El motor las
    consulta de una en una al decidir: con 99 valores, el primer paso de la sesión se iba en esas descargas."""
    engine = getattr(session, "engine", None)
    warm = getattr(getattr(engine, "earnings", None), "warm", None)
    if engine is None or not callable(warm):
        return
    symbols = [i.symbol for i in engine.universe if i.asset_class is AssetClass.STOCK]
    try:
        beat()
        fetched = warm(symbols, now)
        beat()
        if fetched:
            print(f"{now.isoformat(timespec='minutes')}: fechas de resultados listas: {fetched} valores", flush=True)
    except Exception as exc:  # solo adelanta trabajo: nunca para el motor
        print(f"Error al adelantar fechas de resultados: {type(exc).__name__}: {exc}", file=sys.stderr)


def _safe_record_news(session: LiveSession, now: datetime) -> None:
    """Graba los titulares de IBKR si toca (``live_pro.ibkr_news``). Nunca para el motor.

    Va DESPUÉS del paso: son hasta 10 consultas a IBKR y las decisiones de la vela recién cerrada no deben esperar."""
    recorder = getattr(session, "news_recorder", None)
    if recorder is None:
        return
    try:
        new = recorder.tick(now)
        if new:
            print(f"{now.isoformat(timespec='minutes')}: noticias de IBKR: {new} nuevas", flush=True)
    except Exception as exc:  # noqa: BLE001 - por si acaso: el grabador ya no lanza
        print(f"Error al grabar noticias: {type(exc).__name__}: {exc}", file=sys.stderr)


def _load_ml_model() -> WeightModel | None:
    cfg = ml_config()
    try:
        model = ModelStore.load(cfg.model_path).active if cfg.enabled else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # Un modelo ilegible no deja al motor sin arrancar: vota sin ML, como antes de tener el primero.
        print(f"AVISO: no se pudo leer el modelo del ML ({exc}): el director vota sin él.", file=sys.stderr)
        return None
    if model is not None:
        print(f"Director con ML: modelo v{model.version} ({model.n_trades} operaciones)", file=sys.stderr)
    return model


def auto_retrain(journal_path: Path, reader: BarReader, now: datetime, cfg: MLConfig | None = None) -> str | None:
    """Reentreno automático del director (S20): con los mercados cerrados, una vez al día.

    Usa las operaciones reales del diario y, si ``shadow_weight`` > 0, las sombras (con velas point-in-time de
    ``reader``). ``retrain`` decide si toca (días u operaciones nuevas) y valida fuera de muestra; el modelo nuevo
    solo se usa si se aprueba, al abrir la siguiente sesión (cambio de universo del día o reinicio). Nunca para el
    motor: cualquier error se devuelve como texto. ``None`` = el ML o el reentreno automático están apagados.
    """
    try:
        cfg = cfg or ml_config()
        if not cfg.enabled or not cfg.auto_retrain:
            return None
        from engine.journal import read_journal
        from validation.trial_registry import TrialRegistry

        data = read_journal(journal_path)
        counts = learns_from(data, cfg)
        shadows = shadow_samples([d for d in data.decisions if counts(d)], data.fills, reader, cfg, now)
        cfg.registry_path.parent.mkdir(parents=True, exist_ok=True)
        result = retrain(
            data.decisions,
            data.fills,
            cfg,
            now,
            store=ModelStore.load(cfg.model_path),
            registry=TrialRegistry(cfg.registry_path),
            shadows=shadows,
            counts=counts,
        )
        return f"ML: {result.message}"
    except Exception as exc:  # aprender nunca debe parar el motor
        return f"ML: reentreno fallido ({type(exc).__name__}: {exc})"


def _open_session(
    config: LiveConfig,
    client: Any,
    settings: IbkrSettings,
    store: BarStore,
    data_config: DataConfig,
    journal: EngineJournal,
    engine_config: EngineConfig,
    capital: float | None,
    now: datetime,
    mode: str = MODE,
    strategy_ids: frozenset[str] | None = None,
) -> LiveSession:
    """Monta la sesión con sus extras (S36 y S34). Se usa al arrancar y al cambiar el universo del día (S29)."""
    session = build_session(
        settings=settings,
        client=client,
        config=config,
        store=store,
        data_config=data_config,
        journal=journal,
        engine_config=engine_config,
        actions=_load_actions(data_config, store),
        capital=capital,
        ml_model=_load_ml_model(),
        mode=mode,
        strategy_ids=strategy_ids,
    )
    path = getattr(journal, "path", None)
    if config.daily_report and isinstance(path, Path):  # informe diario: resultado, operaciones y qué filtro frena
        after = AFTER_DAILY_BARS if daily_assets(config.assets) else DEFAULT_AFTER
        session.daily_report = DailyReportRunner(path, path.parent / "informes", journal, mode, after)
    news: ImportantNewsSource | None = None
    if config.pro.any:  # S36: calendario, noticias de C29 e informes (todo apagado por defecto)
        parts = build_pro(
            config.pro,
            universe=config.universe,
            journal=journal,
            mode=mode,
            state_dir=engine_config.state_path.parent if engine_config.state_path is not None else None,
            analysis_enabled=config.analysis.enabled,
            ibkr_client=client,
            ibkr_connect=lambda: _connect_for_news(session.broker, client, settings),
        )
        if parts.calendar is not None and config.pro.calendar:
            session.engine.calendar = parts.calendar  # no abrir cerca de un evento y bajar el riesgo ese día
        session.briefing = parts.briefing
        session.news_recorder = parts.recorder
        news = parts.news
    if config.analysis.enabled:
        session.analysis = _build_analysis(client, config, settings, session.journal, now, news, mode)
    return session


def _close_session(session: LiveSession) -> None:
    analysis = getattr(session, "analysis", None)
    if analysis is not None and hasattr(analysis.feed, "close"):
        analysis.feed.close()
    session.broker.disconnect()


def held_instruments(settings: IbkrSettings) -> list[Instrument]:
    """Activos con posición abierta u orden en curso según el libro propio (S29: nunca salen del universo del día).

    Con velas diarias la entrada se envía tras el cierre y espera a la apertura, y la lista cambia entre medias: sin
    contar las órdenes, el valor podía salir de ella y abrirse la posición fuera del universo.

    Si el libro no se puede leer, lanza: decir «no hay posiciones» las dejaba fuera del universo, sin velas ni stops."""
    ledger = Ledger.load(settings.ledger_path)
    held = [p.instrument for p in ledger.positions.values() if p.quantity != 0]
    ordered = [o.instrument for o in ledger.orders.values() if not o.status.is_terminal and not o.protective]
    return list(dict.fromkeys([*held, *ordered]))


def _plan_of_the_day(
    realtime: RealtimeUniverse, settings: IbkrSettings, now: datetime, session: LiveSession
) -> LinePlan | None:
    """El universo que toca ahora; ``None`` si no se sabe qué posiciones hay abiertas (se sigue con el de antes)."""
    try:
        held = held_instruments(settings)
    except (OSError, ValueError) as exc:
        print(f"Universo del día sin revisar (no se pudo leer el libro de posiciones): {exc}", file=sys.stderr)
        return None
    engine = getattr(session, "engine", None)
    return realtime.assets(now, held, busy=bool(engine and engine.pending))


def _apply_plan(config: LiveConfig, plan: Any, journal: EngineJournal, now: datetime, mode: str = MODE) -> LiveConfig:
    """``config`` con el universo del plan del día; deja en el diario qué entró y qué se quedó fuera."""
    assets = tuple(LiveAsset(a.instrument, a.source) for a in plan.assets)
    text = (
        f"motor en tiempo real: {len(assets)} activos, {plan.lines_used} líneas de datos "
        f"(tope {config.realtime.max_lines})"
    )
    frames: dict[str, int] = {}
    for asset in assets:
        frame = source_frame(asset.source)
        if frame is not None:
            frames[frame] = frames.get(frame, 0) + 1
    if len(frames) > 1:  # #47: cuántos activos opera en cada marco
        text += "; velas: " + ", ".join(f"{frames[f]} de {f}" for f in SCANNER_TIMEFRAMES if f in frames)
    if plan.left_out:  # sin líneas libres o ajenos al sistema: cada uno lleva su motivo
        rest = len(plan.left_out) - 3
        text += "; fuera: " + ", ".join(plan.left_out[:3]) + (f" y {rest} más" if rest > 0 else "")
    journal.record_note(Note(now, text), mode)
    for warning in plan.warnings:
        journal.record_note(Note(now, f"motor en tiempo real: {warning}"), mode)
    return replace(config, assets=assets)


def _load_scanner(client: Any) -> WatchlistSource | None:
    """Escáner de C25 si está instalado (``scanner.build_live_source(client)``); si no, solo el universo fijo."""
    import importlib

    try:
        module: Any = importlib.import_module("scanner")
    except ImportError:
        print("AVISO: motor en tiempo real sin escáner (C25 no está instalado): se usa el universo fijo.")
        return None
    build = getattr(module, "build_live_source", None)
    if build is None:
        print("AVISO: el escáner no tiene build_live_source(client): se usa el universo fijo.")
        return None
    source: WatchlistSource = build(client)
    return source


def _trading212_client(settings: IbkrSettings) -> Callable[[], Any]:
    """S49: cliente de la demo de Trading 212, con lo suyo guardado junto al libro."""
    from execution.trading212_client import KEY_ENV, SECRET_ENV, Trading212Client

    env = {**read_dotenv(ROOT / ".env"), **os.environ}
    folder = (settings.ledger_path or ROOT / "var" / "ledger.json").parent
    return partial(
        Trading212Client,
        env.get(KEY_ENV, ""),
        env.get(SECRET_ENV, ""),
        orders_path=folder / "trading212_ordenes.json",
        instruments_path=folder / "trading212_activos.json",
    )


def _real_gate(real: RealMode, now: datetime) -> Gate:
    """Puerta del modo real con el resultado neto y los periodos del diario REAL (``<state_dir>/journal.jsonl``)."""
    path = real.config.state_dir / "journal.jsonl"
    points: list[tuple[datetime, float]] = []
    if path.exists():
        from engine.journal import read_journal

        points = [(e.at, e.equity) for e in read_journal(path).equity]
    net = (points[-1][1] - points[0][1]) if len(points) > 1 else 0.0
    return real.gate(now, net_pnl=net, days_positive=periods_from_equity(points, real.config.scale_every_days))


def _order_by_hand(engine_config: EngineConfig, stop_reason: str | None, who: str | None) -> int:
    """``--parar`` y ``--reanudar``: dejan la orden en el buzón del motor, igual que la app.

    Antes cambiaban el estado desde este otro proceso: con el bucle en marcha, el motor lo pisaba al guardar el suyo y
    el kill-switch se perdía aunque aquí dijera «ACTIVADO».
    """
    if engine_config.state_path is None:
        raise ValueError("config/engine: sin state_path el motor no tiene buzón de órdenes")
    inbox = CommandInbox(engine_config.state_path.parent / "commands.jsonl")
    if stop_reason is not None:
        inbox.send("kill_switch_on", {"reason": stop_reason.strip() or "desde la consola"})
        print("Kill-switch pedido: no entra nada nuevo y se cierran las posiciones.")
    else:
        if not (who or "").strip():
            raise ValueError("--reanudar necesita el nombre de quien lo pide")
        inbox.send("kill_switch_off", {"who": who})
        print("Pedido quitar el kill-switch.")
    print("El motor lo aplica en unos segundos si está en marcha; si no, en cuanto arranque.")
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time_module.sleep,
    client_factory: Callable[[], Any] | None = None,
    scanner_factory: Callable[[Any], WatchlistSource | None] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.live", description="Motor operando en IBKR paper")
    when = parser.add_mutually_exclusive_group(required=True)
    when.add_argument("--una-vez", action="store_true", help="un paso ahora y termina (para cron o el Programador)")
    when.add_argument(
        "--bucle", action="store_true", help="un paso cada interval_minutes mientras algún mercado esté abierto"
    )
    when.add_argument("--parar", metavar="MOTIVO", help="activa el kill-switch (cierra todo en el siguiente paso)")
    when.add_argument("--reanudar", metavar="QUIEN", help="desactiva el kill-switch (queda en el diario quién)")
    parser.add_argument("--capital", type=float, default=None, help="capital asignado (por defecto, config)")
    parser.add_argument(
        "--ignorar",
        metavar="SIMBOLOS",
        default="",
        help="posiciones de la cuenta que NO son del sistema (p. ej. NVDA ya comprada a mano): se dejan fuera del "
        "libro, del capital y de la conciliación (también IBKR_IGNORAR en .env)",
    )
    parser.add_argument(
        "--adoptar-posiciones",
        action="store_true",
        help="si al arrancar IBKR tiene posiciones que el libro no conoce, las toma como del sistema a su coste de "
        "IBKR (el cash del sistema baja en lo que costaron). Por defecto el motor se para para que lo revise alguien",
    )
    parser.add_argument(
        "--real",
        action="store_true",
        help="S33: DINERO REAL. Solo arranca si la puerta de execution/real_mode está abierta (los dos confirmaron)",
    )
    parser.add_argument("--pasos", type=int, default=None, help=argparse.SUPPRESS)  # tests: límite de --bucle
    args = parser.parse_args(argv)

    try:
        config = LiveConfig.from_config()
        engine_config = EngineConfig.from_config()
        mode = MODE
        real: RealMode | None = None
        real_gate: Gate | None = None
        if args.real:  # S33: estado, libro, diario y candado propios (el de paper sigue en marcha a la vez)
            real, mode = RealMode(RealModeConfig.from_config()), REAL_MODE
            rdir = real.config.state_dir
            engine_config = replace(
                engine_config, state_path=rdir / "engine_state.json", journal_path=rdir / "journal.jsonl"
            )
            config = replace(config, lock_path=rdir / "live.lock")
        if args.parar is not None or args.reanudar is not None:  # la orden se deja también con la puerta cerrada
            return _order_by_hand(engine_config, args.parar, args.reanudar)
        if real is not None:  # capital y estrategias, los de la puerta
            real_gate = _real_gate(real, clock())
            if not real_gate.open:
                print("Dinero real BLOQUEADO:\n  - " + "\n  - ".join(real_gate.reasons), file=sys.stderr)
                return 5
            engine_config = replace(engine_config, allocated_capital=real_gate.capital)
        data_config = load_data_config()
        store_path = config.store_path or data_config.store_path
        routes = TimeframeRoutedBackend(Path(store_path))  # #47: carpeta propia para las velas de 15 y 30 min
        store = BarStore(routes)
        route_assets(routes, config.assets, store, store_path)
        settings = IbkrSettings.load()
        if real is not None and settings.broker != "ibkr":
            raise ValueError("Trading 212 solo se usa en su demo: con dinero real, no")
        if client_factory is None and settings.broker == "trading212":  # S49: solo su demo
            client_factory = _trading212_client(settings)
        elif client_factory is None:
            from execution.ib_async_client import IbAsyncClient
            from execution.public_prices import PublicCryptoPrices

            # Cripto valorada con el precio en vivo gratis de Coinbase/Kraken; PRECIOS_CRIPTO_PUBLICOS=0 lo apaga.
            env = {**read_dotenv(ROOT / ".env"), **os.environ}
            public = None if env.get("PRECIOS_CRIPTO_PUBLICOS", "1").strip() == "0" else PublicCryptoPrices()
            client_factory = partial(IbAsyncClient, public_prices=public)
        journal_path = engine_config.journal_path or Path("engine_state/journal.jsonl")
        journal_path.parent.mkdir(parents=True, exist_ok=True)
        journal = JsonlJournal(journal_path, frame_of=lambda i: bar_frame(config.source_of(i)))
        settings = replace(
            settings,
            ignore_symbols=settings.ignore_symbols | parse_symbols(args.ignorar),
            on_startup_mismatch="adopt" if args.adoptar_posiciones else settings.on_startup_mismatch,
        )
        if real is not None and real_gate is not None:
            env_real = {**read_dotenv(ROOT / ".env"), **os.environ}
            settings = settings.for_real(
                real_gate,
                port=int(env_real.get("IBKR_PORT_REAL") or 7496),
                account=real.config.account,
                ledger_path=real.config.state_dir / "ledger.json",
            )
            print(f"DINERO REAL: cuenta {real.config.account}, capital {real_gate.capital:,.0f}")
        if settings.ignore_symbols:
            print(f"Posiciones ajenas al sistema (no se tocan): {', '.join(sorted(settings.ignore_symbols))}")
        client = client_factory()
        calendar = config.us_calendar
        realtime: RealtimeUniverse | None = None
        if config.realtime.enabled:  # S29: universo del día = posiciones + fijos + escáner, sin pasar de las líneas
            scanner = (scanner_factory or _load_scanner)(client)
            realtime = RealtimeUniverse(
                config.realtime,
                [(a.instrument, a.source) for a in config.assets],
                scanner,
                calendar=calendar,
                ignore=settings.ignore_symbols,
            )
            config = _apply_plan(config, realtime.assets(clock(), held_instruments(settings)), journal, clock(), mode)
            route_assets(routes, config.assets, store, store_path)

        def open_session(cfg: LiveConfig, client: Any) -> LiveSession:
            return _open_session(
                cfg,
                client,
                settings,
                store,
                data_config,
                journal,
                engine_config,
                real_gate.capital if real_gate is not None else args.capital,
                clock(),
                mode=mode,
                strategy_ids=frozenset(real.config.approved_strategies) if real is not None else None,
            )

        session = open_session(config, client)
    except (ValueError, FileNotFoundError) as exc:  # configuración: hace falta una persona
        print(f"No se pudo arrancar el motor de paper: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        # Un archivo abierto por otro programa, la red, falta de memoria virtual...: se pasa solo. Con el código 2 la
        # app daba el motor por perdido y no lo volvía a lanzar hasta que alguien pulsara Arrancar.
        print(f"No se pudo arrancar el motor de paper (se reintenta): {exc}", file=sys.stderr)
        return 1

    watchdog: Watchdog | None = None
    live_bars: LiveBars | None = None

    def beat() -> None:
        if watchdog is not None:
            watchdog.beat()

    try:
        steps = 0
        interval = timedelta(minutes=config.interval_minutes)
        idle_logged = False
        retrained_on: date | None = None
        if args.bucle:
            # Si un paso se cuelga (p. ej. una descarga tras suspender el equipo), sale y el lanzador lo relanza.
            watchdog = Watchdog(watchdog_timeout(interval))
            watchdog.start()
            # Una sola conexión por clave: solo el bucle de paper. El motor real, si algún día va a la vez, usa Yahoo.
            if real is None and config.refresh_data:
                memory = engine_config.state_path.parent / "velas_directo.json" if engine_config.state_path else None
                live_bars = start_live_bars(
                    config.live_bars, data_config.sessions, os.environ.get("FINNHUB_API_KEY", ""), memory
                )
                if live_bars is not None:
                    session.use_live_bars(live_bars)
        while True:
            beat()
            now = clock()
            if real is not None and not _real_gate(real, now).open:
                # Alguien lo apagó, caducó o se alcanzó la pérdida máxima: el motor real se para. Los stops siguen
                # vivos en IBKR (GTC) protegiendo lo abierto; «parar todo» desde la app los cierra si hace falta.
                print("Dinero real apagado: el motor real se detiene.", file=sys.stderr)
                return 5
            if realtime is not None and client_factory is not None:
                beat()  # el escáner puede tardar: la descarga cuenta desde aquí
                plan = _plan_of_the_day(realtime, settings, now, session)
                beat()
                if plan is not None and set(plan.instruments) != set(config.universe):
                    try:
                        new_config = _apply_plan(config, plan, journal, now, mode)
                        route_assets(routes, new_config.assets, store, store_path, previous=config.assets)
                        _close_session(session)
                        client = client_factory()
                        previous, session = session, open_session(new_config, client)
                        session.continue_from(previous)
                        config = new_config
                        print(f"{now.isoformat(timespec='minutes')}: universo del día: {len(config.assets)} activos")
                    except (ValueError, OSError) as exc:
                        routes.set_assets(config.assets)  # las velas vuelven al reparto del universo que sigue
                        print(f"Universo del día no aplicado (sigue el anterior): {exc}", file=sys.stderr)
            if args.bucle:
                _safe_report(session, now)  # S36: informes de apertura y cierre (también con los mercados cerrados)
            daily = bool(daily_assets(config.assets))
            if (
                args.bucle
                and not session.has_commands()
                and not market_open(
                    now,
                    config.universe,
                    data_config,
                    grace=2 * interval,
                    calendar=calendar,
                    daily=daily,
                )
                and not (daily and session.wants_daily_step(now))
            ):
                if not idle_logged:
                    print(f"{now.isoformat(timespec='minutes')}: mercados cerrados, esperando", flush=True)
                    idle_logged = True
                if real is None and retrained_on != now.date():  # el real no toca el modelo
                    retrained_on = now.date()
                    beat()
                    message = auto_retrain(journal_path, journal_reader(Path(store_path)), now)
                    beat()
                    if message is not None:
                        print(f"{now.isoformat(timespec='minutes')}: {message}", flush=True)
                if real is None:  # banquillo: una vez por semana, con el diario de paper
                    _safe_bench(session, journal_path, now, beat)
                    _safe_selection(session, journal_path, now)
                _safe_warm_earnings(session, now, beat)
                _safe_record_news(session, now)
                _wait(session, opening_pause(session, clock(), interval), sleep, beat)
                continue
            idle_logged = False
            try:
                result = session.run_once(now)
            except LockedError as exc:
                print(str(exc), file=sys.stderr)
                return 3
            except ReconciliationError as exc:
                # Al arrancar: posiciones en IBKR que el libro no conoce. No se reintenta: hace falta una persona.
                print(f"Error en el paso: {exc}", file=sys.stderr)
                symbols = sorted({m.contract.symbol for m in exc.report.mismatches if m.ledger_quantity == 0})
                if symbols:
                    print(
                        "Si esas posiciones NO son del sistema (las tenías antes en la cuenta), arranca con\n"
                        f"    python3 -m engine.live --bucle --ignorar {','.join(symbols)}\n"
                        "y el sistema no las tocará ni contarán en su capital.",
                        file=sys.stderr,
                    )
                return 4
            except Exception as exc:  # ya está en el diario; en bucle se reintenta en el siguiente paso
                print(f"Error en el paso: {type(exc).__name__}: {exc}", file=sys.stderr)
                if not args.bucle:
                    return 1
            else:
                if result.fills or result.decisions or not args.bucle:
                    print(
                        f"{result.now.isoformat(timespec='minutes')}: equity {result.state.equity:,.2f} · "
                        f"{len(result.fills)} ejecuciones · {len(result.decisions)} decisiones",
                        flush=True,
                    )
            if args.bucle:
                _safe_record_news(session, now)
            steps += 1
            if args.una_vez or (args.pasos is not None and steps >= args.pasos):
                return 0
            at = clock()
            pause = opening_pause(session, at, next_step_pause(at, interval))
            _wait(session, pause, sleep, beat, *_analysis_tick(session, config, clock))
    finally:
        if watchdog is not None:
            watchdog.stop()
        if live_bars is not None:
            live_bars.close()
        _close_session(session)
        if isinstance(journal, JsonlJournal):
            journal.close()


if __name__ == "__main__":
    raise SystemExit(main())
