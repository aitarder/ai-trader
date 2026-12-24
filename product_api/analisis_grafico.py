"""«Analizar este gráfico» (bloque S37): los dibujos que la app pinta sobre las velas, calculados por el motor.

``GET /analisis/grafico/{instrumento}?marco=1h|1d`` devuelve un JSON de dibujos, no una imagen:

- **niveles**: soportes, resistencias y zonas de volumen (``strategies/key_levels.py``, C30), con su zona de precio.
- **liquidez**: máximos previos aún no superados (*Buyside liquidity*: encima están los stops de los cortos) y mínimos
  previos aún no perdidos (*Sellside liquidity*). Son los pivotes de ``key_levels`` que el precio todavía no ha roto.
- **idea** y **cajas**: la idea de operación del director (``portfolio.director.VotingDirector`` con el plan de S35,
  ``portfolio/trade_plan.py``): caja verde de la entrada al objetivo y caja roja de la entrada al stop. Si el director
  no propone nada se dice y se explica el motivo (sin inventar una idea).
- **camino**: mediana de los caminos de Monte Carlo (bootstrap de los retornos recientes con la semilla de la config,
  como en ``portfolio/monte_carlo.py``): la línea punteada del «camino esperado». No es una predicción: es el centro
  de lo que el propio historial del activo permite.
- **mercado**: tipo de mercado (``events/regime.py``: tendencia, lateral o pánico) y las estrategias que encajan.
- **texto**: explicación en lenguaje llano. Plantilla determinista; si el motor tiene Claude disponible lo redacta
  Claude a partir de estos mismos datos (``explain``), y si falla se queda la plantilla.

Garantías: determinista (misma entrada → mismo dibujo), point-in-time (solo velas con ``available_at`` <= el
instante en que se conoció la última vela) y **nunca envía órdenes**: solo lee el almacén de velas. Claude solo
explica.
"""

from __future__ import annotations

import contextlib
import random
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from core.contracts import Bar, Direction, Horizon, Instrument, PortfolioState
from data.store import StorageBackend
from engine_ai.client import LabUnavailableError
from events.regime import MarketTypeEventSource, market_type_of, strategies_for_market_type
from portfolio.director import VotingDirector
from portfolio.monte_carlo import simple_returns
from portfolio.params import PortfolioParams, load_params
from portfolio.trade_plan import PlanConfig, TradePlan
from product_api.velas import find_instrument
from risk.costs import CostModel
from risk.limits import load_risk_limits
from strategies.base_strategy import BaseStrategy
from strategies.key_levels import KeyLevelsStrategy, Level, swing_pivots
from strategies.mean_reversion import MeanReversionStrategy
from strategies.timeframes import INTRADAY_LIMIT, base_step, day_key, resample
from strategies.trend import TrendStrategy

if TYPE_CHECKING:
    from fastapi import FastAPI

MARCOS = ("1h", "1d")
HOUR = timedelta(hours=1)
AVISO = "Solo explica lo que el motor calcula. No envía órdenes ni es una recomendación."
MAX_QUESTION = 500
MAX_BARS = 600  # velas que se leen para calcular (más no cambia niveles ni plan)
MAX_LIQUIDITY_PER_SIDE = 2
DEFAULT_PATHS = 400  # caminos del Monte Carlo del dibujo (la mediana no necesita más)
MIN_RETURNS_FOR_PATH = 20

Explain = Callable[[str, dict[str, Any]], str]
"""Pide a Claude un texto sobre los datos. Debe lanzar ``LabUnavailableError`` si no se puede."""


class _MemoryReader:
    """``BarReader`` sobre velas ya cargadas: solo devuelve lo conocido en ``as_of`` (point-in-time)."""

    def __init__(self, data: Mapping[Instrument, Sequence[Bar]]) -> None:
        self._data = {i: sorted(b, key=lambda x: x.timestamp) for i, b in data.items()}

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        return [b for b in self._data.get(instrument, []) if b.available_at <= as_of][-count:]


def _ts(at: datetime) -> int:
    return int(at.timestamp())


