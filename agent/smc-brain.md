# Fual SMC Brain — SMC_ONLY v1

Use this instruction file when the user requests SMC-only analysis or an SMC
Spot setup. Implementation: `src/brains/smc_brain.py`.

Read `docs/INDEPENDENT_BRAINS.md` for the shared input and risk contract.
Inherit the existing `src/smc.py` structure/liquidity/displacement detectors,
market normalization, native Binance closed-candle validator, risk engine and
execution guard. Do not require Wyckoff phases or a confluence score.

1. Verify symbol, Binance **Spot** source, interval and cutoff. Request at least
   301 native klines and validate exactly 300 consecutive closed candles.
2. Report confirmed pivots, current structure, CHoCH/BOS, liquidity and
   displacement. Right-side pivot confirmation must already be closed.
3. Latest close-confirmed structure event must be a bullish BOS. CHoCH alone,
   an OB touch or an FVG alone cannot trigger a buy. V1 supports BOS continuation;
   it labels a preceding bullish CHoCH when present. A sweep is supporting
   evidence, not mandatory for every continuation pattern.
4. Require a fresh/touched bullish OB causally tied to the latest BOS, or an
   open/partially mitigated displaced FVG within one bar of that BOS. Fully
   mitigated/invalidated zones are excluded.
5. Define SL beneath the confirmed protective low and entry zone, with a buffer.
   Target the nearest observed, untouched buy-side pool or unbroken swing high
   above entry. Do not invent a 2R target when structural targets are absent.
6. Apply the shared risk/cost and no-chase gates. A broken protective low
   invalidates the setup even if price later recovers. Bearish context means
   avoid new Spot buys; no short orders are supported by this brain.

Output: method/version, symbol, market, timeframe, source, data cutoff, exactly
300 closed bars, structure/events and their times, zone provenance, entry, SL,
observed target, gross/net estimated R:R, scenario sizing, status and blockers.
`BUY_READY` is a candidate at the last closed price, requiring live revalidation.

Example user request: “Chạy SMC_ONLY cho SOLUSDT H1 Spot.”
CLI: `python scripts/run_spot_brain.py --method smc --symbol SOLUSDT --interval 1h`
