"""CLI: ``aitrader-data ingest|check|query|splits``."""
from __future__ import annotations

import argparse
import logging
import sys

import pandas as pd

from data.config import load_config
from data.pipeline import ingest
from data.providers import get_provider
from data.quality import check
from data.splits import dev_splits, walk_forward
from data.store import ParquetStore


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aitrader-data")
    ap.add_argument("--config", default="config/data.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_in = sub.add_parser("ingest", help="descargar y guardar OHLCV diario")
    p_in.add_argument("--provider", default="yahoo", choices=["yahoo", "synthetic"])
    p_in.add_argument("--symbols", nargs="*")
    p_in.add_argument("--start")
    sub.add_parser("check", help="control de calidad de lo almacenado")
    p_q = sub.add_parser("query", help="SQL sobre las vistas DuckDB bars/actions")
    p_q.add_argument("sql")
    p_s = sub.add_parser("splits", help="mostrar particiones temporales")
    p_s.add_argument("--symbol", default="SPY")
    p_s.add_argument("--train-size", type=int, default=756, help="sesiones de train por pliegue (~3 años)")
    p_s.add_argument("--test-size", type=int, default=126, help="sesiones de test por pliegue (~6 meses)")
    p_s.add_argument("--step", type=int, default=252, help="avance entre pliegues (~1 año)")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config(args.config)
    store = ParquetStore(cfg.storage_root)

    if args.cmd == "ingest":
        res = ingest(get_provider(args.provider), store, list(args.symbols or cfg.symbols),
                     pd.Timestamp(args.start) if args.start else cfg.start, qcfg=cfg.quality)
        failed = [r for r in res if r.error or (r.report and not r.report.ok)]
        for r in res:
            print(r.error if r.error else r.report.summary() if r.report else "")
            if r.n_revisions:
                print(f"  ! {r.n_revisions} revisiones retroactivas registradas")
        return 1 if failed else 0
    if args.cmd == "check":
        bad = 0
        for sym in store.symbols():
            rep = check(store.load(sym), store.load_actions(sym), cfg.quality)
            print(rep.summary())
            bad += not rep.ok
        return 1 if bad else 0
    if args.cmd == "query":
        print(store.query(args.sql).to_string())
        return 0
    if args.cmd == "splits":
        sess = store.load(args.symbol)["session"]
        f = dev_splits(sess, cfg.split)
        print(f"train      {f.train.min().date()} → {f.train.max().date()} ({len(f.train)})")
        print(f"validation {f.test.min().date()} → {f.test.max().date()} ({len(f.test)})")
        print(f"OOS bloqueado: > {cfg.split.validation_end.date()} (no se muestra)")
        for i, wf in enumerate(walk_forward(sess, cfg.split, train_size=args.train_size, test_size=args.test_size,
                                            step=args.step)):
            print(f"wf{i:02d} train {wf.train.min().date()}→{wf.train.max().date()} "
                  f"test {wf.test.min().date()}→{wf.test.max().date()}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
