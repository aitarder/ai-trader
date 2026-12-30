"""Guardar y recuperar la cuenta del simulador entre arranques (competición de bots, ``engine.competition``).

``SimBroker`` vive en memoria: un backtest empieza y acaba en el mismo proceso. Una versión del bot que compite durante
semanas se para cada noche, y al volver tiene que encontrar su dinero, sus posiciones, sus stops y sus órdenes tal como
los dejó. Sin esto el motor recordaba sus stops y el simulador empezaba otra vez sin posiciones y con el capital
inicial.

La curva de equity no se guarda (la lleva quien llama).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from backtest_and_sim.sim_broker import SimBroker, _Holding, _PendingOrder, _StopOrder
from core.contracts import Bar
from core.stops import TrailTighten
from engine.journal import (
    fill_from_dict,
    fill_to_dict,
    instrument_from_dict,
    instrument_to_dict,
    parse_dt,
    verdict_from_dict,
    verdict_to_dict,
)

VERSION = 1


def _iso(value: datetime | date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _moment(value: Any) -> datetime | None:
    return parse_dt(value) if value else None


def _bar_out(bar: Bar | None) -> dict[str, Any] | None:
    if bar is None:
        return None
    return {
        "instrument": instrument_to_dict(bar.instrument),
        "timestamp": bar.timestamp.isoformat(),
        "available_at": bar.available_at.isoformat(),
        "ohlcv": [bar.open, bar.high, bar.low, bar.close, bar.volume],
    }


def _bar_in(data: dict[str, Any] | None) -> Bar | None:
    if data is None:
        return None
    o, h, low, c, v = (float(x) for x in data["ohlcv"])
    return Bar(
        instrument_from_dict(data["instrument"]),
        parse_dt(data["timestamp"]),
        parse_dt(data["available_at"]),
        o,
        h,
        low,
        c,
        v,
    )


def broker_to_dict(broker: SimBroker) -> dict[str, Any]:
    """La cuenta del simulador en JSON."""
    return {
        "version": VERSION,
        "cash": broker._cash,
        "allocated_capital": broker._allocated_capital,
        "kill_switch_active": broker._kill_switch_active,
        "holdings": [
            {
                "instrument": instrument_to_dict(i),
                "quantity": h.quantity,
                "avg_price": h.avg_price,
                "last": h.last_price,
            }
            for i, h in broker._holdings.items()
        ],
        "pending": [
            {
                "seq": o.seq,
                "verdict": verdict_to_dict(o.verdict),
                "submitted_at": o.submitted_at.isoformat(),
                "style": o.style,
                "ref_price": o.ref_price,
                "limit": o.limit,
                "bars_left": o.bars_left,
                "cursor": _iso(o.cursor),
                "waited": o.waited,
                "first_open": o.first_open,
                "resolved_bar": _bar_out(o.resolved_bar),
                "exec_price": o.exec_price,
                "partial": o.partial,
            }
            for o in broker._pending
        ],
        "next_seq": broker._next_seq,
        "clock": _iso(broker._clock),
        "peak_equity": broker._peak_equity,
        "day": _iso(broker._day),
        "day_start_equity": broker._day_start_equity,
        "last_equity": broker._last_equity,
        "last_state_at": _iso(broker._last_state_at),
        "fills": [fill_to_dict(f) for f in broker._fill_history],
        "unreported": [fill_to_dict(f) for f in broker._unreported],
        "stops": [
            {
                "instrument": instrument_to_dict(i),
                "distance": s.distance,
                "trailing": s.trailing,
                "extreme": s.extreme,
                "first_ts": s.first_ts.isoformat(),
                "last_checked": _iso(s.last_checked),
                "breakeven": s.breakeven,
                "tighten": None if s.tighten is None else s.tighten.to_dict(),
            }
            for i, s in broker._stops.items()
        ],
    }


def restore_broker(broker: SimBroker, data: dict[str, Any]) -> None:
    """Deja ``broker`` (recién creado) como estaba al guardar ``data``.

    Los splits y dividendos con efecto anterior al último paso ya se aplicaron: no se vuelven a aplicar."""
    if data.get("version") != VERSION:
        raise ValueError(f"cuenta del simulador: versión no soportada {data.get('version')!r}")
    broker._cash = float(data["cash"])
    broker._allocated_capital = float(data["allocated_capital"])
    broker._kill_switch_active = bool(data["kill_switch_active"])
    broker._holdings = {
        instrument_from_dict(h["instrument"]): _Holding(float(h["quantity"]), float(h["avg_price"]), float(h["last"]))
        for h in data["holdings"]
    }
    broker._pending = [
        _PendingOrder(
            seq=int(o["seq"]),
            verdict=verdict_from_dict(o["verdict"]),
            submitted_at=parse_dt(o["submitted_at"]),
            style=str(o["style"]),
            ref_price=o["ref_price"],
            limit=o["limit"],
            bars_left=int(o["bars_left"]),
            cursor=_moment(o["cursor"]),
            waited=int(o["waited"]),
            first_open=o["first_open"],
            resolved_bar=_bar_in(o["resolved_bar"]),
            exec_price=o["exec_price"],
            partial=bool(o["partial"]),
        )
        for o in data["pending"]
    ]
    broker._next_seq = int(data["next_seq"])
    broker._clock = _moment(data["clock"])
    broker._peak_equity = float(data["peak_equity"])
    broker._day = date.fromisoformat(data["day"]) if data["day"] else None
    broker._day_start_equity = float(data["day_start_equity"])
    broker._last_equity = None if data["last_equity"] is None else float(data["last_equity"])
    broker._last_state_at = _moment(data["last_state_at"])
    broker._fill_history = [fill_from_dict(f) for f in data["fills"]]
    broker._unreported = [fill_from_dict(f) for f in data["unreported"]]
    broker._stops = {
        instrument_from_dict(s["instrument"]): _StopOrder(
            distance=float(s["distance"]),
            trailing=bool(s["trailing"]),
            extreme=float(s["extreme"]),
            first_ts=parse_dt(s["first_ts"]),
            last_checked=_moment(s["last_checked"]),
            breakeven=bool(s["breakeven"]),
            tighten=TrailTighten.from_dict(s.get("tighten")),
        )
        for s in data["stops"]
    }
    clock = broker._clock
    if broker._actions is not None and clock is not None:
        known = {f.instrument for f in broker._fill_history} | set(broker._holdings)
        for instrument in known | {o.verdict.proposal.instrument for o in broker._pending}:
            broker._seen_actions.update(broker._world_actions(instrument, clock))
