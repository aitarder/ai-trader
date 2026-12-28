"""App más funcional (bloque S7e; las rutas están en ``funcional_routes.py``): salud, exportar a CSV, detalle de
una decisión, filtros del diario,
comparar backtests e informe semanal. Todo de solo lectura (nada envía órdenes ni toca ``risk/``).

Rutas (las registra ``add_routes``):

- ``GET /salud``: motor vivo o parado, último paso, última vela de cada activo, IBKR paper, candado y kill-switch.
- ``GET /exportar/{diario|operaciones|estadisticas}``: CSV (UTF-8 con BOM, comas; las celdas de texto que empiezan por
  ``= + - @`` llevan un apóstrofo delante para que Excel no las ejecute como fórmula). ``?run=`` lee un backtest.
- ``GET /diario/decision?at=...&simbolo=SPY``: votos de cada estrategia con su peso, probabilidad del director frente
  a Monte Carlo, veredicto de riesgo con sus ``checks`` y la ejecución con sus costes.
- ``GET /backtests/comparar?runs=a,b``: curvas (base 100) y métricas de 2 a 6 backtests guardados.
- ``GET /informe-semanal?hasta=2026-12-06`` y ``POST /informe-semanal/explicar``: resumen automático de la semana y,
  si se pide, su explicación por el agente (con el límite de gasto de ``engine_ai``).
- ``POST /validacion`` · ``GET /validacion`` · ``GET /validacion/{id}``: ``tools.validar_todo`` en segundo plano.
- ``GET /diario`` admite además ``desde``, ``hasta``, ``estrategia``, ``veredicto`` y ``resultado``.
"""

from __future__ import annotations

import csv
import io
import math
import re
import socket
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.contracts import DecisionRecord, Direction, RiskDecision
from engine.control import read_status
from engine.journal import decision_to_dict, parse_dt
from engine.narrator import count
from product_api.diario import read_journal
from product_api.stats import EntryDecisions, _num, agent_stats
from validation.metrics import Trade, build_trade_book

if TYPE_CHECKING:
    from product_api.app import ApiSettings

