# Independent Wyckoff and SMC Spot brains

Two standalone decision pipelines inherit the original project. They share
infrastructure but neither votes on the other's setup. The original combined
orchestrator and its default behavior remain available.

| Mode | Instructions | Executable entry point | Required strategy approval |
|---|---|---|---|
| WYCKOFF_ONLY | [Wyckoff brain](../agent/wyckoff-brain.md) | `src.brains.wyckoff_brain.analyze` | Wyckoff only |
| SMC_ONLY | [SMC brain](../agent/smc-brain.md) | `src.brains.smc_brain.analyze` | SMC only |
| COMBINED | [Original instructions](../agent/agent-instructions.md) | `src.orchestrator.analyze_symbol` | Original Wyckoff + SMC confluence |

## Inherited foundations

- Wyckoff: `src/wyckoff.py`; SMC: `src/smc.py` (including pivot confirmation).
- Native Binance kline validation: pure `validate_closed_klines` extracted from
  the existing public-data collector; identical checks reused for Spot input.
- `normalize_klines`, `TradeThesis`/`PriceZone`, `evaluate_risk` and
  `build_execution_intent` are reused, not duplicated.
- Single-method paths bypass the combined scanner, confluence and thesis builder,
  which require both methods. The shared data/risk/entry gates still apply.

These v1 brains emit **Spot long candidates only**. Futures input is rejected;
Futures analysis still uses the original explicit Futures pipeline. DCA,
automatic watchlist scheduling, account discovery and exchange orders are not
part of this change. No existing publishing or scheduling setup is modified.

## Run now

GitHub → Actions → **Independent Spot Brains** → Run workflow → choose symbol,
method and interval. Download the `independent-spot-brains` JSON artifact. This
manual workflow reads public Spot data and needs no API key. A network failure
or invalid data produces DATA_UNAVAILABLE and a failed run with a report.

```bash
python scripts/run_spot_brain.py --method wyckoff --symbol BTCUSDT --interval 4h
python scripts/run_spot_brain.py --method smc --symbol SOLUSDT --interval 1h
python scripts/run_spot_brain.py --method both --symbol BNBUSDT --interval 1h --output reports/bnb-brains.json
```

`both` returns two independent reports; it does not route through COMBINED or
increase capital. Different timeframes can be requested in separate runs.

## Inject Binance MCP data

Save native klines with an explicit metadata envelope (the short example below
only illustrates shape; execution requires 300 closed bars):

```json
{
  "symbol": "BTCUSDT",
  "market": "SPOT",
  "interval": "1h",
  "source": "BINANCE_MCP_SPOT_KLINES",
  "klines": [[0, "100", "102", "99", "101", "1000", 3599999]]
}
```

```bash
python scripts/run_spot_brain.py --method both --symbol BTCUSDT --interval 1h --input snapshot.json
```

For historical analysis, pass `--as-of-ms <UTC milliseconds>`. Without it, the
cutoff is now, so old snapshots correctly fail freshness checks. Source and market
metadata are caller assertions for injected input; the producer must verify the
actual endpoint, symbol and interval. Native kline rows themselves contain no
symbol or market identifier. Public acquisition fixes `/api/v3/klines` on the
Binance public Spot host; it does not use USD-M candles as Spot evidence.

Both APIs accept explicit `account_equity`, `exposure_pct`, `has_open_position`,
`cooldown_active`, optional `BrainConfig`, and optional inherited `RiskConfig`.
CLI defaults to a **hypothetical** NAV of 10,000 USDT and zero exposure; it does
not read the user's account. Use `--equity`, `--exposure-pct`,
`--has-open-position` and `--cooldown-active` to supply actual review context.

## Common gates and outputs

- Default: exactly 300 closed bars, request 305 publicly. Validate monotonic
  timestamps, interval alignment and close time, no gaps in the selected window,
  finite positive OHLC, valid high/low, nonnegative volume and latest expected bar.
  Close equal to cutoff is eligible; running/future bars are excluded.
- Supports 15m/1h/4h/1d. Wyckoff reuses the original 30-bar detector by projecting
  the selected interval onto its historical `four_hour` slot; it does **not**
  pretend H1 candles are H4. The report retains the actual interval. This is
  single-timeframe evidence; it makes no uncomputed D1/H4 alignment claim.
- Latest closed candle close is the reference price, not a live quote. A final
  live price, fill estimate and account refresh are necessary before manual use.
- Defaults: 0.5% NAV risk, 20% position cap, 60% total exposure cap, 8% maximum
  stop distance, minimum estimated net R:R 2, setup age at most 6 selected bars,
  stop buffer 0.1%, fee 0.1% and slippage 0.05% on each leg. These are configurable
  research assumptions; actual fees and slippage can differ.
- R:R and sizing use the worst allowed long entry (zone upper bound), entry+exit
  costs, and inherited exposure limits. No entry outside the zone is BUY_READY.
- A stop breach after confirmation invalidates the setup even after recovery.
  Already-traded targets, stale setups, missing evidence and depleted exposure
  block new candidates. No averaging down or automatic DCA conversion occurs.
- Output states: DATA_UNAVAILABLE, NO_TRADE, WATCH, INVALIDATED, BLOCKED, BUY_READY.
  Method/version, source/cutoff, events, thesis and guards are serialized.
- BUY_READY means all modeled gates pass for human review. The execution field is
  always READ_ONLY_NO_ORDERS. There are no API credentials, signing or order calls.

Two BUY_READY reports on the same symbol represent one position review, never
two allocations. The caller supplies existing-position/exposure state for both.
The brains are stateless: a durable alert/portfolio coordinator is future work.

## Validation and limits

Run `python -m pytest -q` and `python scripts/run_real_btc_fixture.py`.
Tests cover real engine integration on labeled **synthetic** patterns, independence,
closed-candle timing and prefix invariance, corrupt/mismatched/stale input, costs,
no chase, invalidated/expired setups and duplicate-position guards. Existing
combined-engine regression tests remain in the suite.

Heuristic detections, confidence scores and measured-move targets are not win
probabilities or proven edges. Neither standalone strategy has a separate
out-of-sample profitability result from this change. Existing replay/backtest
still uses the original combined orchestrator; do not label its historical
performance as WYCKOFF_ONLY or SMC_ONLY performance.
