"""Control de calidad de datos diarios.

Cada comprobación devuelve ``Issue``s con severidad:
- ERROR: el dato no es fiable; el símbolo NO debe usarse en backtest/ejecución
  hasta corregirlo (en ejecución real → modo "solo cerrar posiciones").
- WARNING: revisar; puede ser legítimo (p. ej. un crash real del -20 %).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd

from data.calendar import sessions as market_sessions
from data.schema import PRICE_COLUMNS


class Severity(StrEnum):
    ERROR = "ERROR"
    WARNING = "WARNING"


@dataclass(frozen=True)
class Issue:
    symbol: str
    check: str
    severity: Severity
    message: str
    sessions: tuple[pd.Timestamp, ...] = ()


@dataclass
class QualityReport:
    symbol: str
    n_bars: int
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity is Severity.ERROR for i in self.issues)

    def summary(self) -> str:
        head = f"{self.symbol}: {self.n_bars} barras, " + ("OK" if self.ok else "CON ERRORES")
        lines = [head]
        for i in self.issues:
            extra = ""
            if i.sessions:
                ds = [d.date().isoformat() for d in i.sessions[:5]]
                extra = f" [{', '.join(ds)}{' …' if len(i.sessions) > 5 else ''}]"
            lines.append(f"  - {i.severity.value} {i.check}: {i.message}{extra}")
        return "\n".join(lines)


@dataclass(frozen=True)
class QualityConfig:
    exchange: str = "XNYS"
    max_abs_daily_return: float = 0.25
    max_stale_run: int = 5
    split_tolerance: float = 0.15  # holgura al comparar el salto de precio con el ratio


def _ts(s: Iterable[Any]) -> tuple[pd.Timestamp, ...]:
    return tuple(pd.Timestamp(x) for x in s)


def check(bars: pd.DataFrame, actions: pd.DataFrame,
          cfg: QualityConfig | None = None,
          now: pd.Timestamp | None = None) -> QualityReport:
    """Ejecuta todas las comprobaciones sobre barras SIN AJUSTAR de un símbolo."""
    cfg = cfg or QualityConfig()
    sym = str(bars["symbol"].iloc[0]) if len(bars) else "?"
    rep = QualityReport(symbol=sym, n_bars=len(bars))
    if bars.empty:
        rep.issues.append(Issue(sym, "empty", Severity.ERROR, "sin barras"))
        return rep
    b = bars.sort_values("session").reset_index(drop=True)
    add = rep.issues.append

    # 1. Duplicados
    dup = b[b.duplicated("session", keep=False)]
    if len(dup):
        add(Issue(sym, "duplicates", Severity.ERROR, f"{len(dup)} filas duplicadas",
                  _ts(dup["session"].unique())))

    # 2. Valores imposibles: precios <= 0, NaN, volumen negativo
    bad = b[(b[list(PRICE_COLUMNS)] <= 0).any(axis=1) | b[list(PRICE_COLUMNS)].isna().any(axis=1)]
    if len(bad):
        add(Issue(sym, "invalid_price", Severity.ERROR, f"{len(bad)} barras con precio <=0 o NaN",
                  _ts(bad["session"])))
    if (b["volume"] < 0).any():
        add(Issue(sym, "negative_volume", Severity.ERROR, "volumen negativo",
                  _ts(b.loc[b["volume"] < 0, "session"])))

    # 3. Coherencia OHLC: low <= open,close <= high
    incoh = b[(b["high"] < b[["open", "close"]].max(axis=1) - 1e-9)
              | (b["low"] > b[["open", "close"]].min(axis=1) + 1e-9)
              | (b["low"] > b["high"])]
    if len(incoh):
        add(Issue(sym, "ohlc_inconsistent", Severity.ERROR,
                  f"{len(incoh)} barras con high/low incoherentes", _ts(incoh["session"])))

    # 4. Calendario: huecos (sesiones esperadas sin barra) y barras fuera de sesión
    expected = market_sessions(b["session"].min(), b["session"].max(), cfg.exchange)
    have = pd.DatetimeIndex(b["session"])
    gaps = expected.difference(have)
    if len(gaps):
        add(Issue(sym, "missing_sessions", Severity.ERROR if len(gaps) > 3 else Severity.WARNING,
                  f"{len(gaps)} sesiones del calendario sin barra", _ts(gaps)))
    extra = have.difference(expected)
    if len(extra):
        add(Issue(sym, "non_session_bars", Severity.ERROR,
                  f"{len(extra)} barras en días sin mercado (¿zona horaria mal convertida?)",
                  _ts(extra)))

    # 5. Point-in-time: available_at coherente y no en el futuro
    if b["available_at"].isna().any():
        add(Issue(sym, "available_at_missing", Severity.ERROR, "barras sin available_at",
                  _ts(b.loc[b["available_at"].isna(), "session"])))
    now = now or pd.Timestamp.now(tz="UTC")
    fut = b[b["available_at"] > now]
    if len(fut):
        add(Issue(sym, "future_bars", Severity.ERROR,
                  f"{len(fut)} barras con available_at en el futuro (¿sesión en curso?)",
                  _ts(fut["session"])))
    local_date = b["available_at"].dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None)
    if cfg.exchange == "XNYS" and (local_date != b["session"]).any():
        add(Issue(sym, "timezone_mismatch", Severity.ERROR,
                  "available_at no cae en la fecha de sesión local"))

    # 6. Splits/dividendos: saltos grandes deben estar explicados por una acción corporativa
    ret = b["close"].pct_change()
    split_ex = set(pd.DatetimeIndex(actions.loc[actions["kind"] == "split", "ex_date"]))
    big = b.loc[ret.abs() > cfg.max_abs_daily_return, "session"]
    unexplained = [s for s in big if pd.Timestamp(s) not in split_ex]
    if unexplained:
        # Un salto ~1/k o ~k sin split registrado = probable split no reportado.
        r = (1 + ret[b["session"].isin(unexplained)]).to_numpy()
        looks_split = np.any(np.isclose(np.round(1 / r), 1 / r, rtol=cfg.split_tolerance) & (r < 0.6)) \
            or np.any(np.isclose(np.round(r), r, rtol=cfg.split_tolerance) & (r > 1.8))
        add(Issue(sym, "unexplained_jump", Severity.ERROR if looks_split else Severity.WARNING,
                  f"{len(unexplained)} saltos > {cfg.max_abs_daily_return:.0%} sin split registrado"
                  + (" (patrón compatible con split no reportado)" if looks_split else ""),
                  _ts(unexplained)))
    for _, a in actions[actions["kind"] == "split"].iterrows():
        row = b.index[b["session"] == a["ex_date"]]
        if len(row) == 0 or row[0] == 0:
            continue
        i = int(row[0])
        observed = b["close"].iloc[i - 1] / b["close"].iloc[i]
        if not np.isclose(observed, a["value"], rtol=0.35):
            add(Issue(sym, "split_mismatch", Severity.WARNING,
                      f"split {a['value']} pero el precio cambió x{observed:.2f}: ¿datos ya ajustados?",
                      (pd.Timestamp(a["ex_date"]),)))
    for _, a in actions[actions["kind"] == "dividend"].iterrows():
        prev = b.loc[b["session"] < a["ex_date"], "close"]
        if len(prev) and a["value"] >= 0.5 * prev.iloc[-1]:
            add(Issue(sym, "dividend_suspicious", Severity.WARNING,
                      f"dividendo {a['value']} >= 50 % del precio", (pd.Timestamp(a["ex_date"]),)))

    # 7. Precios congelados (mismo cierre N días seguidos) y volumen cero
    run = (b["close"].diff() != 0).cumsum()
    lengths = b.groupby(run)["session"].transform("size")
    stale = b.loc[lengths > cfg.max_stale_run, "session"]
    if len(stale):
        add(Issue(sym, "stale_prices", Severity.WARNING,
                  f"{len(stale)} barras en rachas de cierre idéntico > {cfg.max_stale_run}",
                  _ts(stale)))
    zero_vol = b.loc[b["volume"] == 0, "session"]
    if len(zero_vol):
        add(Issue(sym, "zero_volume", Severity.WARNING, f"{len(zero_vol)} sesiones con volumen 0",
                  _ts(zero_vol)))
    return rep
