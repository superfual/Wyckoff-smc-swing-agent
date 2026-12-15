"""Shared data, thesis, risk and execution contracts; no strategy voting."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from math import isfinite
import re

from ..binance_public_futures import INTERVAL_MS, validate_closed_klines
from ..execution import ExecutionConfig, build_execution_intent
from ..market_data import Candle, normalize_klines
from ..risk import RiskConfig, evaluate_risk
from ..thesis import PriceZone, TradeThesis


@dataclass(frozen=True)
class BrainConfig:
    candle_count: int = 300
    max_setup_age_bars: int = 6
    stop_buffer_pct: float = 0.1
    fee_pct_per_side: float = 0.1
    slippage_pct_per_side: float = 0.05

    def __post_init__(self):
        if type(self.candle_count) is not int or not 30 <= self.candle_count <= 990:
            raise ValueError("INVALID_BRAIN_HISTORY")
        if type(self.max_setup_age_bars) is not int or self.max_setup_age_bars < 0:
            raise ValueError("INVALID_SETUP_AGE")
        values = (self.stop_buffer_pct, self.fee_pct_per_side, self.slippage_pct_per_side)
        if not all(isfinite(v) and 0 <= v < 5 for v in values):
            raise ValueError("INVALID_BRAIN_COSTS_OR_BUFFER")


@dataclass
class BrainDecision:
    method: str
    symbol: str
    timeframe: str
    status: str
    data: dict = field(default_factory=dict)
    analysis: dict | None = None
    thesis: TradeThesis | None = None
    risk: dict | None = None
    execution_intent: dict | None = None
    net_reward_risk: float | None = None
    blockers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    execution: str = "READ_ONLY_NO_ORDERS"
    version: str = "1.0"

    def to_dict(self):
        return asdict(self)


def prepare(snapshot: dict, *, symbol: str, timeframe: str, as_of_ms: int,
            method: str, config: BrainConfig) -> tuple[BrainDecision, list[Candle]]:
    result = BrainDecision(method, symbol, timeframe, "DATA_UNAVAILABLE")
    try:
        if not isinstance(snapshot, dict):
            raise ValueError("INVALID_SNAPSHOT_ENVELOPE")
        if not re.fullmatch(r"[A-Z0-9]{2,24}USDT", symbol):
            raise ValueError("INVALID_SYMBOL")
        if timeframe not in INTERVAL_MS:
            raise ValueError("INVALID_TIMEFRAME")
        if snapshot.get("symbol") != symbol:
            raise ValueError("SYMBOL_MISMATCH")
        if snapshot.get("market") != "SPOT":
            raise ValueError("SPOT_DATA_REQUIRED")
        if snapshot.get("interval") != timeframe:
            raise ValueError("INTERVAL_MISMATCH")
        if not isinstance(snapshot.get("source"), str) or not snapshot["source"].strip():
            raise ValueError("SOURCE_REQUIRED")
        rows = validate_closed_klines(snapshot.get("klines"), timeframe,
                                      config.candle_count, now_ms=as_of_ms)
        candles = normalize_klines(rows)
        result.data = {
            "source": snapshot["source"], "market": "SPOT", "as_of_ms": as_of_ms,
            "closed_candles": len(candles), "last_open_ms": candles[-1].timestamp,
            "last_close_ms": int(rows[-1][6]), "reference_price": candles[-1].close,
            "reference_type": "LAST_CLOSED_CANDLE_CLOSE",
            "provenance": "CALLER_DECLARED_METADATA; FETCHER_MUST_VERIFY_ENDPOINT",
        }
        result.status = "WATCH"
        return result, candles
    except (ValueError, RuntimeError, TypeError, OverflowError) as exc:
        result.errors = [str(exc)]
        return result, []


def make_thesis(symbol: str, *, zone: PriceZone, stop: float, target: float,
                target_reason: str, trigger: str, rationale: list[str]) -> TradeThesis:
    return TradeThesis(symbol, "READY", "LONG", 0.0, zone, stop, target,
                       target_reason, trigger, [], rationale,
                       "Single-method heuristic candidate; confidence is not a win probability.", [])


def finalize(result: BrainDecision, candles: list[Candle], thesis: TradeThesis,
             setup_index: int, *, account_equity: float, exposure_pct: float,
             has_open_position: bool, cooldown_active: bool, config: BrainConfig,
             risk_config: RiskConfig | None) -> BrainDecision:
    """Apply inherited guards at worst allowed entry, including estimated costs."""
    result.thesis = thesis
    age = len(candles) - 1 - setup_index
    zone, stop, target = thesis.entry_zone, thesis.invalidation_level, thesis.target_level
    assert zone is not None and stop is not None and target is not None
    result.data["setup_age_bars"] = age
    result.data["setup_event_open_ms"] = candles[setup_index].timestamp
    if any(c.low <= stop for c in candles[setup_index + 1:]):
        result.status = "INVALIDATED"
        result.blockers = ["STOP_BREACHED_AFTER_SETUP"]
        return result
    if any(c.high >= target for c in candles[setup_index + 1:]):
        result.status = "NO_TRADE"
        result.blockers = ["TARGET_ALREADY_TRADED_AFTER_SETUP"]
        return result
    if age > config.max_setup_age_bars:
        result.status = "NO_TRADE"
        result.blockers = ["STALE_SETUP"]
        return result
    if (not all(isfinite(x) for x in (stop, zone.lower, zone.upper, target))
            or not (0 < stop < zone.lower <= zone.upper < target)):
        result.status = "BLOCKED"
        result.blockers = ["INVALID_LONG_GEOMETRY"]
        return result
    cfg = replace(risk_config or RiskConfig(risk_per_trade_pct=0.5), trading_mode="SPOT")
    numeric = (account_equity, exposure_pct, cfg.risk_per_trade_pct, cfg.max_position_pct,
               cfg.max_portfolio_exposure_pct, cfg.min_reward_risk, cfg.max_stop_distance_pct)
    if not all(isfinite(x) for x in numeric):
        result.status = "BLOCKED"
        result.errors = ["NONFINITE_RISK_INPUT"]
        return result
    entry = zone.upper
    cost_rate = (config.fee_pct_per_side + config.slippage_pct_per_side) / 100
    downside = entry - stop + (entry + stop) * cost_rate
    upside = target - entry - (entry + target) * cost_rate
    result.net_reward_risk = round(upside / downside, 6)
    conservative = replace(thesis, entry_zone=PriceZone(entry, entry, entry, zone.source))
    risk = evaluate_risk(conservative, account_equity, exposure_pct, config=cfg)
    if risk.decision != "NO_TRADE" and not risk.errors:
        # Size for stop loss INCLUDING costs, keeping inherited exposure caps.
        quote = min(risk.position_size_quote, risk.risk_budget * entry / downside)
        risk.position_size_quote = quote
        risk.position_size_units = quote / entry
        risk.projected_exposure_pct = exposure_pct + quote / account_equity * 100
    result.risk = risk.to_dict()
    if upside <= 0 or result.net_reward_risk < cfg.min_reward_risk:
        result.status = "BLOCKED"
        result.blockers = ["NET_REWARD_RISK_BELOW_MINIMUM"]
        return result
    intent = build_execution_intent(
        thesis, risk, candles[-1].close, bars_since_thesis=age,
        has_open_position=has_open_position, cooldown_active=cooldown_active,
        config=ExecutionConfig(max_chase_pct=0.0, max_thesis_age_bars=config.max_setup_age_bars),
    )
    result.execution_intent = intent.to_dict()
    result.errors = list(risk.errors) + list(intent.errors)
    result.blockers = list(intent.blockers)
    if intent.allowed and not result.errors:
        result.status = "BUY_READY"
    elif intent.state == "WAITING":
        result.status = "WATCH"
    elif any("chasing" in b for b in intent.blockers):
        result.status = "WATCH"
        result.blockers.append("NO_CHASE_WAIT_FOR_RETRACE")
    else:
        result.status = "BLOCKED"
    return result
