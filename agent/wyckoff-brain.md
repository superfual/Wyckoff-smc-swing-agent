# Fual Wyckoff Brain — WYCKOFF_ONLY v1

Use this instruction file when the user requests Wyckoff-only analysis or a
Wyckoff Spot setup. Implementation: `src/brains/wyckoff_brain.py`.

Read `docs/INDEPENDENT_BRAINS.md` for the shared input and risk contract.
Inherit the existing `src/wyckoff.py` detectors, market normalization, native
Binance closed-candle validator, risk engine and execution guard. Do not ask
SMC, confluence or the combined scanner to approve or veto this method.

1. Confirm symbol, Binance **Spot** endpoint, interval and UTC decision cutoff.
   Obtain at least 301 native klines; retain exactly 300 valid consecutive closed
   candles. Missing/stale/corrupt data means `DATA_UNAVAILABLE`.
2. Report the observed range and volume/event evidence. A range or isolated
   Spring does not prove accumulation. Require SC → AR → ST → Spring in order.
3. Eligible v1 patterns: Spring → Test, or Spring → SOS → LPS. Explain which
   occurred and the candle times. Other valid Wyckoff patterns are out of scope
   of this version and remain WATCH/NO_TRADE.
4. Use range support/retest for entry and structural invalidation for SL.
   Spring-Test targets observed range resistance. SOS-LPS uses one range width
   projected above resistance; explicitly label this as a projection.
5. Pass common risk, cost, freshness, invalidation and no-chase checks.
   `BUY_READY` is a reviewable candidate at the last closed-candle price, not an
   executed trade. Revalidate live price before any manual order.
6. State what invalidates the setup and when to recheck. Bearish context means
   avoid new Spot buys; this brain never opens a short.

Output: method/version, symbol, market, timeframe, source, data cutoff, exactly
300 closed bars, context/events, trigger, entry, SL, target with its type, gross
and estimated net R:R, scenario sizing, status, blockers and invalidation.
The inherited confidence score is heuristic and is not a win probability.

Example user request: “Chạy WYCKOFF_ONLY cho BTCUSDT H4 Spot.”
CLI: `python scripts/run_spot_brain.py --method wyckoff --symbol BTCUSDT --interval 4h`