RUN_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
MAX_COMPARE = 6
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class Problem(Exception):  # noqa: N818
    """Error para el usuario con su código HTTP (las rutas lo convierten en ``HTTPException``)."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


# --- salud ----------------------------------------------------------------------------------------------------


def tcp_probe(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@dataclass(frozen=True, slots=True)
class HealthInputs:
    """Lo que hace falta para la salud y que se puede cambiar en los tests."""

    universe: Sequence[Any]  # Instrument
    max_bar_age: timedelta
    interval: timedelta
    lock_path: Path
    ibkr_host: str
    ibkr_port: int
    market_open: Callable[[datetime], bool]
    bars_end: Callable[[Any], datetime | None]  # Instrument → timestamp de su última vela
    probe: Callable[[str, int], bool] = tcp_probe
    # (activo, su última vela, ahora) → si, con su bolsa abierta, le falta la vela que ya debería tener
    bar_missing: Callable[[Any, datetime | None, datetime], bool] = lambda *_: False
    # (activo, ahora) → si usa velas diarias, el último cierre cuya vela ya debería tener
    daily_close: Callable[[Any, datetime], datetime | None] = lambda *_: None


def default_health_inputs(settings: ApiSettings) -> HealthInputs | None:
    """Config real (``config/live``, ``execution``, ``data``). ``None`` si el motor aún no está configurado."""
    from data.config import load_data_config
    from engine.bar_watch import PATIENCE, bar_late
    from engine.live import LiveConfig, bar_grace, daily_assets, last_daily_close, market_open, source_timeframe
    from execution.settings import IbkrSettings

    try:
        live = LiveConfig.from_config()
        data_config = load_data_config()
        ibkr = IbkrSettings.load()
    except (OSError, ValueError, KeyError):
        return None
    from engine.timeframes import AnyFrameBackend

    # S24: el almacén del motor; #47: con sus carpetas de 15 y 30 min
    store = AnyFrameBackend(settings.store_path or live.store_path or data_config.store_path)
    grace = 2 * timedelta(minutes=live.interval_minutes)
    spacing = {asset.instrument: source_timeframe(asset.source) for asset in live.assets}
    daily = frozenset(daily_assets(live.assets))
    late_after = bar_grace(live, data_config) + PATIENCE  # como el aviso del motor

    def daily_close(instrument: Any, now: datetime) -> datetime | None:
        return last_daily_close(instrument, now - late_after, data_config) if instrument in daily else None

    def bar_missing(instrument: Any, last: datetime | None, now: datetime) -> bool:
        close = daily_close(instrument, now)
        return bool(bar_late(instrument, spacing.get(instrument), last, now, data_config.sessions, late_after, close))

    def last_bar(instrument: Any) -> datetime | None:
        try:
            bar = store.last(instrument)
        except (OSError, ValueError):
            return None
        return bar.timestamp if bar is not None else None

    return HealthInputs(
        universe=live.universe,
        max_bar_age=live.max_bar_age,
        interval=timedelta(minutes=live.interval_minutes),
        lock_path=live.lock_path,
        ibkr_host=ibkr.host,
        ibkr_port=ibkr.port,
        # El mismo calendario que el motor: si no, en un festivo o tras un cierre a las 13:00 la salud decía «parado».
        market_open=lambda now: market_open(now, live.universe, data_config, grace=grace, calendar=live.us_calendar),
        bars_end=last_bar,
        bar_missing=bar_missing,
        daily_close=daily_close,
    )


def _age_text(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "hace menos de 1 min"
    if minutes < 120:
        return f"hace {minutes} min"
    hours = minutes // 60
    return f"hace {hours} h" if hours < 48 else f"hace {hours // 24} días"


def _read_lock(path: Path, now: datetime) -> tuple[timedelta, str] | None:
    """``(antigüedad, dueño)`` del candado del motor, o ``None`` si no hay: lo quita al acabar cada paso."""
    try:
        return (
            now - datetime.fromtimestamp(path.stat().st_mtime, UTC),
            path.read_text(encoding="utf-8", errors="replace").strip(),
        )
    except OSError:
        return None


def health(settings: ApiSettings, inputs: HealthInputs | None, now: datetime) -> dict[str, Any]:
    status = read_status(settings.status_path)
    interval = inputs.interval if inputs else timedelta(minutes=5)
    as_of = parse_dt(status["as_of"]) if status and status.get("as_of") else None
    since = (now - as_of) if as_of else None
    market = inputs.market_open(now) if inputs else None
    limit = 3 * interval + timedelta(minutes=2)

    if status is None or as_of is None or since is None:
        engine = {
            "estado": "sin_datos",
            "texto": "El motor aún no ha dado ningún paso (o no está arrancado).",
            "peligro": False,
        }
    elif since <= limit:
        engine = {"estado": "vivo", "texto": f"Funcionando: último paso {_age_text(since)}.", "peligro": False}
    elif market is False:
        engine = {
            "estado": "esperando_mercado",
            "texto": f"Mercados cerrados: sin pasos desde {_age_text(since)}, es lo normal.",
            "peligro": False,
        }
    else:
        engine = {
            "estado": "parado",
            "texto": f"Parado o atascado: el mercado está abierto y el último paso fue {_age_text(since)}.",
            "peligro": True,
        }
    engine |= {
        "ultimo_paso": as_of.isoformat() if as_of else None,
        "minutos_desde_ultimo_paso": round(since.total_seconds() / 60, 1) if since else None,
        "intervalo_minutos": interval.total_seconds() / 60,
        "mercado_abierto": market,
        "ultimas_acciones": status.get("last_step") if status else None,
    }

    bars: list[dict[str, Any]] = []
    if inputs is not None:
        for instrument in inputs.universe:
            last, close = inputs.bars_end(instrument), inputs.daily_close(instrument, now)
            # Tras un puente, la última vela diaria pasa de 4 días sin que falte ninguna: la de hoy aún no existe.
            old = last is not None and now - last > inputs.max_bar_age and (close is None or last < close)
            late = last is None or old or inputs.bar_missing(instrument, last, now)
            bars.append(
                {
                    "simbolo": instrument.symbol,
                    "ultima_vela": last.isoformat() if last else None,
                    "antiguedad_horas": round((now - last).total_seconds() / 3600, 1) if last else None,
                    "atrasada": late,
                    "texto": "Sin velas guardadas" if last is None else f"Última vela {_age_text(now - last)}",
                }
            )

    lock: dict[str, Any] = {"existe": False, "texto": "Sin candado: no hay un paso en curso.", "atascado": False}
    held = _read_lock(inputs.lock_path, now) if inputs is not None else None
    if inputs is not None and held is not None:
        age, owner = held
        stuck = age > max(timedelta(minutes=30), 6 * interval)
        lock = {
            "existe": True,
            "atascado": stuck,
            "propietario": owner,
            "desde": (now - age).isoformat(),
            "texto": (
                f"Candado de hace {_age_text(age)[5:]} ({owner or 'sin datos'}): si el motor está parado, "
                f"es un resto de un cierre brusco y lo quita él solo al arrancar ({inputs.lock_path})."
                if stuck
                else f"Hay un paso en curso ({owner or 'sin datos'})."
            ),
        }

    ibkr: dict[str, Any] = {"modo": status.get("mode") if status else None}
    if inputs is None:
        ibkr |= {"puerto_abierto": None, "texto": "Sin configuración de IBKR leída."}
    else:
        reachable = inputs.probe(inputs.ibkr_host, inputs.ibkr_port)
        ibkr |= {
            "host": inputs.ibkr_host,
            "puerto": inputs.ibkr_port,
            "puerto_abierto": reachable,
            "texto": (
                f"IBKR paper responde en {inputs.ibkr_host}:{inputs.ibkr_port}."
                if reachable
                else f"Nada responde en {inputs.ibkr_host}:{inputs.ibkr_port}: ¿está abierta la TWS o el IB Gateway?"
            ),
        }
    kill = (status or {}).get("kill_switch") or {"active": False, "reason": None}

    blocked = _last_blocked(settings.journal_path)
    problems = []
    if engine["peligro"]:
        problems.append("El motor parece parado.")
    if kill.get("active"):
        problems.append(f"Kill-switch activo: {kill.get('reason') or 'sin motivo'}.")
    problems += [f"Vela atrasada: {b['simbolo']}." for b in bars if b["atrasada"]]
    if lock["atascado"]:
        problems.append("Candado de proceso atascado.")
    if ibkr.get("puerto_abierto") is False:
        problems.append("IBKR no responde.")
    return {
        "ahora": now.isoformat(),
        "motor": engine,
        "velas": bars,
        "ibkr": ibkr,
        "candado": lock,
        "kill_switch": {"activo": bool(kill.get("active")), "motivo": kill.get("reason")},
        "ultima_bloqueada": blocked,
        "problemas": problems,
        "ok": not problems,
    }


def _last_blocked(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    best: DecisionRecord | None = None
    for d in read_journal(path).decisions:
        if d.verdict.decision is RiskDecision.BLOCK and (best is None or d.decided_at > best.decided_at):
            best = d
    if best is None:
        return None
    return {
        "at": best.decided_at.isoformat(),
        "simbolo": best.verdict.proposal.instrument.symbol,
        "motivos": [r for r in best.verdict.reasons if r != "ok"],
    }


# --- filtros del diario ---------------------------------------------------------------------------------------


def outcomes(path: Path) -> dict[str, str]:
    """``decided_at|símbolo`` → ``ganadora``/``perdedora`` según la operación cerrada que originó esa decisión."""
    if not path.exists():
        return {}
    journal = read_journal(path)
    out: dict[str, str] = {}
    entries = EntryDecisions(journal.decisions)
    for trade in build_trade_book(journal.fills).closed:
        d = entries.origin(trade)
        if d is not None and trade.net_pnl != 0:
            out[_decision_key(d.decided_at.isoformat(), trade.instrument.symbol)] = (
                "ganadora" if trade.net_pnl > 0 else "perdedora"
            )
    return out


def _decision_key(at: str, symbol: str) -> str:
    return f"{parse_dt(at).isoformat()}|{symbol}"


def refine_entries(
    rows: list[dict[str, Any]],
    journal_path: Path,
    *,
    since: date | None = None,
    until: date | None = None,
    strategy: str | None = None,
    verdict: str | None = None,
    outcome: str | None = None,
) -> list[dict[str, Any]]:
    """Filtros extra del diario. ``estrategia``, ``veredicto`` y ``resultado`` solo tienen sentido en decisiones:
    si se usa alguno, las ejecuciones y los avisos quedan fuera."""
    if verdict is not None and verdict not in {v.value for v in RiskDecision}:
        raise Problem(422, "veredicto debe ser approve, reduce o block")
    if outcome is not None and outcome not in ("ganadora", "perdedora", "sin_resultado"):
        raise Problem(422, "resultado debe ser ganadora, perdedora o sin_resultado")
    out = [
        r
        for r in rows
        if (since is None or str(r["at"])[:10] >= since.isoformat())
        and (until is None or str(r["at"])[:10] <= until.isoformat())
    ]
    if strategy is None and verdict is None and outcome is None:
        return out
    results = outcomes(journal_path) if outcome is not None else {}
    kept = []
    for r in out:
        if r["tipo"] != "decision":
            continue
        proposal = r["verdict"]["proposal"]
        if strategy is not None and strategy not in {s["strategy_id"] for s in proposal["contributing_signals"]}:
            continue
        if verdict is not None and r["verdict"]["decision"] != verdict:
            continue
        if outcome is not None and results.get(_decision_key(r["at"], r["simbolo"]), "sin_resultado") != outcome:
            continue
        kept.append(r)
    return kept


# --- CSV ------------------------------------------------------------------------------------------------------


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "sí" if value else "no"
    if isinstance(value, float):
        return "" if not math.isfinite(value) else repr(round(value, 10))
    if isinstance(value, str) and value.startswith(FORMULA_START):
        return "'" + value  # que Excel no lo trate como fórmula
    return value


def to_csv(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([_cell(h) for h in header])
    for row in rows:
        writer.writerow([_cell(v) for v in row])
    return b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")  # BOM: Excel abre bien las tildes


DIARY_HEADER = (
    "fecha", "tipo", "simbolo", "direccion", "veredicto", "probabilidad", "cantidad_aprobada", "costes_estimados",
    "votos", "motivo_riesgo", "cantidad", "precio", "costes", "mensaje",
)  # fmt: skip


def diary_csv(rows: Sequence[Mapping[str, Any]]) -> bytes:
    out: list[list[Any]] = []
    for r in rows:
        line: list[Any] = [r["at"], r["tipo"], r.get("simbolo")] + [None] * 11
        if r["tipo"] == "decision":
            v = r["verdict"]
            p = v["proposal"]
            votes = "; ".join(f"{s['strategy_id']}:{s['direction']}" for s in p["contributing_signals"])
            line[3:10] = [
                p["direction"],
                v["decision"],
                p["probability"],
                v["approved_quantity"],
                v["estimated_costs"],
                votes,
                "; ".join(x for x in v["reasons"] if x != "ok"),
            ]
        elif r["tipo"] == "fill":
            line[10:13] = [r["quantity"], r["price"], r["costs"]]
        elif r["tipo"] == "note":
            line[13] = r["mensaje"]
        else:
            line[13] = f"equity {r['equity']:.2f}; efectivo {r['cash']:.2f}; caída {r['drawdown']:.4f}"
        out.append(line)
    return to_csv(DIARY_HEADER, out)


TRADES_HEADER = (
    "simbolo", "direccion", "abierta", "cerrada", "resultado_neto", "resultado_bruto", "costes", "rentabilidad", "votos"
)  # fmt: skip


def _stance(vote: Direction, trade: Direction) -> str:
    return "neutral" if vote is Direction.FLAT else "a_favor" if vote is trade else "en_contra"


def trades_csv(journal_path: Path) -> bytes:
    """Todas las operaciones cerradas (sin el tope de 300 que tiene la lista de la pantalla), netas de costes."""
    journal = read_journal(journal_path) if journal_path.exists() else None
    entries = EntryDecisions(journal.decisions if journal else [])
    trades = list(build_trade_book(journal.fills).closed) if journal else []
    rows = []
    for t in trades:
        entry = entries.origin(t)
        votes = (
            "; ".join(
                f"{s.strategy_id}:{_stance(s.direction, t.direction)}"
                for s in entry.verdict.proposal.contributing_signals
            )
            if entry
            else ""
        )
        rows.append(
            [
                t.instrument.symbol, t.direction.value, t.opened_at.isoformat(), t.closed_at.isoformat(),
                t.net_pnl, t.gross_pnl, t.costs, t.return_on_notional, votes,
            ]
        )  # fmt: skip
    return to_csv(TRADES_HEADER, rows)


STATS_HEADER = (
    "grupo", "nombre", "operaciones", "ganadoras", "perdedoras", "acierto", "resultado_neto", "profit_factor",
    "esperanza", "costes", "acierto_voto", "votos_juzgados",
)  # fmt: skip


def stats_csv(stats: Mapping[str, Any]) -> bytes:
    def row(group: str, name: str, g: Mapping[str, Any], extra: tuple[Any, Any] = (None, None)) -> list[Any]:
        keys = (
            "operaciones",
            "ganadoras",
            "perdedoras",
            "acierto",
            "resultado_neto",
            "profit_factor",
            "esperanza",
            "costes",
        )
        return [group, name, *[g.get(k) for k in keys], *extra]

    rows = [row("resumen", "total", stats["resumen"])]
    rows += [row("mes", m["mes"], m) for m in stats["por_mes"]]
    rows += [row("activo", a["simbolo"], a) for a in stats["por_activo"]]
    rows += [row("sentido", d["direccion"], d) for d in stats["por_direccion"]]
    rows += [
        row("estrategia", s["id"], s["a_favor"], (s["acierto_voto"], s["votos_juzgados"]))
        for s in stats["por_estrategia"]
    ]
    c = stats["cuenta"]
    for k in ("rentabilidad", "max_drawdown", "sharpe", "sortino"):
        rows.append(["cuenta", k, None, None, None, None, None, None, None, None, c.get(k), None])
    return to_csv(STATS_HEADER, rows)


# --- detalle de una decisión ----------------------------------------------------------------------------------

_REASON = re.compile(
    r"votación (?P<score>[+-]?[\d.]+) → p=(?P<pv>[\d.]+) \[(?P<groups>.*?)\]; "
    r"Monte Carlo (?P<hor>\w+) p=(?P<pm>[\d.]+) \(media (?P<mean>[+-]?[\d.]+)%, stop (?P<stop>[\d.]+)% de caminos\)"
)
_GROUP = re.compile(r"^(?P<names>[^=]+)=(?P<vote>[+-]?[\d.]+)×(?P<weight>[\d.]+)$")


def parse_reason(reason: str) -> dict[str, Any] | None:
    """Saca votación y Monte Carlo del texto que escribe ``portfolio/director.py``; ``None`` si no encaja."""
    m = _REASON.search(reason)
    if m is None:
        return None
    groups = []
    for part in m["groups"].split(", "):
        g = _GROUP.match(part.strip())
        if g:
            groups.append(
                {"estrategias": g["names"].split("+"), "voto": float(g["vote"]), "peso_correlacion": float(g["weight"])}
            )
    return {
        "votacion": {"puntuacion": float(m["score"]), "probabilidad": float(m["pv"]), "grupos": groups},
        "monte_carlo": {
            "horizonte": m["hor"],
            "probabilidad": float(m["pm"]),
            "media": float(m["mean"]) / 100,
            "toca_stop": float(m["stop"]) / 100,
        },
    }


def _model_weights(model_path: Path | None, at: datetime, daily: bool) -> tuple[int | None, dict[str, float]]:
    """Versión y pesos del ML en ``at``; los de las velas de 1 día van en su propio archivo."""
    from engine.ml_train import ml_config
    from portfolio.ml_weights import ModelStore

    try:
        store = ModelStore.load(model_path or ml_config(daily).model_path)
    except (OSError, ValueError, KeyError, TypeError):
        return None, {}
    for v in reversed(store.versions):
        if v.approved and v.trained_at <= at:
            return v.version, dict(v.weights)
    return None, {}


def decision_detail(journal_path: Path, at: str, symbol: str, model_path: Path | None = None) -> dict[str, Any]:
    try:
        when = parse_dt(at)
    except (ValueError, TypeError) as exc:
        raise Problem(422, "fecha no válida (usa ISO 8601)") from exc
    if not journal_path.exists():
        raise Problem(404, "no hay diario")
    journal = read_journal(journal_path)
    decisions = list(journal.decisions)
    record = next(
        (d for d in decisions if d.decided_at == when and d.verdict.proposal.instrument.symbol == symbol), None
    )
    if record is None:
        raise Problem(404, "no existe esa decisión")
    v = record.verdict
    p = v.proposal
    daily = journal.frame_at(p.instrument, when) == "1d"
    version, weights = _model_weights(model_path, when, daily)
    votes = [
        {
            "estrategia": s.strategy_id,
            "direccion": s.direction.value,
            "fuerza": s.strength,
            "confianza": s.confidence,
            "horizonte": s.horizon.value,
            "motivo": s.reason,
            "peso_ml": weights.get(s.strategy_id),
        }
        for s in p.contributing_signals
    ]
    parsed = parse_reason(p.reason)
    director: dict[str, Any] = {
        "probabilidad_final": p.probability,
        "votacion": parsed["votacion"] if parsed else None,
        "monte_carlo": parsed["monte_carlo"] if parsed else None,
        "texto": p.reason,
    }
    if parsed:
        pv, pm = parsed["votacion"]["probabilidad"], parsed["monte_carlo"]["probabilidad"]
        director["limita"] = "monte_carlo" if pm < pv else "votacion" if pv < pm else "igual"
    risk = {
        "veredicto": v.decision.value,
        "motivos": [r for r in v.reasons if r != "ok"],
        "cantidad_aprobada": v.approved_quantity,
        "costes_estimados": v.estimated_costs,
        "checks": [{"clave": k, "superado": bool(x)} for k, x in v.checks.items()],
    }
    later = min(
        (d.decided_at for d in decisions if d.verdict.proposal.instrument == p.instrument and d.decided_at > when),
        default=None,
    )
    end = later if later else when + timedelta(days=5)
    fills: list[dict[str, Any]] = [
        {"at": f.filled_at.isoformat(), "cantidad": f.quantity, "precio": f.price, "costes": f.costs}
        for f in sorted(journal.fills, key=lambda x: x.filled_at)
        if f.instrument == p.instrument and when <= f.filled_at < end
    ]
    result = None
    entries = EntryDecisions(decisions)
    for t in build_trade_book(journal.fills).closed:
        if entries.origin(t) is record:
            result = {"neto": _num(t.net_pnl), "bruto": _num(t.gross_pnl), "costes": _num(t.costs)}
    return {
        "decision": decision_to_dict(record) | {"simbolo": symbol},
        "version_modelo": version,
        "votos": votes,
        "director": director,
        "riesgo": risk,
        "ejecucion": {
            "ejecuciones": fills,
            "costes_totales": _num(sum(f["costes"] for f in fills)),
            "operacion": result,
        },
    }


# --- comparar backtests ---------------------------------------------------------------------------------------


def compare_runs(runs_dir: Path, names: Sequence[str], points: int = 300) -> dict[str, Any]:
    names = list(dict.fromkeys(n for n in names if n))
    if not 2 <= len(names) <= MAX_COMPARE:
        raise Problem(422, f"elige entre 2 y {MAX_COMPARE} backtests guardados")
    out = []
    for name in names:
        if not RUN_NAME.match(name) or name in (".", ".."):
            raise Problem(422, "nombre de backtest no válido")
        path = runs_dir / name / "journal.jsonl"
        if not path.exists():
            raise Problem(404, f"no existe el backtest {name}")
        journal = read_journal(path)
        stats = agent_stats(journal.decisions, journal.fills, journal.equity)
        curve = sorted(journal.equity, key=lambda e: e.at)
        base = curve[0].equity if curve else 0.0
        step = max(1, math.ceil(len(curve) / max(2, points)))
        sampled = curve[::step] + ([curve[-1]] if curve and (len(curve) - 1) % step else [])
        out.append(
            {
                "nombre": name,
                "curva": [
                    {"at": e.at.isoformat(), "valor": _num(100 * e.equity / base) if base > 0 else None}
                    for e in sampled
                ],
                "metricas": {
                    "rentabilidad": stats["cuenta"]["rentabilidad"],
                    "max_drawdown": stats["cuenta"]["max_drawdown"],
                    "sharpe": stats["cuenta"]["sharpe"],
                    "sortino": stats["cuenta"]["sortino"],
                    "operaciones": stats["resumen"]["operaciones"],
                    "acierto": stats["resumen"]["acierto"],
                    "resultado_neto": stats["resumen"]["resultado_neto"],
                    "profit_factor": stats["resumen"]["profit_factor"],
                    "esperanza": stats["resumen"]["esperanza"],
                    "costes": stats["resumen"]["costes_totales"],
                },
            }
        )
    return {"backtests": out}


# --- informe semanal ------------------------------------------------------------------------------------------


def _trade_line(t: Trade) -> dict[str, Any]:
    return {"simbolo": t.instrument.symbol, "cerrada": t.closed_at.isoformat(), "neto": _num(t.net_pnl)}


def weekly_report(journal_path: Path, until: date, model_path: Path | None = None) -> dict[str, Any]:
    since = until - timedelta(days=6)
    empty = {"desde": since.isoformat(), "hasta": until.isoformat()}
    journal = read_journal(journal_path) if journal_path.exists() else None
    trades = [
        t for t in (build_trade_book(journal.fills).closed if journal else []) if since <= t.closed_at.date() <= until
    ]
    decisions = [d for d in (journal.decisions if journal else []) if since <= d.decided_at.date() <= until]
    equity = sorted(
        (e for e in (journal.equity if journal else []) if since <= e.at.date() <= until), key=lambda e: e.at
    )
    verdicts = {v.value: sum(1 for d in decisions if d.verdict.decision is v) for v in RiskDecision}
    ranked = sorted(trades, key=lambda t: t.net_pnl)
    net = math.fsum(t.net_pnl for t in trades)
    wins = sum(1 for t in trades if t.net_pnl > 0)
    learned = _learned(model_path, since, until)
    lines = []
    if trades:
        lines.append(
            f"{count(len(trades), 'operación cerrada', 'operaciones cerradas')} "
            f"({count(wins, 'ganadora', 'ganadoras')}): resultado neto de costes {net:+.2f} USD, "
            f"costes {math.fsum(t.costs for t in trades):.2f} USD."
        )
    else:
        lines.append("No se cerró ninguna operación esta semana.")
    if equity:
        change = equity[-1].equity - equity[0].equity
        lines.append(f"La cuenta pasó de {equity[0].equity:.2f} a {equity[-1].equity:.2f} USD ({change:+.2f}).")
    lines.append(
        f"El director tomó {count(len(decisions), 'decisión', 'decisiones')}: "
        f"{count(verdicts['approve'], 'aprobada', 'aprobadas')}, {count(verdicts['reduce'], 'reducida', 'reducidas')} "
        f"y {count(verdicts['block'], 'bloqueada', 'bloqueadas')} por riesgo."
    )
    lines.append(learned["texto"])
    return empty | {
        "operaciones": len(trades),
        "ganadoras": wins,
        "resultado_neto": _num(net),
        "costes": _num(math.fsum(t.costs for t in trades)),
        "cuenta": {
            "inicio": equity[0].equity if equity else None,
            "fin": equity[-1].equity if equity else None,
            "max_drawdown": _num(max((e.drawdown for e in equity), default=math.nan)),
        },
        "decisiones": {"total": len(decisions), **verdicts},
        "mejores": [_trade_line(t) for t in reversed(ranked[-3:]) if t.net_pnl > 0],
        "peores": [_trade_line(t) for t in ranked[:3] if t.net_pnl < 0],
        "aprendizaje": learned,
        "texto": "\n".join(lines),
        "poca_muestra": len(trades) < 30,
    }


def _learned(model_path: Path | None, since: date, until: date) -> dict[str, Any]:
    from engine.ml_train import ml_config
    from portfolio.ml_weights import ModelStore

    try:
        store = ModelStore.load(model_path or ml_config().model_path)
    except (OSError, ValueError, KeyError, TypeError):
        return {"versiones": [], "texto": "No se pudo leer el modelo de pesos."}
    new = [v for v in store.versions if since <= v.trained_at.date() <= until]
    if not new:
        return {
            "versiones": [],
            "texto": "El modelo no se reentrenó esta semana (solo se reentrena una vez por ciclo).",
        }
    items = []
    for v in new:
        before = next((o for o in reversed(store.versions) if o.approved and o.version < v.version), None)
        change = {k: round(w - before.weights[k], 3) for k, w in v.weights.items() if before and k in before.weights}
        items.append(
            {"version": v.version, "aprobada": v.approved, "nota": v.notes, "pesos": dict(v.weights), "cambios": change}
        )
    last = items[-1]
    verdict = "aprobada y en uso" if last["aprobada"] else "rechazada (no mejora a la referencia)"
    return {"versiones": items, "texto": f"El modelo se reentrenó: la versión {last['version']} quedó {verdict}."}
