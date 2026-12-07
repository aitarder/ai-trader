"""Estrategia ★8 — reacción a resultados empresariales, solo con precios (horizonte SHORT).
Ficha 8 de ``docs/investigacion/I4``.

Idea (PEAD): tras una publicación de resultados el precio suele seguir moviéndose en la dirección de la reacción
durante unas semanas. La ficha original usa la sorpresa del BPA (real contra estimado); esa parte NO está
implementada porque no tenemos esos datos gratis (ver PR: propuesta de una fuente de sorpresas). Aquí la dirección
sale solo de la REACCIÓN DEL PRECIO, que sí se puede medir.

Lógica (parámetros PROVISIONALES en ``config/strategies.example.yaml``):

- Solo ``AssetClass.STOCK``; ETF, índices, cripto, etc. → FLAT.
- Las fechas de publicación salen de los eventos ``resultados`` de ``events/earnings.py`` (C10), recibidos por
  constructor como ``EventSource`` y leídos point-in-time. Cada evento solo existe unas sesiones alrededor de la
  publicación, así que, sin guardar estado, se consulta ``events(as_of=...)`` con la fecha de cada una de las últimas
  ``hold_bars`` + 3 velas y se junta lo que aparezca para este activo (la fecha va en el ``event_id``). Un evento con
  ``detected_at`` posterior a la consulta → ``LookAheadError``.
- El evento no dice si se publica antes de la apertura o después del cierre, así que la reacción se mide de forma
  conservadora: desde el cierre de la sesión ANTERIOR a la fecha de publicación (R) hasta el cierre de la sesión
  SIGUIENTE a R. Cubre los dos casos; la orden entra en la apertura posterior (una sesión más tarde que en la ficha
  si fue antes de la apertura: lado seguro).
- **Reacción (EAR)** = rentabilidad del activo menos la del ``benchmark`` (SPY) en esa ventana. El benchmark se lee
  con el ``BarReader`` y ``as_of=now``.
- **LONG** si EAR >= ``reaction_min`` y el volumen máximo de las dos sesiones >= ``volume_mult`` × la media de las
  ``volume_window`` velas previas; **SHORT** simétrico (EAR <= −``reaction_min``). Si no, FLAT.
- **Mantener** ``hold_bars`` velas desde el cierre de la ventana y salir por tiempo (FLAT). Antes de que la ventana
  termine no se vota: aún no se conoce la reacción.
- ``strength`` = 0,5 + 0,5 × clip((|EAR| − ``reaction_min``) / ``reaction_span``, 0..1). ``confidence`` = 0,5.
- Varias publicaciones en la ventana: manda la más reciente con reacción ya completa.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from statistics import fmean

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError, MarketEvent, Signal
from core.interfaces import BarReader, EventSource
from events.earnings import CATEGORY
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "earnings_v1"


def _day(bar: Bar) -> date:
    return bar.timestamp.astimezone(UTC).date()


def _release_date(event: MarketEvent) -> date | None:
    """Fecha de publicación del ``event_id`` ``resultados:<símbolo>:<AAAA-MM-DD>``; ``None`` si no se entiende."""
    try:
        return date.fromisoformat(event.event_id.rsplit(":", 1)[-1])
    except ValueError:
        return None


class EarningsStrategy(BaseStrategy):
    """Sigue la reacción del precio (y del volumen) a una publicación de resultados durante unas semanas."""

    def __init__(
        self,
        events: EventSource,
        reader: BarReader,
        benchmark: Instrument,
        params: Mapping[str, float] | None = None,
    ) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "hold_bars", "volume_window")
        require_positive(p, "reaction_min", "reaction_span", "volume_mult")
        self.events = events
        self.reader = reader
        self.benchmark = benchmark
        self.hold_bars = int(p["hold_bars"])
        self.volume_window = int(p["volume_window"])
        self.reaction_min = p["reaction_min"]
        self.reaction_span = p["reaction_span"]
        self.volume_mult = p["volume_mult"]
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="eventos",
                horizon=Horizon.SHORT,
                description="Deriva tras resultados: reacción del precio (sin sorpresa del BPA) con volumen",
                params=p,
                min_history=self.volume_window + 3,
            )
        )

    def _releases(self, instrument: Instrument, bars: Sequence[Bar]) -> list[date]:
        """Fechas de publicación vistas en los eventos de las últimas velas, de la más reciente a la más antigua."""
        found: set[date] = set()
        for bar in bars[-(self.hold_bars + 3) :]:
            for event in self.events.events(as_of=bar.available_at):
                if event.detected_at > bar.available_at:
                    raise LookAheadError(f"{self.strategy_id}: evento {event.event_id} posterior a la consulta")
                release = _release_date(event)
                if event.category == CATEGORY and instrument in event.instruments and release is not None:
                    found.add(release)
        return sorted(found, reverse=True)

    def _benchmark_closes(self, now: datetime) -> dict[date, float]:
        bench = self.reader.latest(self.benchmark, as_of=now, count=self.hold_bars + 6)
        if any(b.available_at > now for b in bench):
            raise LookAheadError(f"{self.strategy_id}: el lector devolvió velas futuras de {self.benchmark.symbol}")
        return {_day(b): b.close for b in bench}

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if instrument.asset_class is not AssetClass.STOCK:
            return self._flat(instrument, now, f"{instrument.symbol} no es una acción: sin resultados que seguir")
        releases = self._releases(instrument, bars)
        if not releases:
            return self._flat(instrument, now, "sin publicación de resultados reciente")

        bench = self._benchmark_closes(now)
        days = [_day(b) for b in bars]
        last = len(bars) - 1
        for release in releases:
            first = next((i for i, d in enumerate(days) if d >= release), None)  # sesión de la publicación
            if first is None or first < 1 or first + 1 > last:
                continue  # sin cierre previo o sin la sesión siguiente: la reacción aún no está completa
            end = first + 1
            age = last - end
            if age >= self.hold_bars:
                continue  # salida por tiempo
            if first < self.volume_window:
                continue
            pre, post = bars[first - 1], bars[end]
            if _day(pre) not in bench or _day(post) not in bench:
                return self._flat(instrument, now, f"sin velas de {self.benchmark.symbol} para medir la reacción")
            own = post.close / pre.close - 1
            market = bench[_day(post)] / bench[_day(pre)] - 1
            ear = own - market
            avg_volume = fmean(b.volume for b in bars[first - self.volume_window : first])
            volume = max(bars[first].volume, bars[end].volume)
            if avg_volume <= 0:
                return self._flat(instrument, now, f"resultados del {release}: sin volumen medio para comparar")
            note = (
                f"resultados del {release.isoformat()}: reacción {ear:+.1%} frente a {self.benchmark.symbol}, "
                f"volumen {volume / avg_volume:.1f}x la media"
            )
            if volume < self.volume_mult * avg_volume:
                return self._flat(instrument, now, f"volumen insuficiente tras {note}")
            if abs(ear) < self.reaction_min:
                return self._flat(instrument, now, f"reacción pequeña: {note}")
            direction = Direction.LONG if ear > 0 else Direction.SHORT
            strength = 0.5 + 0.5 * clip01((abs(ear) - self.reaction_min) / self.reaction_span)
            return Signal(
                strategy_id=self.strategy_id,
                instrument=instrument,
                generated_at=now,
                direction=direction,
                strength=strength,
                confidence=0.5,
                horizon=self.metadata.horizon,
                reason=f"deriva tras {note}; hace {age} velas (máx. {self.hold_bars})",
            )
        return self._flat(instrument, now, "sin reacción a resultados vigente")
