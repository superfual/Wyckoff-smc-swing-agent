"""Wyckoff-only Spot brain. Never calls SMC, confluence or the shared scanner."""
from ..binance_public_futures import INTERVAL_MS
from ..market_data import MarketData
from ..thesis import PriceZone
from ..wyckoff import analyze_wyckoff
from .common import BrainConfig, finalize, make_thesis, prepare


def analyze(snapshot: dict, *, symbol: str, timeframe: str, as_of_ms: int,
            account_equity: float = 10_000.0, exposure_pct: float = 0.0,
            has_open_position: bool = False, cooldown_active: bool = False,
            config: BrainConfig | None = None, risk_config=None):
    cfg = config or BrainConfig()
    result, candles = prepare(snapshot, symbol=symbol, timeframe=timeframe,
                              as_of_ms=as_of_ms, method="WYCKOFF_ONLY", config=cfg)
    if not candles:
        return result
    # Inherited detector is timeframe-agnostic internally but historically reads
    # MarketData.four_hour. This private projection contains ONLY selected bars.
    market = MarketData(symbol, candles[-1].close, [], candles, [], [])
    analysis = analyze_wyckoff(market)
    result.analysis = analysis.to_dict()
    for event in result.analysis["events"]:
        event["open_time_ms"] = candles[event["index"]].timestamp
        event["close_time_ms"] = event["open_time_ms"] + INTERVAL_MS[timeframe] - 1
    if analysis.errors:
        result.status, result.errors = "DATA_UNAVAILABLE", list(analysis.errors)
        return result
    if analysis.bias == "DISTRIBUTION":
        result.status, result.blockers = "NO_TRADE", ["DISTRIBUTION_AVOID_NEW_SPOT_BUY"]
        return result
    r = analysis.trading_range
    if analysis.bias != "ACCUMULATION" or r is None:
        result.status, result.blockers = "NO_TRADE", ["NO_CONFIRMED_ACCUMULATION_CONTEXT"]
        return result
    # Require ordered context; a lone spring is not an accumulation campaign.
    chain = []
    after = -1
    for code in ("SC", "AR", "ST", "SPRING"):
        matches = [e for e in analysis.events if e.code == code and e.index > after]
        if not matches:
            result.blockers = ["WAIT_ORDERED_SC_AR_ST_SPRING"]
            return result
        event = min(matches, key=lambda e: e.index)
        chain.append(event)
        after = event.index
    spring = chain[-1]
    width = r.resistance - r.support
    candidates = []
    for sos in (e for e in analysis.events if e.code == "SOS" and e.index > spring.index):
        for lps in (e for e in analysis.events if e.code == "LPS" and e.index > sos.index):
            lower = max(r.resistance, lps.price)
            upper = lower + min(width * 0.15, lower * 0.005)
            stop = min(lps.price, r.resistance) * (1 - cfg.stop_buffer_pct / 100)
            zone = PriceZone(lower, upper, (lower + upper) / 2, "WYCKOFF_SOS_LPS_RETEST")
            candidates.append((lps.index, zone, stop, r.resistance + width,
                               "Projected one-range measured move; not observed resistance",
                               "SC → AR → ST → Spring → SOS → LPS"))
    for test in (e for e in analysis.events if e.code == "TEST" and e.index > spring.index):
        lower, upper = r.support, r.support + width * 0.20
        zone = PriceZone(lower, upper, (lower + upper) / 2, "WYCKOFF_SPRING_TEST")
        candidates.append((test.index, zone, spring.price * (1 - cfg.stop_buffer_pct / 100),
                           r.resistance, "Observed trading-range resistance",
                           "SC → AR → ST → Spring → Test"))
    if not candidates:
        result.blockers = ["WAIT_POST_SPRING_TEST_OR_SOS_LPS"]
        return result
    index, zone, stop, target, target_reason, trigger = max(candidates, key=lambda c: c[0])
    if any(c.low <= spring.price for c in candles[spring.index + 1:index + 1]):
        result.status, result.blockers = "INVALIDATED", ["SPRING_LOW_BREACHED_BEFORE_CONFIRMATION"]
        return result
    # Do not recycle an old spring after a newer bearish expansion.
    if any(e.code in {"SOW", "LPSY"} and e.index > index for e in analysis.events):
        result.status, result.blockers = "INVALIDATED", ["LATER_WYCKOFF_WEAKNESS"]
        return result
    thesis = make_thesis(symbol, zone=zone, stop=stop, target=target,
                         target_reason=target_reason, trigger=trigger,
                         rationale=[analysis.interpretation, "Wyckoff evidence only; no SMC vote."])
    return finalize(result, candles, thesis, index, account_equity=account_equity,
                    exposure_pct=exposure_pct, has_open_position=has_open_position,
                    cooldown_active=cooldown_active, config=cfg, risk_config=risk_config)
