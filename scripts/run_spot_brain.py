"""Run independent Spot brains using an MCP JSON snapshot or public Spot data."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.binance_public_futures import INTERVAL_MS, _read_public_json
from src.brains import smc_brain, wyckoff_brain
from src.brains.common import BrainConfig


def collect_spot_snapshot(symbol, timeframe, count=300):
    if not re.fullmatch(r"[A-Z0-9]{2,24}USDT", symbol) or timeframe not in INTERVAL_MS:
        raise ValueError("INVALID_SYMBOL_OR_INTERVAL")
    rows = _read_public_json("https://data-api.binance.vision/api/v3/klines?" + urlencode(
        {"symbol": symbol, "interval": timeframe, "limit": count + 5}))
    return {"symbol": symbol, "market": "SPOT", "interval": timeframe,
            "source": "BINANCE_SPOT_PUBLIC_API", "klines": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=["wyckoff", "smc", "both"], required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", choices=list(INTERVAL_MS), default="1h")
    parser.add_argument("--input", type=Path, help="Native Binance klines plus source metadata JSON")
    parser.add_argument("--as-of-ms", type=int, help="Explicit historical cutoff; default is now")
    parser.add_argument("--equity", type=float, default=10_000.0, help="Scenario NAV; not an account lookup")
    parser.add_argument("--exposure-pct", type=float, default=0.0)
    parser.add_argument("--has-open-position", action="store_true")
    parser.add_argument("--cooldown-active", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    symbol = args.symbol.strip().upper()
    cfg = BrainConfig()
    try:
        snapshot = json.loads(args.input.read_text(encoding="utf-8")) if args.input else collect_spot_snapshot(symbol, args.interval)
        cutoff = args.as_of_ms if args.as_of_ms is not None else int(time.time() * 1000)
        methods = ["wyckoff", "smc"] if args.method == "both" else [args.method]
        decisions = [(wyckoff_brain if method == "wyckoff" else smc_brain).analyze(
            snapshot, symbol=symbol, timeframe=args.interval, as_of_ms=cutoff,
            account_equity=args.equity, exposure_pct=args.exposure_pct,
            has_open_position=args.has_open_position, cooldown_active=args.cooldown_active,
            config=cfg).to_dict() for method in methods]
        result = {"execution": "READ_ONLY_NO_ORDERS", "decisions": decisions,
                  "allocation_rule": "ONE_SYMBOL_ONE_REVIEW; BOTH_SIGNALS_DO_NOT_DOUBLE_CAPITAL"}
        code = int(any(d["status"] == "DATA_UNAVAILABLE" or d["errors"] for d in decisions))
    except (ValueError, RuntimeError, OSError, TypeError) as exc:
        result = {"status": "DATA_UNAVAILABLE", "errors": [str(exc)], "execution": "READ_ONLY_NO_ORDERS"}
        code = 1
    rendered = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
