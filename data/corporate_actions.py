"""Acciones corporativas (splits, contra-splits y dividendos) y su ajuste **point-in-time**.

Por qué hace falta: los precios se guardan SIN ajustar (``data/store.py``). Un split 4×1 hace que el cierre pase de
400 a 100 de un día para otro: una estrategia lo vería como un desplome del 75 %. Ajustar consiste en reescalar las
velas ANTERIORES al ex-date para que la serie sea continua.

Método ("back-adjustment", el estándar de CRSP y de los proveedores):

- Split de ratio ``r`` (acciones nuevas por cada antigua: 2 = 2×1, 0,1 = contra-split 1×10) con ex-date ``t``:
  los precios de las velas con cierre anterior a ``t`` se dividen por ``r`` y su volumen se multiplica por ``r``.
- Dividendo de ``D`` por acción con ex-date ``t``: los precios de las velas anteriores a ``t`` se multiplican por
  ``1 - D / C``, donde ``C`` es el cierre SIN ajustar de la última vela anterior a ``t``. Así los retornos ajustados
  son retornos totales (con el dividendo reinvertido). El volumen no cambia.
- La última vela conocida sale con su precio real. Única excepción: si ya pasó un ex-date y aún no se conoce
  ninguna vela posterior (p. ej. la mañana del ex-date), toda la serie va ya en las unidades nuevas; es lo
  correcto, porque el precio que cotiza en ese momento ya es el nuevo.
- El dividendo da el retorno ajustado ``P_ex / (P_prev - D) - 1`` (convención de CRSP/Yahoo), casi igual al
  retorno total ``(P_ex + D) / P_prev - 1`` y calculable ya en el ex-date sin esperar a su cierre.

**Point-in-time** (la clave de este módulo): el ajuste depende del "ahora" (``as_of``). Una acción solo se aplica si
en ``as_of`` ya se conocía (``available_at <= as_of``) Y ya había ocurrido (``effective_at <= as_of``). Un split
anunciado para la semana que viene no se aplica todavía: el precio real aún no ha cambiado. Por eso el precio
ajustado de una vela antigua puede ser distinto según desde qué fecha se mire, y eso es justo lo correcto: cada
día del backtest ve la serie que habría visto ese día, nunca la ajustada con información del futuro.

Límites conocidos (léelos):

- El importe del dividendo va en la moneda del activo y en acciones de ANTES del ex-date (sin ajustar por splits
  posteriores). Yahoo da los dividendos ya ajustados por splits posteriores: hay que deshacerlo antes de cargarlos.
- No se modelan retenciones fiscales, spin-offs, derechos de suscripción ni cambios de símbolo.
- Cripto, forex, futuros e índices no tienen acciones corporativas aquí: solo acciones (STOCK) y ETF.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from core.contracts import AssetClass, Bar, Instrument, LookAheadError
from data.sessions import SessionCalendar

#: Tipos de activo que pueden tener acciones corporativas.
ADJUSTABLE_CLASSES: frozenset[AssetClass] = frozenset({AssetClass.STOCK, AssetClass.ETF})


class CorporateActionError(ValueError):
    """Dato de acción corporativa imposible (p. ej. dividendo mayor o igual que el precio)."""


class ActionKind(StrEnum):
    """Tipo de acción corporativa."""

    SPLIT = "split"  # incluye contra-splits (ratio < 1)
    DIVIDEND = "dividend"  # en efectivo


def _require_utc(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} debe llevar zona horaria (UTC)")


@dataclass(frozen=True, slots=True)
class CorporateAction:
    """Un split o un dividendo de un instrumento.

    - ``effective_at``: primer instante en que el precio cotiza ya "ex" (normalmente la medianoche del ex-date en
      la zona del mercado; ver ``from_ex_date``). Las velas con cierre ANTERIOR a este instante se ajustan.
    - ``available_at``: cuándo lo supimos. Puede ser antes (anuncio) o después (proveedor que avisa tarde).
    - ``value``: SPLIT → acciones nuevas por cada antigua (2 = 2×1; 0,1 = contra-split 1×10).
      DIVIDEND → efectivo por acción, en la moneda del instrumento y en acciones de antes del ex-date.
    """

    instrument: Instrument
    kind: ActionKind
    effective_at: datetime
    available_at: datetime
    value: float

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ActionKind):  # "split" (str) se trataría en silencio como un dividendo
            raise TypeError(f"kind debe ser ActionKind, recibido {type(self.kind).__name__}")
        _require_utc("effective_at", self.effective_at)
        _require_utc("available_at", self.available_at)
        if self.instrument.asset_class not in ADJUSTABLE_CLASSES:
            raise ValueError(
                f"{self.instrument.symbol}: {self.instrument.asset_class.value} no tiene acciones corporativas "
                "(solo acciones y ETF)"
            )
        if isinstance(self.value, bool) or not isinstance(self.value, int | float):
            raise TypeError("value debe ser un número")
        if not math.isfinite(self.value) or self.value <= 0:
            raise ValueError(f"value debe ser positivo y finito, recibido {self.value}")
        if self.kind is ActionKind.SPLIT and self.value == 1:
            raise ValueError("un split de ratio 1 no cambia nada: seguramente es un error del dato")

    @property
    def applicable_at(self) -> datetime:
        """Primer instante en que se aplica: ya ocurrió Y ya se sabía (máximo de las dos fechas)."""
        return max(self.effective_at, self.available_at)

    def is_applicable(self, as_of: datetime) -> bool:
        """True si en ``as_of`` la acción ya había ocurrido y ya se conocía."""
        return self.applicable_at <= as_of

    @classmethod
    def from_ex_date(
        cls,
        instrument: Instrument,
        kind: ActionKind,
        ex_date: date,
        value: float,
        *,
        sessions: SessionCalendar,
        available_at: datetime | None = None,
    ) -> CorporateAction:
        """Crea la acción a partir del ex-date (fecha del mercado), como lo publican los proveedores.

        ``effective_at`` = medianoche del ex-date en la zona horaria del mercado del instrumento, pasada a UTC:
        siempre después del cierre de la sesión anterior y antes del cierre de la sesión del ex-date.
        Sin ``available_at`` (lo normal en datos históricos, donde no sabemos cuándo se anunció) se usa
        ``effective_at``: lo más tarde que pudimos saberlo sin dejar de aplicarlo el mismo día (lado seguro).
        """
        if isinstance(ex_date, datetime):  # datetime es subclase de date: evitar ambigüedad de zona horaria
            raise TypeError("ex_date debe ser una fecha (date), no un datetime")
        zone = ZoneInfo(sessions.close_for(instrument).timezone)
        effective_at = datetime.combine(ex_date, time(0), tzinfo=zone).astimezone(UTC)
        return cls(
            instrument=instrument,
            kind=kind,
            effective_at=effective_at,
            available_at=effective_at if available_at is None else available_at,
            value=value,
        )


class CorporateActionSource(Protocol):
    """Fuente de acciones corporativas.

    ``actions`` devuelve las acciones del instrumento CONOCIDAS en ``as_of`` (``available_at <= as_of``), incluidas
    las anunciadas que aún no han ocurrido, ordenadas por ``effective_at``. Nunca devuelve algo con
    ``available_at > as_of`` (el lector lo comprueba y da ``LookAheadError``).
    """

    def actions(self, instrument: Instrument, *, as_of: datetime) -> list[CorporateAction]: ...


class MemoryCorporateActions:
    """Fuente en memoria (tests, backtests con datos cargados a mano y motor S5 hasta que I2 proponga una real).

    Igual que el almacén de velas: añadir la misma acción dos veces no hace nada; añadir otra con el mismo
    instrumento, tipo y ``effective_at`` pero distinto valor o fecha de conocimiento da error (aplicarla dos veces
    estropearía todos los precios).
    """

    def __init__(self, actions: Iterable[CorporateAction] = ()) -> None:
        self._by_instrument: dict[Instrument, dict[tuple[ActionKind, datetime], CorporateAction]] = {}
        self.add(actions)

    def add(self, actions: Iterable[CorporateAction]) -> None:
        """Añade acciones validándolas todas antes de guardar ninguna."""
        pending = list(actions)
        staged: dict[Instrument, dict[tuple[ActionKind, datetime], CorporateAction]] = {
            k: dict(v) for k, v in self._by_instrument.items()
        }
        for action in pending:
            if not isinstance(action, CorporateAction):
                raise TypeError(f"se esperaba CorporateAction, recibido {type(action).__name__}")
            bucket = staged.setdefault(action.instrument, {})
            key = (action.kind, action.effective_at)
            old = bucket.get(key)
            if old is not None and old != action:
                raise ValueError(
                    f"{action.instrument.symbol}: ya hay un {action.kind.value} con efecto "
                    f"{action.effective_at.isoformat()} distinto ({old.value} frente a {action.value}); si son dos "
                    "dividendos del mismo día (ordinario + extraordinario), súmalos en uno"
                )
            bucket[key] = action
        self._by_instrument = staged

    def actions(self, instrument: Instrument, *, as_of: datetime) -> list[CorporateAction]:
        _require_utc("as_of", as_of)
        known = [a for a in self._by_instrument.get(instrument, {}).values() if a.available_at <= as_of]
        return sorted(known, key=lambda a: (a.effective_at, a.kind.value))


def applicable_actions(
    source: CorporateActionSource, instrument: Instrument, *, as_of: datetime
) -> list[CorporateAction]:
    """Acciones que en ``as_of`` ya ocurrieron y ya se conocían, comprobando que la fuente no mira al futuro."""
    _require_utc("as_of", as_of)
    out: list[CorporateAction] = []
    for action in source.actions(instrument, as_of=as_of):
        if action.available_at > as_of:
            raise LookAheadError(
                f"la fuente de acciones corporativas devolvió una acción de {instrument.symbol} conocida en "
                f"{action.available_at.isoformat()} pidiendo as_of={as_of.isoformat()}"
            )
        if action.instrument != instrument:
            raise ValueError(
                f"la fuente devolvió una acción de {action.instrument.symbol} pidiendo {instrument.symbol}"
            )
        if action.effective_at <= as_of:
            out.append(action)
    return sorted(out, key=lambda a: (a.effective_at, a.kind.value))


def newly_applicable(
    source: CorporateActionSource, instrument: Instrument, *, after: datetime | None, as_of: datetime
) -> list[CorporateAction]:
    """Acciones que pasan a aplicarse en ``(after, as_of]`` (``after=None`` = desde siempre).

    Pensado para el motor/broker: si en cada paso se piden las del intervalo desde el paso anterior, cada acción se
    devuelve exactamente UNA vez, aunque el proveedor la publique después del ex-date. Ordenadas por el instante en
    que pasan a aplicarse.
    """
    if after is not None:
        _require_utc("after", after)
        if after > as_of:
            raise ValueError("after no puede ser posterior a as_of")
    found = [a for a in applicable_actions(source, instrument, as_of=as_of) if after is None or a.applicable_at > after]
    return sorted(found, key=lambda a: (a.applicable_at, a.effective_at, a.kind.value))


@dataclass(frozen=True, slots=True)
class AdjustmentFactors:
    """Factores de una vela: precio ajustado = precio × ``price``; volumen ajustado = volumen × ``volume``."""

    price: float
    volume: float


def adjustment_factors(bars: Sequence[Bar], actions: Sequence[CorporateAction]) -> list[AdjustmentFactors]:
    """Factor de cada vela de ``bars`` (ordenadas por cierre, sin ajustar) para las ``actions`` dadas.

    Las acciones deben ser ya las aplicables (ver ``applicable_actions``). El dividendo usa el cierre sin ajustar
    de la última vela de ``bars`` anterior a su ``effective_at``, pasado a las acciones de justo antes del ex-date
    si entre esa vela y el ex-date hubo un split (velas con huecos o publicadas tarde); si no hay ninguna vela
    anterior, la acción no afecta a ninguna vela de ``bars`` y se ignora. Por eso ajustar una ventana final de la
    historia da lo mismo que ajustar la historia entera y quedarse con esa ventana.
    """
    for prev, cur in zip(bars, bars[1:], strict=False):
        if cur.timestamp <= prev.timestamp:
            raise ValueError("las velas deben venir ordenadas por cierre y sin repetir")
    price = [1.0] * len(bars)
    volume = [1.0] * len(bars)
    timestamps = [b.timestamp for b in bars]
    for action in actions:
        if bars and action.instrument != bars[0].instrument:
            raise ValueError(f"acción de {action.instrument.symbol} para velas de {bars[0].instrument.symbol}")
        # nº de velas con cierre anterior a effective_at (las que se ajustan): bisect a mano por claridad.
        n = _count_before(timestamps, action.effective_at)
        if n == 0:
            continue
        if action.kind is ActionKind.SPLIT:
            price_mult, volume_mult = 1.0 / action.value, action.value
        else:
            ref_close = bars[n - 1].close
            for other in actions:  # splits entre la vela de referencia y el ex-date: el dividendo va en acciones
                if (  # posteriores a ellos (uno con el mismo ex-date no: el dividendo va en acciones de antes)
                    other.kind is ActionKind.SPLIT and bars[n - 1].timestamp < other.effective_at < action.effective_at
                ):
                    ref_close /= other.value
            ratio = 1.0 - action.value / ref_close
            if ratio <= 0:
                raise CorporateActionError(
                    f"{action.instrument.symbol}: dividendo {action.value} >= cierre previo {ref_close} "
                    f"(ex-date {action.effective_at.isoformat()}); dato imposible"
                )
            price_mult, volume_mult = ratio, 1.0
        for i in range(n):
            price[i] *= price_mult
            volume[i] *= volume_mult
    return [AdjustmentFactors(p, v) for p, v in zip(price, volume, strict=True)]


def _count_before(timestamps: Sequence[datetime], instant: datetime) -> int:
    lo, hi = 0, len(timestamps)
    while lo < hi:
        mid = (lo + hi) // 2
        if timestamps[mid] < instant:
            lo = mid + 1
        else:
            hi = mid
    return lo


def adjust_bars(bars: Sequence[Bar], actions: Sequence[CorporateAction]) -> list[Bar]:
    """Devuelve las velas ajustadas (nuevos ``Bar``; ``timestamp`` y ``available_at`` no cambian).

    Las velas sin ninguna acción posterior se devuelven tal cual (el mismo objeto).
    """
    factors = adjustment_factors(bars, actions)
    out: list[Bar] = []
    for bar, f in zip(bars, factors, strict=True):
        if f.price == 1.0 and f.volume == 1.0:
            out.append(bar)
            continue
        # Multiplicar por un factor positivo conserva el orden (también en coma flotante), así que low <= open,
        # close <= high se sigue cumpliendo; si no, Bar lo detecta y lanza error.
        out.append(
            Bar(
                instrument=bar.instrument,
                timestamp=bar.timestamp,
                available_at=bar.available_at,
                open=bar.open * f.price,
                high=bar.high * f.price,
                low=bar.low * f.price,
                close=bar.close * f.price,
                volume=bar.volume * f.volume,
            )
        )
    return out


class BarWindowReader(Protocol):
    """Cualquier lector con ``latest`` (cumple ``core.interfaces.BarReader``)."""

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]: ...


class AdjustedReader:
    """Envuelve un lector SIN ajustar y devuelve las velas ajustadas point-in-time. Cumple ``BarReader``.

    Útil cuando el lector de abajo no es ``PointInTimeReader`` (p. ej. un lector precargado del motor para ir
    rápido). Correcto porque ``latest`` devuelve una ventana final de lo conocido y el ajuste de una ventana final
    coincide con el de la historia entera (ver ``adjustment_factors``). El lector de abajo DEBE estar sin ajustar.
    """

    def __init__(self, inner: BarWindowReader, actions: CorporateActionSource) -> None:
        if getattr(inner, "adjusted", False) is True:
            raise ValueError("el lector de abajo ya está ajustado: se ajustaría dos veces")
        self._inner = inner
        self._actions = actions

    @property
    def adjusted(self) -> bool:
        """Siempre True: este lector devuelve precios ajustados."""
        return True

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        bars = self._inner.latest(instrument, as_of=as_of, count=count)
        if instrument.asset_class not in ADJUSTABLE_CLASSES:
            return bars
        return adjust_bars(bars, applicable_actions(self._actions, instrument, as_of=as_of))


CSV_COLUMNS = ("symbol", "ex_date", "kind", "value")


def load_actions_csv(
    path: Path, instruments: Iterable[Instrument], *, sessions: SessionCalendar
) -> MemoryCorporateActions:
    """Lee acciones corporativas de un CSV y devuelve una fuente en memoria.

    Columnas: ``symbol``, ``ex_date`` (AAAA-MM-DD, fecha del mercado), ``kind`` (``split`` o ``dividend``),
    ``value`` (ratio del split o efectivo por acción, en acciones de antes del ex-date) y, opcional,
    ``available_at`` (fecha y hora ISO con zona horaria; vacía = el propio ex-date, ver ``from_ex_date``).
    El símbolo se busca en ``instruments`` (p. ej. los del almacén): si no está, o está dos veces (mismo
    símbolo en dos mercados), da error en vez de adivinar.
    """
    by_symbol: dict[str, list[Instrument]] = {}
    for instrument in instruments:
        by_symbol.setdefault(instrument.symbol, []).append(instrument)
    actions: list[CorporateAction] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:  # -sig: CSV guardados con Excel (BOM)
        reader = csv.DictReader(fh)
        missing = [c for c in CSV_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path}: faltan columnas {missing} (hacen falta {list(CSV_COLUMNS)})")
        for line, row in enumerate(reader, start=2):
            where = f"{path}:{line}"
            symbol = (row["symbol"] or "").strip()
            found = by_symbol.get(symbol, [])
            if len(found) != 1:
                problem = "no está en el almacén" if not found else "está en varios mercados"
                raise ValueError(f"{where}: el símbolo {symbol!r} {problem}")
            try:
                kind = ActionKind((row["kind"] or "").strip().lower())
                ex_day = date.fromisoformat((row["ex_date"] or "").strip())
                value = float((row["value"] or "").strip())
                raw_available = (row.get("available_at") or "").strip()
                available = datetime.fromisoformat(raw_available) if raw_available else None
                actions.append(
                    CorporateAction.from_ex_date(
                        found[0], kind, ex_day, value, sessions=sessions, available_at=available
                    )
                )
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{where}: {exc}") from exc
    return MemoryCorporateActions(actions)
