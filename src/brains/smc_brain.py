"""SMC-only Spot brain. Never calls Wyckoff, confluence or the shared scanner."""
from ..market_data import MarketData
from ..smc import analyze_smc
from ..thesis import PriceZone
from .common import BrainConfig, finalize, make_thesis, prepare

_FIELDS = {"1d": "daily", "4h": "four_hour", "1h": "one_hour", "15m": "fifteen_minute"}


def analyze(snapshot: dict, *, symbol: str, timeframe: str, as_of_ms: int,
            account_equity: float = 10_000.0, exposure_pct: float = 0.0,
            has_open_position: bool = False, cooldown_active: bool = False,
            config: BrainConfig | None = None, risk_config=None):
    cfg = config or BrainConfig()
    result, candles = prepare(snapshot, symbol=symbol, timeframe=timeframe,
                              as_of_ms=as_of_ms, method="SMC_ONLY", config=cfg)
    if not candles:
        return result
    market = MarketData(symbol, candles[-1].close, [], [], [], [])
    setattr(market, _FIELDS[timeframe], candles)
    analysis = analyze_smc(market, timeframe=timeframe)
    result.analysis = analysis.to_dict()
    if analysis.errors:
        result.status, result.errors = "DATA_UNAVAILABLE", list(analysis.errors)
        return result
    if analysis.bias == "BEARISH":
        result.status, result.blockers = "NO_TRADE", ["BEARISH_STRUCTURE_AVOID_NEW_SPOT_BUY"]
        return result
    if not analysis.events:
        result.blockers = ["WAIT_CLOSE_CONFIRMED_BULLISH_BOS"]
        return result
    event = analysis.events[-1]
    if event.direction != "BULLISH" or event.kind != "BOS" or event.confirmation != "CLOSE":
        result.blockers = ["CHOCH_ALONE_IS_NOT_BUY_READY_WAIT_BOS"]
        return result
    # Every entry zone must be causally tied to the latest BOS/displacement.
    zones = []
    for block in analysis.order_blocks:
        if (block.direction == "BULLISH" and block.source_event_index == event.index
                and block.status in {"FRESH", "TOUCHED"}):
            zones.append((block.lower, block.upper, block.source_event_index, block.kind))
    for gap in analysis.fair_value_gaps:
        if (gap.direction == "BULLISH" and gap.status in {"OPEN", "PARTIALLY_MITIGATED"}
                and event.index - 1 <= gap.index <= event.index + 1):
            zones.append((gap.lower, gap.upper, max(event.index, gap.index), gap.kind))
    if not zones:
        result.blockers = ["WAIT_ACTIVE_BOS_LINKED_OB_OR_FVG_WITH_DISPLACEMENT"]
        return result
    # Prefer the most recently confirmed entry evidence; OB wins ties.
    lower, upper, index, source = max(zones, key=lambda z: (z[2], z[3].endswith("OB")))
    lows = [s for s in analysis.swings if s.kind == "LOW"
            and s.index < event.index and s.confirmed_index <= event.index]
    if not lows:
        result.blockers = ["NO_CONFIRMED_PROTECTIVE_LOW"]
        return result
    protective = max(lows, key=lambda s: s.index)
    stop = min(lower, protective.price) * (1 - cfg.stop_buffer_pct / 100)
    zone = PriceZone(lower, upper, (lower + upper) / 2, source)
    if any(c.low <= protective.price for c in candles[event.index + 1:]):
        result.status, result.blockers = "INVALIDATED", ["PROTECTIVE_LOW_BREACHED_AFTER_BOS"]
        return result
    targets = []
    for pool in analysis.liquidity_pools:
        confirmed = pool.confirmed_index
        if (pool.side == "BUY_SIDE" and pool.level > upper and 0 <= confirmed <= index
                and not any(c.high >= pool.level for c in candles[confirmed + 1:])):
            targets.append((pool.level, "Observed unswept buy-side liquidity"))
    for swing in analysis.swings:
        if (swing.kind == "HIGH" and swing.price > upper and 0 <= swing.confirmed_index <= index
                and not any(c.high >= swing.price for c in candles[swing.confirmed_index + 1:])):
            targets.append((swing.price, "Observed unbroken confirmed swing high"))
    if not targets:
        result.blockers = ["NO_UNTOUCHED_STRUCTURAL_TARGET_ABOVE_ENTRY"]
        return result
    target, reason = min(targets, key=lambda t: t[0])
    reversal = any(e.kind == "CHOCH" and e.direction == "BULLISH"
                   and protective.index <= e.index < event.index for e in analysis.events)
    trigger = "Bullish CHoCH → BOS → displacement zone" if reversal else "Bullish BOS continuation → displacement zone"
    thesis = make_thesis(symbol, zone=zone, stop=stop, target=target,
                         target_reason=reason, trigger=trigger,
                         rationale=[analysis.interpretation, "SMC evidence only; no Wyckoff vote."])
    return finalize(result, candles, thesis, index, account_equity=account_equity,
                    exposure_pct=exposure_pct, has_open_position=has_open_position,
                    cooldown_active=cooldown_active, config=cfg, risk_config=risk_config)