def _hourly(bars: Sequence[Bar], step: timedelta) -> list[Bar]:
    """Velas de 1 hora a partir de las de 15 o 30 minutos. Las horas se cuentan desde la primera vela de cada día: la
    bolsa de Nueva York abre a y media, y así salen las mismas velas que da el proveedor en 1 h."""

    def day(bar: Bar) -> date:
        return (bar.timestamp - timedelta.resolution).astimezone(UTC).date()  # la que cierra a las 00:00 es de ayer

    opens: dict[date, datetime] = {}
    for bar in bars:
        opens.setdefault(day(bar), bar.timestamp - step)
    return resample(bars, lambda b: (day(b), (b.timestamp - timedelta.resolution - opens[day(b)]) // HOUR))


def _prepare(bars: Sequence[Bar], marco: str) -> list[Bar]:
    """Velas del marco pedido. ``1d`` agrupa las intradía por día; ``1h`` agrupa por horas las más cortas (el bot
    también opera con velas de 15 y 30 min) y exige que las haya de 1 h o menos."""
    if marco not in MARCOS:
        raise ValueError("marco debe ser 1h o 1d")
    ordered = sorted(bars, key=lambda b: b.timestamp)
    step = base_step(ordered)
    if marco == "1h":
        if step is None or step > HOUR:
            raise ValueError("no hay velas de 1 hora de este activo: usa marco=1d")
        return _hourly(ordered, step) if step < HOUR else ordered
    return resample(ordered, day_key) if step is not None and step < INTRADAY_LIMIT else ordered


def _daily(bars: Sequence[Bar]) -> list[Bar]:
    ordered = sorted(bars, key=lambda b: b.timestamp)
    step = base_step(ordered)
    return resample(ordered, day_key) if step is not None and step < INTRADAY_LIMIT else ordered


# --- tipo de mercado -------------------------------------------------------------------------------------------------


def _market_type(store: StorageBackend, as_of: datetime) -> tuple[dict[str, Any], list[Any]]:
    """Tipo de mercado conocido en ``as_of`` con SPY y el VIX del almacén; sin ellos, ``tipo: None`` y se dice."""
    spy, vix = find_instrument(store, "SPY"), find_instrument(store, "^VIX")
    empty: dict[str, Any] = {"tipo": None, "etiqueta": "Tipo de mercado sin datos", "encajan": [], "resumen": None}
    if spy is None or vix is None:
        return {**empty, "motivo": "faltan velas de SPY o del VIX en el almacén de datos"}, []
    reader = _MemoryReader({spy: _daily(store.load(spy)), vix: _daily(store.load(vix))})
    try:
        events = list(MarketTypeEventSource(reader, market=spy, vix=vix).events(as_of=as_of))
    except (ValueError, OSError) as exc:
        return {**empty, "motivo": f"no se pudo clasificar el mercado: {exc}"}, []
    for event in events:
        label = market_type_of(event)
        if label is not None:
            return {
                "tipo": label,
                "etiqueta": f"Mercado: {label}",
                "encajan": list(strategies_for_market_type(label)),
                "resumen": event.summary,
            }, events
    return {**empty, "motivo": "SPY o el VIX no tienen velas recientes"}, []


# --- niveles y liquidez ----------------------------------------------------------------------------------------------


def _levels(strategy: KeyLevelsStrategy, bars: Sequence[Bar]) -> list[Level]:
    try:
        return strategy.levels(bars)
    except ValueError:  # historia insuficiente para el ATR
        return []


def _level_drawings(levels: Sequence[Level], close: float, t_from: int) -> list[dict[str, Any]]:
    out = []
    for i, lv in enumerate(levels):
        role = "soporte" if lv.price <= close else "resistencia"
        origin = "pivotes" if lv.kind == "pivot" else "volumen"
        out.append(
            {
                "id": f"nivel-{i}",
                "tipo": role,
                "origen": origin,
                "precio": lv.price,
                "bajo": lv.zone_low,
                "alto": lv.zone_high,
                "toques": lv.touches,
                "con_volumen": lv.volume_confirmed,
                "t_desde": t_from,
                "etiqueta": f"{role.capitalize()} {lv.price:.2f}" + (" · volumen" if origin == "volumen" else ""),
            }
        )
    return out


def _liquidity(strategy: KeyLevelsStrategy, bars: Sequence[Bar]) -> list[dict[str, Any]]:
    """Máximos (mínimos) previos que el precio aún no ha superado (perdido): liquidez *buyside* (*sellside*)."""
    window = list(bars[-strategy.lookback :])
    if len(window) < 2 * strategy.width + 1:
        return []
    close = window[-1].close
    highs: list[tuple[float, Bar]] = []
    lows: list[tuple[float, Bar]] = []
    for idx, kind, price in swing_pivots(window, strategy.width):
        later = window[idx + 1 :]
        if kind == "high" and price > close and all(b.high <= price for b in later):
            highs.append((price, window[idx]))
        if kind == "low" and price < close and all(b.low >= price for b in later):
            lows.append((price, window[idx]))
    highs.sort(key=lambda x: x[0])  # los más cercanos al precio primero
    lows.sort(key=lambda x: -x[0])
    out: list[dict[str, Any]] = []
    for n, (price, bar) in enumerate(highs[:MAX_LIQUIDITY_PER_SIDE]):
        out.append(
            {
                "id": f"liquidez-alta-{n}",
                "lado": "buyside",
                "precio": price,
                "t": _ts(bar.timestamp),
                "etiqueta": f"Buyside liquidity {price:.2f}",
            }
        )
    for n, (price, bar) in enumerate(lows[:MAX_LIQUIDITY_PER_SIDE]):
        out.append(
            {
                "id": f"liquidez-baja-{n}",
                "lado": "sellside",
                "precio": price,
                "t": _ts(bar.timestamp),
                "etiqueta": f"Sellside liquidity {price:.2f}",
            }
        )
    return out


# --- idea del director -----------------------------------------------------------------------------------------------


def _director_params(base: PortfolioParams) -> PortfolioParams:
    """Parámetros de la config con el plan por operación SIEMPRE encendido (es lo que se dibuja)."""
    cfg = base.trade_plan
    plan = PlanConfig(True, cfg.min_reward_risk, cfg.target_sigma_multiple, cfg.max_target_distance)
    return replace(base, trade_plan=plan)


def _idea(
    instrument: Instrument,
    bars: Sequence[Bar],
    events: Sequence[Any],
    as_of: datetime,
    params: PortfolioParams,
    strategies: Sequence[BaseStrategy],
) -> tuple[dict[str, Any], TradePlan | None, int]:
    """La idea del director para ``instrument`` (o por qué no hay). Devuelve (idea, plan, velas del horizonte)."""
    reader = _MemoryReader({instrument: bars})
    signals = [s.on_bars(instrument, bars, as_of) for s in strategies]
    director = VotingDirector(
        reader,
        CostModel.from_config(),
        _director_params(params),
        allow_short=bool(load_risk_limits().allow_short),
    )
    state = PortfolioState(as_of, 10_000.0, 10_000.0, 10_000.0, 10_000.0, 10_000.0)
    proposal = director.propose(instrument, signals, events, state, as_of)
    plan = director.plans.get(instrument)
    horizon_bars = params.mc_horizons[director._horizon(signals, proposal.direction)] if proposal else 0
    votes = [{"estrategia": s.strategy_id, "voto": s.direction.value, "fuerza": round(s.strength, 3)} for s in signals]
    if proposal is None or plan is None or proposal.direction is Direction.FLAT:
        why = director.last_skip_reason or (
            "las estrategias no coinciden o la probabilidad (votos y Monte Carlo) no llega al mínimo"
        )
        return {"hay": False, "motivo": why, "votos": votes}, None, 0
    return (
        {
            "hay": True,
            "direccion": proposal.direction.value,
            "entrada": plan.entry,
            "stop": plan.stop,
            "objetivo": plan.target,
            "stop_pct": plan.stop_distance,
            "objetivo_pct": plan.target_distance,
            "beneficio_riesgo": plan.reward_risk,
            "probabilidad": proposal.probability,
            "horizonte_velas": horizon_bars,
            "resumen": plan.summary(),
            "votos": votes,
        },
        plan,
        horizon_bars,
    )


def _boxes(plan: TradePlan, horizon_bars: int) -> list[dict[str, Any]]:
    """Caja verde (entrada → objetivo) y roja (entrada → stop), del cierre actual a ``horizon_bars`` velas."""
    return [
        {
            "id": "caja-objetivo",
            "tipo": "objetivo",
            "color": "verde",
            "precio_desde": plan.entry,
            "precio_hasta": plan.target,
            "paso_desde": 0,
            "paso_hasta": horizon_bars,
            "etiqueta": f"Objetivo +{plan.target_distance:.1%}",
        },
        {
            "id": "caja-stop",
            "tipo": "stop",
            "color": "rojo",
            "precio_desde": plan.entry,
            "precio_hasta": plan.stop,
            "paso_desde": 0,
            "paso_hasta": horizon_bars,
            "etiqueta": f"Stop −{plan.stop_distance:.1%}",
        },
        {
            "id": "linea-entrada",
            "tipo": "entrada",
            "color": "gris",
            "precio_desde": plan.entry,
            "precio_hasta": plan.entry,
            "paso_desde": 0,
            "paso_hasta": horizon_bars,
            "etiqueta": "Entrada",
        },
    ]


# --- camino esperado -------------------------------------------------------------------------------------------------


def _expected_path(
    instrument: Instrument,
    bars: Sequence[Bar],
    horizon: int,
    params: PortfolioParams,
    last_t: int,
    step_s: int,
) -> dict[str, Any] | None:
    """Mediana, vela a vela, de ``mc_paths`` caminos (bootstrap de los últimos ``mc_lookback`` retornos)."""
    returns = simple_returns(list(bars[-(params.mc_lookback + 1) :]))
    if len(returns) < MIN_RETURNS_FOR_PATH or horizon < 1:
        return None
    n_paths = min(params.mc_paths, DEFAULT_PATHS)
    rng = random.Random(f"{params.mc_seed}|{instrument.symbol}|{last_t}")  # semilla estable, sin ``hash()``
    last = bars[-1].close
    columns: list[list[float]] = [[] for _ in range(horizon)]
    for _ in range(n_paths):
        price = last
        for k, r in enumerate(rng.choices(returns, k=horizon)):
            price *= 1.0 + r
            columns[k].append(price)
    points = [{"paso": 0, "t": last_t, "precio": last}]
    points += [
        {"paso": k + 1, "t": last_t + (k + 1) * step_s, "precio": statistics.median(col)}
        for k, col in enumerate(columns)
    ]
    return {"horizonte": horizon, "simulaciones": n_paths, "puntos": points, "mediana_final": points[-1]["precio"]}


# --- texto -----------------------------------------------------------------------------------------------------------


def _template_text(d: Mapping[str, Any]) -> str:
    lines = [f"{d['simbolo']} · marco {d['marco']} · último cierre {d['ultimo_precio']:.2f}."]
    market = d["mercado"]
    if market["tipo"]:
        lines.append(f"Tipo de mercado: {market['tipo']}. Encajan: {', '.join(market['encajan'])}.")
    else:
        lines.append(f"Tipo de mercado: no se pudo saber ({market.get('motivo', 'sin datos')}).")
    sup = [n for n in d["niveles"] if n["tipo"] == "soporte"]
    res = [n for n in d["niveles"] if n["tipo"] == "resistencia"]
    if sup or res:
        near_s = max(sup, key=lambda n: n["precio"], default=None)
        near_r = min(res, key=lambda n: n["precio"], default=None)
        parts = []
        if near_s:
            parts.append(f"soporte más cercano {near_s['precio']:.2f} ({near_s['toques']} toques)")
        if near_r:
            parts.append(f"resistencia más cercana {near_r['precio']:.2f} ({near_r['toques']} toques)")
        lines.append("Niveles clave: " + " y ".join(parts) + ".")
    else:
        lines.append("No hay niveles clave fiables en la ventana.")
    if d["liquidez"]:
        lines.append(
            "Liquidez: " + "; ".join(f"{x['lado']} {x['precio']:.2f}" for x in d["liquidez"]) + " (máximos o mínimos"
            " previos sin romper, donde suelen acumularse los stops)."
        )
    idea = d["idea"]
    if idea["hay"]:
        side = "compra" if idea["direccion"] == "long" else "venta en corto"
        lines.append(
            f"Idea del director ({side}): entrada {idea['entrada']:.2f}, stop {idea['stop']:.2f} "
            f"(−{idea['stop_pct']:.1%}), objetivo {idea['objetivo']:.2f} (+{idea['objetivo_pct']:.1%}); "
            f"beneficio/riesgo {idea['beneficio_riesgo']:.2f} y probabilidad {idea['probabilidad']:.0%}."
        )
    else:
        lines.append(f"Ahora mismo el director no propone ninguna operación: {idea['motivo']}.")
    if d["camino"]:
        c = d["camino"]
        lines.append(
            f"Camino esperado: la mediana de {c['simulaciones']} simulaciones llega a {c['mediana_final']:.2f} en "
            f"{c['horizonte']} velas. Es el centro de lo que permite el historial, no una predicción."
        )
    lines.append(AVISO)
    return "\n".join(lines)


def _claude_text(explain: Explain, drawings: dict[str, Any], question: str | None) -> str:
    context = {k: v for k, v in drawings.items() if k not in ("texto", "texto_origen")}
    ask = question or "Explica este análisis del gráfico para alguien que empieza: qué se ve y qué cautelas hay."
    prompt = (
        "ANÁLISIS DEL GRÁFICO (lo ha calculado el motor, determinista; explícalo, no lo cambies). "
        "No des órdenes ni recomiendes comprar o vender. " + ask
    )
    return explain(prompt, context).strip()


# --- punto de entrada ------------------------------------------------------------------------------------------------


def analizar(
    store: StorageBackend,
    symbol: str,
    marco: str = "1d",
    *,
    question: str | None = None,
    explain: Explain | None = None,
    params: PortfolioParams | None = None,
) -> dict[str, Any]:
    """Dibujos del análisis de ``symbol``. ``LookupError`` si no hay velas; ``ValueError`` si el marco no es válido."""
    question = (question or "").strip()[:MAX_QUESTION] or None
    inst = find_instrument(store, symbol)
    if inst is None:
        raise LookupError(f"no hay velas de {symbol} en el almacén de datos")
    bars = _prepare(store.load(inst), marco)[-MAX_BARS:]
    if len(bars) < 30:
        raise LookupError(f"hay muy pocas velas de {symbol} ({len(bars)}) para analizar el gráfico")
    as_of = bars[-1].available_at  # el instante en que se conoció la última vela: nada posterior entra
    last_t = _ts(bars[-1].timestamp)
    step = base_step(bars)
    step_s = max(1, int(step.total_seconds())) if step else 86_400
    params = params or load_params()

    key_levels = KeyLevelsStrategy()
    levels = _levels(key_levels, bars)
    close = bars[-1].close
    window_start = bars[max(0, len(bars) - key_levels.lookback)]
    market, events = _market_type(store, as_of)
    strategies: list[BaseStrategy] = [TrendStrategy(), MeanReversionStrategy(), key_levels]
    idea, plan, horizon = _idea(inst, bars, events, as_of, params, strategies)
    path_horizon = horizon or params.mc_horizons[Horizon.MEDIUM]  # sin idea, el horizonte medio de la config

    drawings: dict[str, Any] = {
        "simbolo": inst.symbol,
        "marco": marco,
        "as_of": as_of.isoformat(),
        "t_ultima": last_t,
        "paso_segundos": step_s,
        "ultimo_precio": close,
        "mercado": market,
        "niveles": _level_drawings(levels, close, _ts(window_start.timestamp)),
        "liquidez": _liquidity(key_levels, bars),
        "idea": idea,
        "cajas": _boxes(plan, horizon) if plan is not None else [],
        "camino": _expected_path(inst, bars, path_horizon, params, last_t, step_s),
        "estrategias": [s.strategy_id for s in strategies],
        "aviso": AVISO,
    }
    text, origin = _template_text(drawings), "plantilla"
    if explain is not None:
        # sin clave, apagado o sin presupuesto: se queda la plantilla
        with contextlib.suppress(LabUnavailableError):
            if answer := _claude_text(explain, drawings, question):
                text, origin = answer, "claude"
    if question and origin == "plantilla":  # preguntó algo y la plantilla no lo responde: se dice
        text += (
            "\n\nPara responder a tu pregunta hace falta Claude y ahora no está disponible; "
            "arriba tienes lo que calcula el motor."
        )
    drawings["texto"], drawings["texto_origen"] = text, origin
    drawings["pregunta"] = question
    return drawings


# --- rutas -----------------------------------------------------------------------------------------------------------


def add_routes(
    app: FastAPI,
    store_for_request: Callable[[], StorageBackend],
    deps: Sequence[Any],
    explain: Explain | None = None,
    log: Callable[[Any, str, dict[str, Any]], None] | None = None,
) -> None:
    """``GET /analisis/grafico/{instrumento}?marco=1d&pregunta=...&claude=1``.

    Sin ``claude=1`` (y sin pregunta) la respuesta es solo del motor y no gasta nada de la cuota de Claude.
    """
    from fastapi import HTTPException, Request  # import local: este módulo se puede probar sin FastAPI

    # Con `from __future__ import annotations` FastAPI resuelve 'Request' en los globales del módulo: sin esto lo
    # tomaría como parámetro de consulta obligatorio y respondería 422.
    globals().setdefault("Request", Request)
    guard = list(deps)

    @app.get("/analisis/grafico/{instrumento:path}", dependencies=guard)
    def analisis_grafico(
        instrumento: str, request: Request, marco: str = "1d", pregunta: str | None = None, claude: int = 0
    ) -> dict[str, Any]:
        if marco not in MARCOS:
            raise HTTPException(422, "marco debe ser 1h o 1d")
        use_claude = bool(claude) or bool(pregunta and pregunta.strip())
        if log:
            log(request, "analisis_grafico", {"instrumento": instrumento, "marco": marco, "claude": use_claude})
        try:
            return analizar(
                store_for_request(),
                instrumento,
                marco,
                question=pregunta,
                explain=explain if use_claude else None,
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
