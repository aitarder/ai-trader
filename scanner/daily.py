"""Escáner diario (bloque C25): filtra por liquidez, puntúa por oportunidad y elige ~N activos.

Flujo: ``SymbolSource`` (qué mirar: escáner de IBKR o lista amplia de la config) -> ``CandidateSource`` (datos del día
ANTERIOR de cada símbolo) -> filtro de liquidez -> puntuación por percentiles -> top ``cap``. Se guarda el resultado y
el porqué en ``engine_state/scanner.json`` (y una línea por escaneo en ``scanner_log.jsonl``).

Puntuación (0-1): suma ponderada de cuatro factores. ``momentum``, ``gap`` y ``rel_volume`` son el percentil del valor
absoluto entre los candidatos líquidos (los cortos están permitidos: caer fuerte también es oportunidad);
``volatility`` es 1 cuando el ATR% es el objetivo y baja hacia 0 al alejarse.

Point-in-time: un candidato con ``as_of > now`` lanza ``LookAheadError``. Sin red, con IBKR caído o con la descarga a
medias, ``today`` no revienta: devuelve la última lista guardada (marcada ``stale`` si no es la de hoy) y deja el motivo
en el log.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from core.contracts import AssetClass, Instrument, LookAheadError
from core.files import append_lines, read_text, write_text
from core.market_calendar import UsMarketCalendar
from data.models import DataSourceUnavailableError
from scanner.model import (
    PICK_HELD,
    PICK_ROTATION,
    PICK_SCAN,
    PICK_STALE,
    Candidate,
    ScannerConfig,
    ScannerPick,
)

log = logging.getLogger(__name__)

NY = ZoneInfo("America/New_York")
# Horas de Nueva York en las que se rota: con media hora de sesión ya hay volumen que comparar, y en la última hora un
# valor nuevo apenas tendría tiempo de operar.
ROTATION_FROM = time(10, 0)
ROTATION_UNTIL = time(15, 0)
# Un valor que deja de cotizar (lo compran, lo suspenden) conserva semanas en Yahoo su último día, a menudo con un salto
# enorme que lo ponía de los primeros de la lista, ocupando un puesto sin tener velas nuevas.
MAX_DATA_LAG = timedelta(days=5)


class SymbolSource(Protocol):
    """Qué activos mirar hoy (miles). Puede lanzar ``DataSourceUnavailableError``."""

    def symbols(self, now: datetime) -> list[Instrument]: ...


class CandidateSource(Protocol):
    """Datos del día anterior de cada activo. Los que no tengan datos suficientes simplemente no salen."""

    def candidates(
        self, instruments: Sequence[Instrument], now: datetime, config: ScannerConfig
    ) -> list[Candidate]: ...


class SpreadSource(Protocol):
    """Spread relativo en vivo de un grupo pequeño de símbolos (opcional)."""

    def spreads(self, instruments: Sequence[Instrument]) -> dict[str, float]: ...


# ------------------------------------------------------------------------------------------------ puntuación


def _percentile_ranks(values: Sequence[float]) -> list[float]:
    """Percentil 0-1 de cada valor (empates con el mismo rango medio). Un solo valor -> 0.5."""
    n = len(values)
    if n == 1:
        return [0.5]
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 / (n - 1)
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def liquidity_rejection(c: Candidate, config: ScannerConfig) -> str | None:
    """Motivo de descarte por liquidez, o ``None`` si pasa."""
    if c.price < config.min_price:
        return "precio_minimo"
    if c.avg_dollar_volume < config.min_dollar_volume:
        return "volumen_dolares"
    if c.spread_pct is not None and c.spread_pct > config.max_spread_pct:
        return "spread"
    return None


def _reason(c: Candidate, factors: Mapping[str, float], config: ScannerConfig) -> str:
    parts = [
        f"momentum {c.momentum * 100:+.1f} % en {config.momentum_days} d",
        f"volumen {c.volume_ratio:.1f}x lo normal",
        f"hueco {c.gap_pct * 100:+.1f} %",
        f"ATR {c.atr_pct * 100:.1f} %",
        f"liquidez {c.avg_dollar_volume / 1e6:.0f} M$/día",
    ]
    if c.spread_pct is not None:
        parts.append(f"spread {c.spread_pct * 100:.2f} %")
    best = max(factors, key=lambda k: factors[k] * 1.0)
    return f"punt. {sum(factors.values()):.2f}; destaca {best}; " + ", ".join(parts)


def score_candidates(candidates: Sequence[Candidate], config: ScannerConfig) -> list[ScannerPick]:
    """Puntúa candidatos YA líquidos y los devuelve ordenados de mejor a peor (rank desde 1)."""
    if not candidates:
        return []
    mom = _percentile_ranks([abs(c.momentum) for c in candidates])
    gap = _percentile_ranks([abs(c.gap_pct) for c in candidates])
    rel = _percentile_ranks([c.volume_ratio for c in candidates])
    w = config.weights
    picks: list[ScannerPick] = []
    for i, c in enumerate(candidates):
        vol = max(0.0, 1.0 - abs(c.atr_pct - config.target_atr_pct) / config.target_atr_pct)
        parts = {
            "momentum": w["momentum"] * mom[i],
            "volatility": w["volatility"] * vol,
            "gap": w["gap"] * gap[i],
            "rel_volume": w["rel_volume"] * rel[i],
        }
        picks.append(ScannerPick(c.instrument, sum(parts.values()), _reason(c, parts, config), PICK_SCAN, 0, parts))
    picks.sort(key=lambda p: (-p.score, p.instrument.symbol))
    return [replace(p, rank=n) for n, p in enumerate(picks, start=1)]


@dataclass(frozen=True, slots=True)
class ScanResult:
    """Un escaneo completo: lo elegido y las cuentas de lo descartado."""

    as_of: datetime
    session: str  # fecha de la sesión (Nueva York) AAAA-MM-DD
    source: str
    reviewed: int  # símbolos revisados
    with_data: int  # con datos suficientes
    rejected: Mapping[str, int]
    picks: tuple[ScannerPick, ...]
    all_scored: tuple[ScannerPick, ...] = field(default=(), repr=False)  # para rotar sin volver a pedir datos


def run_scan(
    instruments: Sequence[Instrument],
    source: CandidateSource,
    config: ScannerConfig,
    now: datetime,
    *,
    spread_source: SpreadSource | None = None,
    label: str = "",
) -> ScanResult:
    """Un escaneo: datos -> liquidez -> puntuación -> top ``cap``. ``now`` debe llevar zona horaria."""
    if now.tzinfo is None:
        raise ValueError("now debe llevar zona horaria")
    candidates = source.candidates(instruments, now, config)
    rejected: dict[str, int] = {}
    liquid: list[Candidate] = []
    newest = max((c.as_of for c in candidates), default=now)
    for c in candidates:
        if c.as_of > now:
            raise LookAheadError(
                f"{c.instrument.symbol}: datos de {c.as_of.isoformat()} posteriores a {now.isoformat()}"
            )
        why = "sin_cotizar" if newest - c.as_of > MAX_DATA_LAG else liquidity_rejection(c, config)
        if why:
            rejected[why] = rejected.get(why, 0) + 1
        else:
            liquid.append(c)
    if spread_source is not None and liquid:
        # el spread se pide solo a los mejores (las peticiones en vivo son caras)
        short = score_candidates(liquid, config)[: config.cap * 2]
        spreads = spread_source.spreads([p.instrument for p in short])
        keep = {p.instrument.symbol for p in short}
        refined: list[Candidate] = []
        for c in liquid:
            if c.instrument.symbol not in keep:
                continue
            sp = spreads.get(c.instrument.symbol)
            c2 = replace(c, spread_pct=sp) if sp is not None else c
            why = liquidity_rejection(c2, config)
            if why:
                rejected[why] = rejected.get(why, 0) + 1
            else:
                refined.append(c2)
        liquid = refined
    scored = score_candidates(liquid, config)
    return ScanResult(
        as_of=now.astimezone(UTC),
        session=now.astimezone(NY).date().isoformat(),
        source=label,
        reviewed=len(instruments),
        with_data=len(candidates),
        rejected=rejected,
        picks=tuple(scored[: config.cap]),
        all_scored=tuple(scored),
    )


# ------------------------------------------------------------------------------------------------ estado


class DailyScanner:
    """Implementa ``ScannerSource``: escanea una vez por sesión y rota durante el día si se pide."""

    def __init__(
        self,
        config: ScannerConfig,
        symbol_sources: Sequence[tuple[str, SymbolSource]],
        candidates: CandidateSource,
        *,
        spread_source: SpreadSource | None = None,
        held_symbols: Callable[[], set[str]] | None = None,
        rotation_candidates: CandidateSource | None = None,
    ) -> None:
        self._config = config
        self._symbol_sources = list(symbol_sources)
        self._candidates = candidates
        self._spread = spread_source
        self._held = held_symbols or (lambda: set())
        # Con los datos del día anterior la puntuación no cambia en toda la sesión: rotar necesita los de hoy.
        self._rotation_candidates = rotation_candidates or candidates
        self._excluded: frozenset[str] = frozenset()

    def exclude(self, symbols: Iterable[str]) -> None:
        """Símbolos que nunca entran en la lista (``IBKR_IGNORAR``: ajenos al sistema). Se quitan ANTES de elegir: el
        motor ya no los operaba, pero ocupaban un puesto que se quedaba vacío todo el día."""
        self._excluded = frozenset(s.upper() for s in symbols)

    def _allowed(self, picks: list[ScannerPick]) -> list[ScannerPick]:
        return [p for p in picks if p.instrument.symbol.upper() not in self._excluded]

    @property
    def rotates(self) -> bool:
        """¿Puede cambiar la lista durante el día? (``scanner.rotation.enabled``)."""
        return self._config.rotation_enabled

    # --- API pública (ScannerSource)
    def today(self, now: datetime) -> list[ScannerPick]:
        if now.tzinfo is None:
            raise ValueError("now debe llevar zona horaria")
        state = self._load_state()
        session = now.astimezone(NY).date().isoformat()
        try:
            if state is None or state["session"] != session:
                return self._scan_and_save(now, session, state)
            picks = self._allowed([ScannerPick.from_json(p) for p in state["picks"]])
            if self._config.rotation_enabled and self._rotation_due(state, now):
                picks = self._rotate(now, session, state, picks)
            return self._with_held(picks)
        except (DataSourceUnavailableError, OSError) as exc:
            return self._last_good(state, session, exc)

    # --- escaneo de la mañana
    def _gather(self) -> tuple[list[Instrument], str]:
        seen: dict[str, Instrument] = {}
        used: list[str] = []
        errors: list[str] = []
        for name, source in self._symbol_sources:
            try:
                found = source.symbols(datetime.now(UTC))
            except DataSourceUnavailableError as exc:
                errors.append(f"{name}: {exc}")
                continue
            used.append(name)
            for inst in found:
                if inst.symbol.upper() not in self._excluded:
                    seen.setdefault(inst.symbol, inst)
        if not seen:
            raise DataSourceUnavailableError("el escáner no tiene de dónde sacar símbolos: " + "; ".join(errors))
        return list(seen.values()), "+".join(used)

    def _scan_and_save(self, now: datetime, session: str, previous: dict[str, Any] | None) -> list[ScannerPick]:
        instruments, label = self._gather()
        result = run_scan(instruments, self._candidates, self._config, now, spread_source=self._spread, label=label)
        picks = list(result.picks)
        if not picks:
            raise DataSourceUnavailableError("ningún candidato pasó el filtro (¿sin datos del día anterior?)")
        # Descarga a medias (Yahoo corta tras muchas peticiones): la lista de todo el día saldría de unos pocos valores.
        # Se compara con la última vez, no con los pedidos: hay listas con muchos símbolos que nunca tienen datos.
        usual = min(int((previous or {}).get("with_data") or 0), result.reviewed)
        if result.with_data * 2 < usual:
            raise DataSourceUnavailableError(f"datos de solo {result.with_data} valores (la última vez, {usual})")
        self._save(result, picks, now, "scan", previous)
        return self._with_held(picks)

    # --- rotación
    def _rotation_due(self, state: Mapping[str, Any], now: datetime) -> bool:
        last = datetime.fromisoformat(str(state.get("last_rotation_at") or state["as_of"]))
        local = now.astimezone(NY)
        hours = UsMarketCalendar().session(local.date())  # en festivo, o tras cerrar a las 13:00, no hay nada que rotar
        if hours is None or now >= hours[1] or not ROTATION_FROM <= local.time() <= ROTATION_UNTIL:
            return False
        return now - last >= timedelta(hours=self._config.rotation_every_hours)

    def _rotate(
        self, now: datetime, session: str, state: dict[str, Any], current: list[ScannerPick]
    ) -> list[ScannerPick]:
        """Cambia como mucho ``rotation_max_swaps`` activos flojos por otros que ahora puntúan claramente más."""
        cfg = self._config
        # Se apunta el intento antes de empezar: si falla o se cuelga, no se repite en cada paso del motor.
        self._mark_attempt(state, now)
        instruments, label = self._gather()
        result = run_scan(instruments, self._rotation_candidates, cfg, now, spread_source=self._spread, label=label)
        if result.with_data * 2 < result.reviewed:  # descarga a medias: lo que falta parecería flojo y saldría
            raise DataSourceUnavailableError(f"rotación con datos de solo {result.with_data} de {result.reviewed}")
        fresh = {p.instrument.symbol: p for p in result.all_scored}
        held = self._held()
        # puntuación actual de lo que ya está en la lista (si ya no puntúa o no es líquido, vale 0)
        current_scores = {
            p.instrument.symbol: fresh[p.instrument.symbol].score if p.instrument.symbol in fresh else 0.0
            for p in current
        }
        weakest = sorted((s for s in current_scores if s not in held), key=lambda s: current_scores[s])
        newcomers = [p for p in result.all_scored if p.instrument.symbol not in current_scores]
        out = {p.instrument.symbol: p for p in current}
        swaps: list[str] = []
        for new in newcomers:
            if len(swaps) >= cfg.rotation_max_swaps or not weakest:
                break
            victim = weakest[0]
            if new.score <= current_scores[victim] * (1.0 + cfg.rotation_margin) + 1e-12:
                break  # ordenados: ya ningún otro supera al peor
            weakest.pop(0)
            del out[victim]
            out[new.instrument.symbol] = replace(
                new,
                kind=PICK_ROTATION,
                reason=f"rotación: entra por {new.score:.2f} y sale {victim} ({current_scores[victim]:.2f}); "
                + new.reason,
            )
            swaps.append(f"{victim}->{new.instrument.symbol}")
        # nunca pasa del tope, pase lo que pase
        ordered = sorted(out.values(), key=lambda p: (-p.score, p.instrument.symbol))[: cfg.cap]
        picks = [replace(p, rank=n) for n, p in enumerate(ordered, start=1)]
        self._save(result, picks, now, "rotation", state, swaps=swaps)
        return picks

    # --- posiciones abiertas: nunca se sueltan
    def _with_held(self, picks: list[ScannerPick]) -> list[ScannerPick]:
        have = {p.instrument.symbol for p in picks}
        extra = []
        for sym in sorted(self._held() - have):
            inst = Instrument(sym, AssetClass.STOCK, "USD", None)
            extra.append(ScannerPick(inst, 0.0, "posición abierta: se sigue hasta cerrarla", PICK_HELD, 0))
        return picks + extra

    # --- estado en disco
    def _mark_attempt(self, state: Mapping[str, Any], now: datetime) -> None:
        try:
            marked = {**state, "last_rotation_at": now.astimezone(UTC).isoformat()}
            write_text(self._config.state_path, json.dumps(marked, ensure_ascii=False, indent=2))
        except OSError:
            pass

    def _load_state(self) -> dict[str, Any] | None:
        path = self._config.state_path
        try:
            data = json.loads(read_text(path))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or "session" not in data or not isinstance(data.get("picks"), list):
            return None
        return data

    def _last_good(self, state: dict[str, Any] | None, session: str, exc: Exception) -> list[ScannerPick]:
        """La última lista guardada: la de hoy si solo ha fallado la rotación; si no, la de otro día, ``stale``."""
        why = f"{type(exc).__name__}: {exc}"
        if state is None:
            log.warning("escáner: sin lista del día ni ninguna guardada (%s)", why)
            return self._with_held([])
        picks = self._allowed([ScannerPick.from_json(p) for p in state["picks"]])
        if state["session"] == session:
            log.warning("escáner: la lista de hoy no se renueva esta vez (%s)", why)
        else:
            log.warning("escáner: sin lista del día, sigue la del %s (%s)", state["session"], why)
            picks = [replace(p, kind=PICK_STALE) for p in picks]
        return self._with_held(picks)

    def _save(
        self,
        result: ScanResult,
        picks: list[ScannerPick],
        now: datetime,
        event: str,
        previous: Mapping[str, Any] | None,
        *,
        swaps: Sequence[str] = (),
    ) -> None:
        cfg = self._config
        state = {
            "version": 1,
            "session": result.session,
            "as_of": result.as_of.isoformat(),
            "last_rotation_at": now.astimezone(UTC).isoformat(),
            "event": event,
            "source": result.source,
            "reviewed": result.reviewed,
            "with_data": result.with_data,
            "rejected": dict(result.rejected),
            "max_picks": cfg.cap,
            "swaps": list(swaps),
            "picks": [p.to_json() for p in picks],
        }
        try:
            write_text(cfg.state_path, json.dumps(state, ensure_ascii=False, indent=2))
            line = {k: v for k, v in state.items() if k != "picks"}
            line["symbols"] = [p.instrument.symbol for p in picks]
            append_lines(cfg.log_path, [json.dumps(line, ensure_ascii=False)])
        except OSError:
            pass  # sin disco no se pierde la lista del día; solo el registro
