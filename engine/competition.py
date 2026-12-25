"""Competición de bots: varias versiones con dinero simulado, los mismos valores y los mismos precios (decisión #57).

Una vez al día, con la bolsa cerrada, cada perfil de ``config/paper_twin`` repasa la sesión vela a vela con el mismo
motor, el mismo ``risk/`` y los mismos costes que el paper de IBKR, y con ``SimBroker`` en vez de IBKR. No toca la
cuenta paper: ni sus órdenes, ni su riesgo, ni sus archivos, ni sus velas (baja las suyas de Yahoo).

Por qué de noche y no en directo: el resultado es el mismo, porque cada paso solo ve las velas con ``available_at``
anterior (lo vigila ``GuardedReader``) y las órdenes se llenan en la vela siguiente; y así la Surface, justa de memoria,
no lleva varios motores a la vez mientras el de verdad opera.

- **Valores**: la lista del día del motor (``realtime_universe.json``). El motor la sobrescribe cada sesión, así que
  :func:`capture_list` guarda una copia por día. Un día sin copia usa la anterior, nunca una posterior.
- **Reanudar**: ``punto.json`` guarda de una vez motor, cuenta simulada y hasta dónde llega el diario. Si se corta a
  mitad de un día, ese día se repite entero desde el punto anterior.
- **Splits**: Yahoo cambia de escala toda la historia cuando hay un split. Un salto raro se comprueba con su lista de
  splits y se aplica a la posición; lo que nadie tiene abierto se vuelve a bajar entero.
- **Dividendos**: no se cobran ni se pagan (igual para todos los perfiles; en días o semanas pesan muy poco).
- **Datos incompletos**: si falta la sesión de más del 20 % de los valores, ese día no se simula y se reintenta.

Uso: ``python -m engine.competition`` (ponerse al día) o ``--ver`` (solo la clasificación).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backtest_and_sim.sim_state import broker_to_dict, restore_broker
from core.config import load_config
from core.contracts import AssetClass, Bar, Instrument
from core.files import read_text, remove_file, utf8_output, write_text
from core.interfaces import BarReader
from core.market_calendar import NEW_YORK, UsMarketCalendar
from data.config import DataConfig, load_data_config
from data.corporate_actions import ActionKind, CorporateAction, MemoryCorporateActions
from data.ingest import build_source
from data.sources.base import DataSource
from data.store import BarStore, ParquetBackend, PointInTimeReader
from engine.backtest import PreloadedReader
from engine.competition_score import scoreboard
from engine.control import write_status
from engine.earnings_dates import CachedEarningsDates, EarningsDates
from engine.journal import JsonlJournal, instrument_from_dict
from engine.paper_twin import FRAMES, ROOT, PaperTwinError, TwinProfile, build_twin, profiles_from_dict
from engine.runner import EntryCalendar
from engine.timeframes import bar_frame

_NY = ZoneInfo(NEW_YORK)
STATE_DIR = Path("engine_state")
# Hora de Nueva York desde la que se simula: ya están todas las velas (la diaria, a las 17:00) y el motor de verdad ha
# tenido media hora para su decisión del día.
READY_AT = time(17, 30)
QUIET_UNTIL = time(8, 45)  # desde aquí no se simula: el motor prepara la apertura (09:30)
MIN_COVERAGE = 0.8  # parte mínima de los valores con velas de la sesión para darla por buena
# Historia que se baja de un valor nuevo: de sobra para las 300 velas que miran las estrategias y la media de 50 días.
HISTORY_DAYS: Mapping[str, int] = {"15m": 57, "30m": 57, "1h": 300, "1d": 900}
REFRESH_DAYS = 10
JUMP = 1.4  # salto entre dos velas seguidas a partir del cual se mira si hubo un split
BENCHMARK = Instrument("SPY", AssetClass.ETF)

SplitsOf = Callable[[str], Sequence[tuple[date, float]]]  # símbolo → (ex-date, acciones nuevas por cada antigua)


class CompetitionError(RuntimeError):
    """No se puede simular ahora (datos incompletos...). Se reintenta más tarde."""


@dataclass(frozen=True, slots=True)
class CompetitionConfig:
    """``config/paper_twin``."""

    enabled: bool
    capital: float
    store_path: Path
    profiles: tuple[TwinProfile, ...]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> CompetitionConfig:
        enabled = raw.get("enabled", False)
        if not isinstance(enabled, bool):
            raise PaperTwinError(f"paper_twin.enabled debe ser true o false, recibido {enabled!r}")
        capital = float(raw.get("capital") or 10_000.0)
        if not capital > 0:
            raise PaperTwinError("paper_twin.capital debe ser positivo")
        profiles = tuple(p for p in profiles_from_dict(raw) if p.enabled)
        return cls(enabled, capital, Path(str(raw.get("store_path") or "data_store/competicion")), profiles)

    @classmethod
    def from_config(cls) -> CompetitionConfig:
        return cls.from_dict(load_config("paper_twin"))

    @property
    def active(self) -> bool:
        return self.enabled and bool(self.profiles)


# ------------------------------------------------------------------------------------------------ lista del día


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def lists_dir(root: Path) -> Path:
    return root / "_listas"


def capture_list(record_path: Path, root: Path = ROOT) -> date | None:
    """Guarda la lista del día del motor (si la hay y es nueva). Devuelve su sesión.

    Si la lista cambia durante el día (rotación, una posición nueva) se suman los valores: todos estuvieron ese día. Si
    cambian las velas de uno (se editó ``live.yaml`` y se relanzó el motor), valen las últimas."""
    record = _read_json(record_path)
    if record is None:
        return None
    try:
        day = date.fromisoformat(str(record["session"]))
        found = {
            str(a["symbol"]): {"symbol": str(a["symbol"]), "asset_class": str(a["asset_class"]), "frame": frame}
            for a in record["assets"]
            if a.get("asset_class") in (AssetClass.STOCK.value, AssetClass.ETF.value)
            and (frame := bar_frame(str(a.get("source")))) in FRAMES
        }
    except (KeyError, TypeError, ValueError):
        return None
    if not found:
        return None
    path = lists_dir(root) / f"{day.isoformat()}.json"
    old = {a["symbol"]: a for a in (_read_json(path) or {}).get("assets", [])}
    merged = old | found
    if merged != old:
        write_text(path, json.dumps({"session": day.isoformat(), "assets": list(merged.values())}, indent=1))
    return day


def list_days(root: Path = ROOT) -> list[date]:
    """Días con lista guardada, en orden."""
    out = []
    for path in lists_dir(root).glob("*.json"):
        try:
            out.append(date.fromisoformat(path.stem))
        except ValueError:
            continue
    return sorted(out)


def day_list(day: date, root: Path = ROOT) -> dict[Instrument, str]:
    """Valores de ``day`` → velas en el paper de IBKR. Sin lista ese día, la última anterior; vacío si no hay."""
    before = [d for d in list_days(root) if d <= day]
    data = _read_json(lists_dir(root) / f"{before[-1].isoformat()}.json") if before else None
    return {
        Instrument(str(a["symbol"]), AssetClass(a["asset_class"])): str(a["frame"])
        for a in (data or {}).get("assets", [])
    }


# ------------------------------------------------------------------------------------------------ sesiones


def last_complete_session(now: datetime, calendar: UsMarketCalendar) -> date:
    """La última sesión de Nueva York de la que ya están todas las velas."""
    local = now.astimezone(_NY)
    day = local.date() if local.time() >= READY_AT else local.date() - timedelta(days=1)
    while not calendar.is_trading_day(day):
        day -= timedelta(days=1)
    return day


def pending_days(last: date | None, now: datetime, calendar: UsMarketCalendar, root: Path = ROOT) -> list[date]:
    """Sesiones terminadas que faltan por simular. La competición empieza en el primer día con lista guardada."""
    listed = list_days(root)
    if last is None and not listed:
        return []
    day = last + timedelta(days=1) if last is not None else listed[0]
    end = last_complete_session(now, calendar)
    out = []
    while day <= end:
        if calendar.is_trading_day(day):
            out.append(day)
        day += timedelta(days=1)
    return out


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """Medianoche a medianoche de ``day`` en Nueva York, en UTC."""
    start = datetime.combine(day, time(0), tzinfo=_NY)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=_NY) - timedelta(microseconds=1)
    return start.astimezone(UTC), end.astimezone(UTC)


# ------------------------------------------------------------------------------------------------ velas propias


def yahoo_splits(symbol: str) -> list[tuple[date, float]]:  # pragma: no cover - red real
    """Splits de un valor según Yahoo."""
    from data.sources.yahoo import _yfinance

    return [(at.date(), float(ratio)) for at, ratio in _yfinance().Ticker(symbol).splits.items() if ratio > 0]


class PriceBook:
    """Velas de la competición: un almacén por marco y los splits de lo que estaba guardado cuando ocurrieron."""

    def __init__(
        self,
        root: Path,
        data_config: DataConfig,
        *,
        source_factory: Callable[[str, DataConfig], DataSource] = build_source,
        splits_of: SplitsOf = yahoo_splits,
    ) -> None:
        self.root = root
        self.data_config = data_config
        self._source_factory = source_factory
        self._splits_of = splits_of
        # Sin caché: cada sesión lee una vez lo que necesita (PreloadedReader) y la Surface va justa de memoria.
        self._backends = {f: ParquetBackend(root / f"velas_{f}", cache_bars=0) for f in FRAMES}
        self.stores = {f: BarStore(backend) for f, backend in self._backends.items()}
        self._splits_path = root / "splits.json"
        # marco → símbolo → [[ex-date, ratio]]: solo de velas guardadas ANTES del split (lo bajado después ya viene
        # en la escala nueva).
        self._splits: dict[str, dict[str, list[list[Any]]]] = _read_json(self._splits_path) or {}

    def reader(self, frame: str) -> PointInTimeReader:
        return PointInTimeReader(self.stores[frame], remember=False)

    def actions(self, frames: Mapping[Instrument, str]) -> MemoryCorporateActions:
        """Splits que hay que aplicar a cada valor en el marco en que lo opera un perfil."""
        return MemoryCorporateActions(
            CorporateAction.from_ex_date(
                instrument,
                ActionKind.SPLIT,
                date.fromisoformat(day),
                float(ratio),
                sessions=self.data_config.sessions,
            )
            for instrument, frame in frames.items()
            for day, ratio in self._splits.get(frame, {}).get(instrument.symbol, [])
        )

    def refresh(self, frame: str, wanted: Collection[Instrument], held: Collection[Instrument], now: datetime) -> None:
        """Baja lo que falte de ``wanted`` en ``frame``. ``held``: con posición u orden abierta en algún perfil."""
        store = self.stores[frame]
        known = set(store.instruments())
        last = {i: at for i in wanted if i in known and (at := store.last_timestamp(i)) is not None}
        for instrument, at in list(last.items()):
            if instrument not in held and now - at > timedelta(days=REFRESH_DAYS - 2):
                self._forget(frame, instrument)  # hacía días que no estaba en la lista: entera, sin huecos
                del last[instrument]
        # Con posición abierta no se puede empezar de cero (la entrada está en la escala antigua): se rellena el hueco.
        gap = max((now - at for i, at in last.items()), default=timedelta(0))
        self._download(frame, wanted, now, refresh_days=max(REFRESH_DAYS, gap.days + 2))
        rescaled = [i for i, since in last.items() if self._new_split(frame, i, since, held)]
        for instrument in rescaled:
            self._forget(frame, instrument)
        if rescaled:  # se bajan enteras, ya en la escala nueva
            self._download(frame, rescaled, now, refresh_days=REFRESH_DAYS)

    def _download(self, frame: str, wanted: Collection[Instrument], now: datetime, *, refresh_days: int) -> None:
        from engine.live import LiveAsset, refresh_bars  # import local: engine.live importa mucho (IBKR)

        source = "yahoo" if frame == "1d" else f"yahoo:{frame}"
        notes = refresh_bars(
            [LiveAsset(i, source) for i in sorted(wanted, key=lambda i: i.symbol)],
            self.stores[frame],
            self.data_config,
            now,
            refresh_days=refresh_days,
            history_start=now - timedelta(days=HISTORY_DAYS[frame]),
            source_factory=self._source_factory,
        )
        for note in notes:
            print(f"velas de {frame}: {note}", flush=True)

    def _forget(self, frame: str, instrument: Instrument) -> None:
        remove_file(self._backends[frame]._path(instrument))
        if self._splits.get(frame, {}).pop(instrument.symbol, None) is not None:
            self._save_splits()

    def _save_splits(self) -> None:
        write_text(self._splits_path, json.dumps(self._splits, indent=1, sort_keys=True))

    def _new_split(self, frame: str, instrument: Instrument, since: datetime, held: Collection[Instrument]) -> bool:
        """¿Un split entre lo guardado (hasta ``since``) y lo recién bajado obliga a bajar la historia entera?

        Con posición abierta, no: se apunta el split y el simulador lo aplica a la posición."""
        bars = self.stores[frame]._all_bars(instrument)
        k = next((n for n, b in enumerate(bars) if b.timestamp > since), 0)
        if k == 0:
            return False
        before, after = bars[k - 1], bars[k]
        if 1 / JUMP < after.open / before.close < JUMP:
            return False
        start, end = before.timestamp.astimezone(_NY).date(), bars[-1].timestamp.astimezone(_NY).date()
        try:
            found = [(day, ratio) for day, ratio in self._splits_of(instrument.symbol) if start < day <= end]
        except Exception as exc:  # sin poder comprobarlo no se simula: un split parecería un desplome
            raise CompetitionError(f"{instrument.symbol} salta de golpe y no se sabe si hubo split: {exc}") from exc
        if not found:
            return False  # el salto es de verdad
        if instrument in held:
            kept = self._splits.setdefault(frame, {}).setdefault(instrument.symbol, [])
            # Vale desde la primera vela nueva, no desde el ex-date: si faltaban sesiones de antes del split, Yahoo ya
            # las da en la escala nueva y ese día la posición parecería haberse desplomado.
            first = max(after.timestamp.astimezone(_NY).date(), start + timedelta(days=1))
            kept += [[first.isoformat(), ratio] for _, ratio in found if [first.isoformat(), ratio] not in kept]
            self._save_splits()
        return instrument not in held


class ProfileReader:
    """Velas sin ajustar de cada valor en el marco que usa el perfil."""

    def __init__(self, book: PriceBook, frames: Mapping[Instrument, str]) -> None:
        self._readers: dict[str, PointInTimeReader] = {f: book.reader(f) for f in set(frames.values())}
        self._frames = dict(frames)

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        frame = self._frames.get(instrument)
        return [] if frame is None else self._readers[frame].latest(instrument, as_of=as_of, count=count)


# ------------------------------------------------------------------------------------------------ un perfil


@dataclass(slots=True)
class Checkpoint:
    """``punto.json``: todo lo que necesita un perfil para seguir donde lo dejó."""

    capital: float
    last_day: date | None = None
    engine: dict[str, Any] | None = None
    broker: dict[str, Any] | None = None
    journal_bytes: int = 0
    frames: dict[str, str] = field(default_factory=dict)  # velas de lo que tiene abierto: no cambian a mitad
    days: list[dict[str, Any]] = field(default_factory=list)  # {"dia", "equity"} al cierre de cada sesión

    @staticmethod
    def path(folder: Path) -> Path:
        return folder / "punto.json"

    @classmethod
    def load(cls, folder: Path, capital: float) -> Checkpoint:
        """El punto guardado; uno nuevo si no hay. Dañado, error: empezar de cero en silencio borraría la carrera."""
        path = cls.path(folder)
        if not path.exists():
            return cls(capital)
        data = json.loads(read_text(path))
        return cls(
            float(data["capital"]),
            date.fromisoformat(data["last_day"]),
            data["engine"],
            data["broker"],
            int(data["journal_bytes"]),
            dict(data["frames"]),
            list(data["days"]),
        )

    def save(self, folder: Path) -> None:
        data = {
            "capital": self.capital,
            "last_day": self.last_day.isoformat() if self.last_day else None,
            "engine": self.engine,
            "broker": self.broker,
            "journal_bytes": self.journal_bytes,
            "frames": self.frames,
            "days": self.days,
        }
        write_text(self.path(folder), json.dumps(data, ensure_ascii=False))

    def open_instruments(self) -> set[Instrument]:
        """Valores con posición u orden abierta."""
        if self.broker is None:
            return set()
        return {instrument_from_dict(h["instrument"]) for h in self.broker["holdings"]} | {
            instrument_from_dict(o["verdict"]["proposal"]["instrument"]) for o in self.broker["pending"]
        }


@dataclass(frozen=True, slots=True)
class PaperParts:
    """Lo que el paper de IBKR añade a sus decisiones y los perfiles también tienen en cuenta."""

    calendar: EntryCalendar | None = None
    earnings: EarningsDates | None = None
    ml_model: Any = None
    bench_path: Path | None = None
    strategy_state_path: Path | None = None


def profile_frames(profile: TwinProfile, point: Checkpoint, listed: Mapping[Instrument, str]) -> dict[Instrument, str]:
    """Valores del día de un perfil → sus velas: la lista y lo que tenga abierto, que no cambia de velas."""
    out = {i: profile.frame_for(i.symbol, frame) for i, frame in listed.items()}
    for instrument in point.open_instruments():
        out[instrument] = point.frames.get(instrument.symbol) or out.get(instrument, "1h")
    return dict(sorted(out.items(), key=lambda kv: kv[0].symbol))


def session_times(reader: BarReader, universe: Iterable[Instrument], start: datetime, end: datetime) -> list[datetime]:
    """Instantes de la sesión en que se conoce alguna vela nueva."""
    times: set[datetime] = set()
    for instrument in universe:
        for bar in reversed(reader.latest(instrument, as_of=end, count=60)):  # 26 velas de 15 min son un día
            if bar.available_at < start:
                break
            times.add(bar.available_at)
    return sorted(times)


def run_day(
    profile: TwinProfile,
    point: Checkpoint,
    day: date,
    listed: Mapping[Instrument, str],
    book: PriceBook,
    parts: PaperParts,
    *,
    root: Path = ROOT,
) -> Checkpoint:
    """Simula una sesión entera de un perfil y guarda el punto nuevo."""
    folder = profile.folder(root)
    folder.mkdir(parents=True, exist_ok=True)
    state_path, journal_path = folder / "engine_state.json", folder / "journal.jsonl"
    # Vuelta al último punto guardado: lo que dejara a medias un día cortado no cuenta.
    if point.engine is None:
        remove_file(state_path)
    else:
        write_text(state_path, json.dumps(point.engine))
    if journal_path.exists():
        with journal_path.open("rb+") as fh:
            fh.truncate(point.journal_bytes)

    frames = profile_frames(profile, point, listed)
    start, end = day_bounds(day)
    raw = PreloadedReader(ProfileReader(book, frames), list(frames), end)
    journal = JsonlJournal(journal_path, durable=False, frame_of=frames.get)
    try:
        twin = build_twin(
            profile,
            raw_reader=raw,
            universe=list(frames),
            data_config=book.data_config,
            journal=journal,
            root=root,
            capital=point.capital,
            ml_model=parts.ml_model,
            actions=book.actions(frames),
            calendar=parts.calendar,
            earnings=parts.earnings,
            bench_path=parts.bench_path if profile.like_paper else None,
            strategy_state_path=parts.strategy_state_path if profile.like_paper else None,
            daily=[i for i, f in frames.items() if f == "1d"],
        )
        if point.broker is not None:
            restore_broker(twin.broker, point.broker)
        result = None
        for now in session_times(raw, frames, start, end):
            result = twin.engine.step(now)
    finally:
        journal.close()
    if result is None:
        raise CompetitionError(f"{profile.name}: sin velas del {day}")
    write_status(folder / "status.json", twin.engine, result)
    new = Checkpoint(
        capital=point.capital,
        last_day=day,
        engine=json.loads(read_text(state_path)),
        broker=broker_to_dict(twin.broker),
        journal_bytes=journal_path.stat().st_size,
        days=[*point.days, {"dia": day.isoformat(), "equity": result.state.equity}],
    )
    new.frames = {i.symbol: frames[i] for i in new.open_instruments()}
    new.save(folder)
    return new


# ------------------------------------------------------------------------------------------------ la competición


def check_coverage(book: PriceBook, frame: str, wanted: Collection[Instrument], day: date) -> None:
    """Lanza si a demasiados valores les falta la sesión ``day`` en ``frame``."""
    start, end = day_bounds(day)
    reader = book.reader(frame)
    missing = []
    for instrument in wanted:
        last = reader.latest(instrument, as_of=end, count=1)
        if not last or last[-1].timestamp < start:
            missing.append(instrument.symbol)
    if wanted and len(missing) > (1 - MIN_COVERAGE) * len(wanted):
        raise CompetitionError(
            f"faltan las velas de {frame} del {day} en {len(missing)} de {len(wanted)} valores "
            f"({', '.join(sorted(missing)[:5])}...): se reintenta más tarde"
        )


def run_pending(
    config: CompetitionConfig,
    book: PriceBook,
    parts: PaperParts,
    now: datetime,
    *,
    root: Path = ROOT,
    calendar: UsMarketCalendar | None = None,
    keep_going: Callable[[], bool] = lambda: True,
) -> int:
    """Pone al día todos los perfiles, sesión a sesión. Devuelve cuántas sesiones ha simulado.

    Todos avanzan juntos, día a día. Si algo falla, cada perfil conserva los días que ya guardó y el siguiente intento
    sigue por donde se quedó."""
    calendar = calendar or UsMarketCalendar()
    points = {p.name: Checkpoint.load(p.folder(root), p.capital or config.capital) for p in config.profiles}
    todo = {p.name: pending_days(points[p.name].last_day, now, calendar, root) for p in config.profiles}
    days = sorted({d for pending in todo.values() for d in pending})
    if not days:
        return 0
    refreshed: dict[str, set[Instrument]] = {f: set() for f in FRAMES}
    done = 0
    for day in days:
        listed = day_list(day, root)
        racing = [p for p in config.profiles if day in todo[p.name]]
        wanted: dict[str, set[Instrument]] = {f: set() for f in FRAMES}
        held: dict[str, set[Instrument]] = {f: set() for f in FRAMES}
        for profile in config.profiles:
            for instrument, frame in profile_frames(profile, points[profile.name], listed).items():
                if profile in racing:
                    wanted[frame].add(instrument)
                if instrument in points[profile.name].open_instruments():
                    held[frame].add(instrument)
        for frame in FRAMES:
            extra = {BENCHMARK} if frame == "1d" else set()
            if new := (wanted[frame] | extra) - refreshed[frame]:
                book.refresh(frame, new, held[frame], now)
                refreshed[frame] |= new
            check_coverage(book, frame, wanted[frame], day)
        for profile in racing:
            if not keep_going():
                return done
            points[profile.name] = run_day(profile, points[profile.name], day, listed, book, parts, root=root)
            print(f"{day} · {profile.name}: {points[profile.name].days[-1]['equity']:,.2f}", flush=True)
        done += 1
    return done


def benchmark_closes(book: PriceBook, now: datetime) -> dict[date, float]:
    """Cierre diario del S&P 500 (SPY), para comparar con «comprar y esperar»."""
    bars = book.reader("1d").latest(BENCHMARK, as_of=now, count=400)
    return {b.timestamp.astimezone(_NY).date(): b.close for b in bars}


def paper_equity(journal_path: Path) -> dict[date, float]:
    """Último valor de la cuenta paper de IBKR en cada día de Nueva York, según el diario del motor."""
    out: dict[date, float] = {}
    if not journal_path.exists():
        return out
    with journal_path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"type": "equity"' not in line:  # se descarta sin descodificar: el diario pesa decenas de MB
                continue
            try:
                entry = json.loads(line)
                out[datetime.fromisoformat(entry["at"]).astimezone(_NY).date()] = float(entry["equity"])
            except (ValueError, KeyError, TypeError):
                continue
    return out


def write_scoreboard(
    config: CompetitionConfig, book: PriceBook, now: datetime, *, root: Path = ROOT, journal_path: Path
) -> dict[str, Any]:
    """Calcula y guarda ``clasificacion.json``, lo único que lee la app."""
    entries = [(p, Checkpoint.load(p.folder(root), p.capital or config.capital)) for p in config.profiles]
    data = scoreboard(
        [(p, point.capital, point.days, point.broker) for p, point in entries],
        now=now,
        benchmark=benchmark_closes(book, now),
        paper=paper_equity(journal_path),
    )
    write_text(root / "clasificacion.json", json.dumps(data, ensure_ascii=False, indent=1))
    return data


def paper_parts(universe: Sequence[Instrument], now: datetime) -> PaperParts:
    """Calendario, días de resultados, ML, banquillo y pesos con los que decide el paper de IBKR."""
    from engine.live import LiveConfig, _bench_path, _load_ml_model, _selection_path
    from events.live.calendar import EventCalendar, macro_events
    from events.live.settings import load_live_settings

    settings = load_live_settings()
    calendar = None
    if LiveConfig.from_config().pro.calendar:
        calendar = EventCalendar(macro_events(settings.calendar.macro_events), settings.calendar)
    earnings = CachedEarningsDates()
    earnings.warm([i.symbol for i in universe if i.asset_class is AssetClass.STOCK], now)
    return PaperParts(calendar, earnings, _load_ml_model(), _bench_path(), _selection_path())


def market_closed(now: datetime, calendar: UsMarketCalendar) -> bool:
    """¿Se puede trabajar sin estorbar al motor? Desde que están todas las velas hasta poco antes de la apertura."""
    local = now.astimezone(_NY)
    return not (calendar.is_trading_day(local.date()) and QUIET_UNTIL <= local.time() < READY_AT)


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m engine.competition", description="Competición de bots simulados")
    parser.add_argument("--ver", action="store_true", help="enseña la última clasificación y no simula nada")
    args = parser.parse_args(argv)
    if args.ver:
        saved = _read_json(ROOT / "clasificacion.json")
        print(saved["texto"] if saved else "Todavía no hay clasificación.")
        for row in (saved or {}).get("perfiles", []):
            print(f"{row['nombre']:<24} {row['rentabilidad']:+8.2%}  {row['operaciones']} operaciones cerradas")
        return 0
    from engine.live import LiveConfig, LockedError, process_lock

    config = CompetitionConfig.from_config()
    if not config.active:
        print("Competición apagada (config/paper_twin: enabled y algún perfil encendido).")
        return 0
    from engine.runner import EngineConfig

    calendar = UsMarketCalendar()
    now = datetime.now(UTC)
    capture_list(LiveConfig.from_config().realtime.record_path)
    journal_path = EngineConfig.from_config().journal_path or STATE_DIR / "journal.jsonl"
    book = PriceBook(config.store_path, load_data_config())
    try:
        with process_lock(ROOT / "competicion.lock", now):
            parts = paper_parts(list(day_list(now.astimezone(_NY).date())), now)
            days = run_pending(
                config,
                book,
                parts,
                now,
                calendar=calendar,
                keep_going=lambda: market_closed(datetime.now(UTC), calendar),
            )
            data = write_scoreboard(config, book, now, journal_path=journal_path)
    except LockedError:
        print("Ya hay otra competición en marcha.", file=sys.stderr)
        return 3
    except CompetitionError as exc:
        print(f"Competición aplazada: {exc}", file=sys.stderr)
        return 1
    print(f"{days} sesiones simuladas. {data['texto']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
