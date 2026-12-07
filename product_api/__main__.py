"""``python -m product_api [--puerto 8765]``: arranca la API local (solo en 127.0.0.1)."""

from __future__ import annotations

import argparse
import sys

from product_api.app import create_app


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m product_api", description="API local de AI Trader (S6)")
    parser.add_argument("--puerto", type=int, default=8765)
    args = parser.parse_args()
    try:
        import uvicorn  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        print('falta uvicorn: pip install -e ".[api]"', file=sys.stderr)
        return 2
    uvicorn.run(create_app(), host="127.0.0.1", port=args.puerto)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
