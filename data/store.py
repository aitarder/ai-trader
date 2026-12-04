"""Almacenamiento: Parquet particionado por símbolo + vistas DuckDB para consultas.

Por qué Parquet + DuckDB: columnar, comprimido, sin servidor, lectura muy rápida
desde pandas y SQL analítico encima sin duplicar datos.

Disposición en disco::

    <root>/bars/symbol=SPY/data.parquet
    <root>/actions/symbol=SPY/data.parquet
    <root>/revisions/symbol=SPY/<ingested_at>.parquet   # cambios retroactivos del proveedor
    <root>/catalog.duckdb                                 # vistas sobre los Parquet

Las revisiones del proveedor (un precio pasado que cambia) no se pisan en silencio:
se registran, porque un backtest con datos revisados no es point-in-time.
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from data.adjust import adjust
from data.schema import (
    ACTION_COLUMNS,
    BAR_COLUMNS,
    PRICE_COLUMNS,
    DailyData,
    empty_actions,
)

REVISION_TOL = 1e-6  # tolerancia relativa para considerar que un precio cambió


class ParquetStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    # ------------------------------------------------------------------ escritura
    def write(self, data: DailyData) -> pd.DataFrame:
        """Inserta/actualiza barras y acciones. Devuelve las revisiones detectadas."""
        revisions = pd.DataFrame()
        for symbol, new_bars in data.bars.groupby("symbol"):
            sym = str(symbol)
            old_bars = self._read_symbol("bars", sym)
            if old_bars is not None:
                revisions = self._detect_revisions(old_bars, new_bars)
                if not revisions.empty:
                    stamp = pd.Timestamp.now(tz="UTC").strftime("%Y%m%dT%H%M%S%f")
                    self._write_file(revisions, "revisions", sym, f"{stamp}.parquet")
                merged = pd.concat([old_bars[~old_bars["session"].isin(new_bars["session"])],
                                    new_bars])
            else:
                merged = new_bars
            merged = merged.sort_values("session").reset_index(drop=True)
            self._write_file(merged[list(BAR_COLUMNS)], "bars", sym)

            new_acts = data.actions[data.actions["symbol"] == sym]
            old_acts = self._read_symbol("actions", sym)
            acts = new_acts if old_acts is None else pd.concat([old_acts, new_acts])
            acts = acts.drop_duplicates(["symbol", "ex_date", "kind"], keep="last")
            self._write_file(acts.sort_values("ex_date")[list(ACTION_COLUMNS)], "actions", sym)
        self.refresh_catalog()
        return revisions

    def _write_file(self, df: pd.DataFrame, table: str, symbol: str,
                    name: str = "data.parquet") -> None:
        d = self.root / table / f"symbol={symbol}"
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f".{name}.tmp"
        # La columna symbol se guarda también dentro del fichero (no solo en la partición)
        df.to_parquet(tmp, index=False)
        tmp.replace(d / name)  # escritura atómica: nunca un Parquet a medias

    @staticmethod
    def _detect_revisions(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
        cols = ["session", *PRICE_COLUMNS, "volume"]
        m = old[cols].merge(new[cols], on="session", suffixes=("_old", "_new"))
        changed = pd.Series(False, index=m.index)
        for c in [*PRICE_COLUMNS, "volume"]:
            rel = (m[f"{c}_new"] - m[f"{c}_old"]).abs() / m[f"{c}_old"].abs().clip(lower=1e-12)
            changed |= rel > REVISION_TOL
        out = m[changed].copy()
        out.insert(0, "symbol", new["symbol"].iloc[0])
        return out

    # ------------------------------------------------------------------ lectura
    def _read_symbol(self, table: str, symbol: str) -> pd.DataFrame | None:
        f = self.root / table / f"symbol={symbol}" / "data.parquet"
        return pd.read_parquet(f) if f.exists() else None

    def symbols(self) -> list[str]:
        d = self.root / "bars"
        if not d.exists():
            return []
        return sorted(p.name.split("=", 1)[1] for p in d.iterdir() if p.name.startswith("symbol="))

    def load(self, symbol: str, start: str | None = None, end: str | None = None,
             adjusted: bool = False, as_of: pd.Timestamp | None = None) -> pd.DataFrame:
        """Lee barras de un símbolo.

        ``as_of``: si se da (UTC), descarta barras cuyo ``available_at`` sea posterior,
        y acciones corporativas con ex_date posterior. Es la barrera anti look-ahead
        que usarán backtest y paper trading.
        """
        bars = self._read_symbol("bars", symbol)
        if bars is None:
            raise KeyError(f"sin datos para {symbol}")
        acts = self._read_symbol("actions", symbol)
        acts = empty_actions() if acts is None else acts
        if as_of is not None:
            ts = pd.Timestamp(as_of)
            ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
            bars = bars[bars["available_at"] <= ts]
            acts = acts[acts["ex_date"] <= ts.tz_localize(None).normalize()]
        if start is not None:
            bars = bars[bars["session"] >= pd.Timestamp(start)]
        if end is not None:
            bars = bars[bars["session"] <= pd.Timestamp(end)]
        if adjusted:
            # Ojo: el ajuste solo usa acciones visibles en as_of (point-in-time).
            bars = adjust(bars, acts)
        return bars.reset_index(drop=True)

    def load_actions(self, symbol: str) -> pd.DataFrame:
        acts = self._read_symbol("actions", symbol)
        return empty_actions() if acts is None else acts

    # ------------------------------------------------------------------ DuckDB
    @property
    def catalog_path(self) -> Path:
        return self.root / "catalog.duckdb"

    def refresh_catalog(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(self.catalog_path)) as con:
            for table in ("bars", "actions"):
                glob = (self.root / table / "*" / "data.parquet").as_posix()
                if list((self.root / table).glob("*/data.parquet")):
                    con.execute(
                        f"CREATE OR REPLACE VIEW {table} AS "
                        f"SELECT * FROM read_parquet('{glob}', hive_partitioning=false)"
                    )

    def query(self, sql: str) -> pd.DataFrame:
        """Consulta SQL de solo lectura sobre las vistas ``bars`` y ``actions``."""
        with duckdb.connect(str(self.catalog_path), read_only=True) as con:
            return con.execute(sql).df()
