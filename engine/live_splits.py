"""Splits en vivo: notarlos en las velas de Yahoo, corregir lo guardado y contárselo al motor (decisión #31).

El almacén guarda lo que se vio en su día y no lo cambia. Yahoo, en cambio, reescala TODO su pasado en cuanto un valor
hace un split: las velas nuevas llegarían a 100 detrás de otras guardadas a 400, y el ATR, la volatilidad y las
tendencias verían un desplome del 75 % hasta que saliera de su ventana (con velas de 1 día, más de un año).

Cómo se nota, sin pedir nada de más: cada descarga repite los últimos días, así que se comparan sus cierres con los
guardados (``SplitCheckedSource``). Si los más antiguos difieren todos en el mismo factor, es un split; se confirma con
IBKR (que ya lo aplicó a una posición) o con la lista de splits de Yahoo, y se reescalan las velas guardadas. Sin
confirmar no se toca nada y ese valor no se actualiza: mezclar dos escalas es peor que no tener la última vela.

``LiveSplits`` recuerda los splits vistos (``engine_state/splits.json``) y los suma a los del CSV de acciones
corporativas, que sigue valiendo. Los precios solo se ajustan una vez: los del CSV al leer (``for_reader``), los vistos
aquí en el propio almacén.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

from core.contracts import Bar, Instrument
from core.files import read_text, write_text
from data.corporate_actions import (
    ADJUSTABLE_CLASSES,
    ActionKind,
    CorporateAction,
    CorporateActionSource,
)
from data.models import DataSourceUnavailableError, RawBar
from data.sources.base import DataSource
from data.store import BarStore
from engine.journal import instrument_from_dict, instrument_to_dict, parse_dt

log = logging.getLogger(__name__)

SAME_SPLIT = timedelta(days=5)  # IBKR, Yahoo y el CSV hablan del mismo split si se llevan menos
OVERLAP = timedelta(days=7)  # velas guardadas que se vuelven a pedir siempre, para poder compararlas
MIN_PAIRS = 3
SAME_FACTOR = 0.01
MIN_CHANGE = 0.03
JUMP = 1.4  # un precio así de lejos del anterior es casi siempre un split: se mira antes de usarlo


def same_ratio(a: float, b: float, tolerance: float = 0.02) -> bool:
    return a > 0 and b > 0 and abs(math.log(a / b)) <= tolerance


def is_jump(price: float, last: float) -> bool:
    return price > 0 and last > 0 and abs(math.log(price / last)) >= math.log(JUMP)


@dataclass(frozen=True, slots=True)
class _Seen:
    instrument: Instrument
    ratio: float
    at: datetime


class LiveSplits:
    """Splits del CSV (``base``) más los vistos en vivo. Cumple ``CorporateActionSource`` y ``LearnsSplits``.

    Segura entre hilos (las velas se bajan en paralelo)."""

    def __init__(self, base: CorporateActionSource, path: Path | None = None) -> None:
        self._base = base
        self._path = path
        self._lock = threading.RLock()
        self._seen: list[_Seen] = []
        self._behind: dict[Instrument, _Seen] = {}  # IBKR ya lo aplicó y las velas guardadas siguen como antes
        self._load()

    # --- para el motor ---------------------------------------------------------------------------------------------

    def actions(self, instrument: Instrument, *, as_of: datetime) -> list[CorporateAction]:
        base = self._base.actions(instrument, as_of=as_of)
        with self._lock:
            seen = [s for s in self._seen if s.instrument == instrument and s.at <= as_of]
        extra = [
            CorporateAction(instrument, ActionKind.SPLIT, s.at, s.at, s.ratio)
            for s in seen
            if not any(_matches(a, s) for a in base)
        ]
        return sorted([*base, *extra], key=lambda a: (a.effective_at, a.kind.value))

    def for_reader(self) -> CorporateActionSource:
        """Los que hay que aplicar al leer velas: los del CSV, menos los que ya se corrigieron en el almacén."""
        return _ReaderActions(self)

    def on_broker_split(self, instrument: Instrument, ratio: float, now: datetime) -> None:
        """IBKR ha aplicado un split a una posición. Si las velas aún no lo reflejan, ese activo espera a que lo hagan:
        con el precio medio nuevo y los cierres de antes, todo parecería haberse multiplicado."""
        if instrument.asset_class not in ADJUSTABLE_CLASSES or self._known(instrument, ratio, now):
            return
        with self._lock:
            seen = _Seen(instrument, ratio, now)
            self._seen.append(seen)
            self._behind[instrument] = seen
            self._save()

    def data_behind(self, instrument: Instrument, now: datetime) -> bool:
        with self._lock:
            waiting = self._behind.get(instrument)
            return waiting is not None and now - waiting.at <= SAME_SPLIT

    # --- para las velas --------------------------------------------------------------------------------------------

    def expected(self, instrument: Instrument, now: datetime) -> float | None:
        """Ratio que ya aplicó IBKR y aún falta en las velas."""
        with self._lock:
            return self._behind[instrument].ratio if self.data_behind(instrument, now) else None

    def in_csv(self, instrument: Instrument, ratio: float, now: datetime) -> bool:
        """Está en el CSV (y no se corrigió ya en el almacén): se ajusta al leer, las velas guardadas no se tocan."""
        found = _Seen(instrument, ratio, now)
        return any(_matches(a, found) for a in self.for_reader().actions(instrument, as_of=now))

    def undone(self, instrument: Instrument, ratio: float, now: datetime) -> bool:
        """¿``ratio`` es justo el contrario de uno recién visto? Yahoo da a ratos aún los precios de antes."""
        with self._lock:
            return any(
                s.instrument == instrument and now - s.at <= SAME_SPLIT and same_ratio(1 / s.ratio, ratio)
                for s in self._seen
            )

    def corrected(self, instrument: Instrument, ratio: float, now: datetime, *, news: bool = True) -> None:
        """Las velas guardadas de ``instrument`` ya están en los precios de después del split. ``news=False``: es de
        hace días (un valor que vuelve a la lista); si había posición, IBKR ya la ajustó: nada que esperar."""
        with self._lock:
            self._behind.pop(instrument, None)
            if news and not self._known(instrument, ratio, now):
                self._seen.append(_Seen(instrument, ratio, now))
            self._save()

    # --- interno ---------------------------------------------------------------------------------------------------

    def _known(self, instrument: Instrument, ratio: float, now: datetime) -> bool:
        found = _Seen(instrument, ratio, now)
        with self._lock:
            if any(s.instrument == instrument and _same(s, found) for s in self._seen):
                return True
        return any(_matches(a, found) for a in self._base.actions(instrument, as_of=now))

    def _save(self) -> None:
        if self._path is None:
            return
        rows = [_row(s) | {"faltan_velas": self._behind.get(s.instrument) == s} for s in self._seen]
        try:
            write_text(self._path, json.dumps(rows, ensure_ascii=False, indent=2))
        except OSError as exc:
            log.warning("splits sin guardar en %s: %s", self._path, exc)

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            for row in json.loads(read_text(self._path)):
                seen = _Seen(instrument_from_dict(row["instrument"]), float(row["ratio"]), parse_dt(row["at"]))
                self._seen.append(seen)
                if row.get("faltan_velas"):
                    self._behind[seen.instrument] = seen
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("%s dañado (%s): los splits se vuelven a mirar en las velas", self._path, exc)


class _ReaderActions:
    def __init__(self, splits: LiveSplits) -> None:
        self._splits = splits

    def actions(self, instrument: Instrument, *, as_of: datetime) -> list[CorporateAction]:
        with self._splits._lock:
            seen = [s for s in self._splits._seen if s.instrument == instrument]
        return [a for a in self._splits._base.actions(instrument, as_of=as_of) if not any(_matches(a, s) for s in seen)]


def _same(a: _Seen, b: _Seen) -> bool:
    return abs(a.at - b.at) <= SAME_SPLIT and same_ratio(a.ratio, b.ratio)


def _matches(action: CorporateAction, seen: _Seen) -> bool:
    return (
        action.kind is ActionKind.SPLIT
        and abs(action.effective_at - seen.at) <= SAME_SPLIT
        and same_ratio(action.value, seen.ratio)
    )


def _row(seen: _Seen) -> dict[str, Any]:
    return {"instrument": instrument_to_dict(seen.instrument), "ratio": seen.ratio, "at": seen.at.isoformat()}


@dataclass(frozen=True, slots=True)
class Rescale:
    """Factor entre lo guardado y lo bajado, y desde qué vela deja de haberlo (``None``: en ninguna)."""

    ratio: float
    last_old: datetime
    first_new: datetime | None


def compare(stored: Sequence[Bar], fetched: Sequence[RawBar]) -> Rescale | None:
    """El split que explica la diferencia entre las velas guardadas y las recién bajadas, o ``None`` si no hay."""
    closes = {b.timestamp: b.close for b in stored}
    pairs = sorted(
        (b.timestamp, closes[b.timestamp] / b.close) for b in fetched if b.timestamp in closes and b.close > 0
    )
    if len(pairs) < MIN_PAIRS:
        return None
    ratio = median(r for _, r in pairs[:MIN_PAIRS])
    if abs(ratio - 1) <= MIN_CHANGE:
        return None
    old = 0
    while old < len(pairs) and same_ratio(pairs[old][1], ratio, SAME_FACTOR):
        old += 1
    if old < MIN_PAIRS or not all(same_ratio(r, 1.0, SAME_FACTOR) for _, r in pairs[old:]):
        return None
    return Rescale(ratio, pairs[old - 1][0], pairs[old][0] if old < len(pairs) else None)


class SplitCheckedSource:
    """Una fuente de velas que, antes de entregar lo bajado, comprueba si va en otra escala que lo guardado."""

    def __init__(self, source: DataSource, splits: LiveSplits, store: BarStore, now: datetime) -> None:
        self.name = source.name
        self._source, self._splits, self._store, self._now = source, splits, store, now

    def __getattr__(self, name: str) -> Any:  # session_timeframe, dropped_off_session...
        return getattr(self._source, name)

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        bars = list(self._source.fetch(instrument, start, end))
        if instrument.asset_class in ADJUSTABLE_CLASSES:
            self._check(instrument, bars)
        return bars

    def _check(self, instrument: Instrument, bars: Sequence[RawBar]) -> None:
        stored = self._store._all_bars(instrument)  # mantenimiento
        if not stored:
            return
        found = compare(stored, bars)
        if found is None:
            self._check_newest(instrument, stored, bars)
            return
        ratio, now = found.ratio, self._now
        if self._splits.undone(instrument, ratio, now):
            raise DataSourceUnavailableError("Yahoo da a ratos los precios de antes del split; se espera")
        if self._splits.in_csv(instrument, ratio, now):
            return
        expected, news = self._splits.expected(instrument, now), True
        if expected is not None and same_ratio(expected, ratio):
            ratio = expected
        elif not hasattr(self._source, "splits"):
            return  # una fuente que no da los splits no puede confirmarlo: como siempre, se queda lo guardado
        else:
            announced = self._announced(instrument, found.last_old)
            match = next(((day, r) for day, r in announced if same_ratio(r, ratio)), None)
            if match is None:
                raise DataSourceUnavailableError(
                    f"Yahoo ha cambiado los precios ya guardados (x{1 / ratio:.4g}) sin decir que sea un split"
                )
            news, ratio = now.date() - match[0] <= SAME_SPLIT, match[1]
        changed = self._store.rescale(instrument, ratio, before=found.first_new)
        self._splits.corrected(instrument, ratio, now, news=news)
        log.warning("%s: split x%g; %d velas guardadas pasan a los precios nuevos", instrument.symbol, ratio, changed)

    def _check_newest(self, instrument: Instrument, stored: Sequence[Bar], bars: Sequence[RawBar]) -> None:
        """El día del split Yahoo puede tardar en reescalar el pasado: la vela de hoy llega ya con el precio nuevo y las
        anteriores no. Guardarla sería ver un desplome que no existe."""
        last = stored[-1]
        newer = min((b for b in bars if b.timestamp > last.timestamp), key=lambda b: b.timestamp, default=None)
        if newer is None or not is_jump(newer.close, last.close):
            return
        now = self._now
        for day, ratio in self._announced(instrument, last.timestamp):
            if day <= now.date() and same_ratio(last.close / newer.close, ratio, math.log(JUMP)):
                if self._splits.in_csv(instrument, ratio, now):
                    return
                raise DataSourceUnavailableError(f"split x{ratio:g}: Yahoo aún no ha reescalado las velas de antes")

    def _announced(self, instrument: Instrument, since: datetime) -> list[tuple[date, float]]:
        """Splits que Yahoo da desde ``since``. Una fuente que no los da no puede confirmar nada."""
        listing = getattr(self._source, "splits", None)
        return list(listing(instrument, since)) if callable(listing) else []
