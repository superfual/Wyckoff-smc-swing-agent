"""Behavioral contracts for single-method Spot analysis and capital gates."""
from dataclasses import replace
from unittest.mock import patch
import json
import subprocess
import sys

import pytest

from src.brains import smc_brain, wyckoff_brain
from src.brains.common import BrainConfig
from src.binance_public_futures import validate_closed_klines
from src.smc import SMCAnalysis, OrderBlock, StructureEvent, SwingPoint
from src.wyckoff import TradingRange, WyckoffAnalysis, WyckoffEvent

D = 3_600_000


def snapshot():
    rows = [[i * D, 100, 100.8, 99.5, 100.2, 1000, (i + 1) * D - 1] for i in range(301)]
    return {"symbol": "BTCUSDT", "market": "SPOT", "interval": "1h",
            "source": "SYNTHETIC_TEST_NOT_LIVE", "klines": rows}


def wyckoff_evidence():
    events = [WyckoffEvent(code, i, price, 80, "fixture") for code, i, price in
              [("SC", 275, 98), ("AR", 278, 108), ("ST", 280, 100),
               ("SPRING", 290, 98.5), ("TEST", 297, 100)]]
    return WyckoffAnalysis("BTCUSDT", "ACCUMULATION", "C", 80,
                           TradingRange(100, 112, 106, 12, 270, 299, 80, 3, 3),
                           events, "Synthetic ordered accumulation", [])


def smc_evidence():
    low = SwingPoint("LOW", 290, 290 * D, 99, 2, 292)
    high = SwingPoint("HIGH", 280, 280 * D, 108, 2, 282)
    bos = StructureEvent("BOS", "BULLISH", 297, 297 * D, 101, 285, 100.5, "CLOSE")
    block = OrderBlock("BULLISH_OB", "BULLISH", 296, 296 * D, 100, 100.5,
                       100.25, "BOS", 297, 1.5, "TOUCHED", 299)
    return SMCAnalysis("BTCUSDT", "1h", "BULLISH", "BULLISH_CONTINUATION",
                       [high, low], [bos], [], [], [], [block], high, low, "Synthetic BOS", [])


def run(method, feed=None, **kwargs):
    module = wyckoff_brain if method == "wyckoff" else smc_brain
    name = "analyze_wyckoff" if method == "wyckoff" else "analyze_smc"
    evidence = wyckoff_evidence() if method == "wyckoff" else smc_evidence()
    with patch.object(module, name, return_value=evidence):
        return module.analyze(feed or snapshot(), symbol="BTCUSDT", timeframe="1h",
                              as_of_ms=300 * D, **kwargs)


@pytest.mark.parametrize("method", ["wyckoff", "smc"])
def test_each_method_can_buy_without_other_method_or_confluence(method):
    opposite = "src.smc.analyze_smc" if method == "wyckoff" else "src.wyckoff.analyze_wyckoff"
    with patch(opposite, side_effect=AssertionError("opposite method called")), \
         patch("src.confluence.analyze_confluence", side_effect=AssertionError("confluence called")), \
         patch("src.scanner.scan_market", side_effect=AssertionError("combined scanner called")):
        result = run(method)
    assert result.status == "BUY_READY", result.to_dict()
    assert result.data["closed_candles"] == 300
    assert result.data["reference_price"] == 100.2
    assert result.execution == "READ_ONLY_NO_ORDERS"
    assert result.net_reward_risk >= 2
    assert result.execution_intent["allowed"]
    assert result.risk["risk_budget"] == 50
    json.dumps(result.to_dict(), allow_nan=False)


@pytest.mark.parametrize("method", ["wyckoff", "smc"])
def test_live_future_candle_is_dropped_and_future_append_does_not_change_decision(method):
    base = snapshot()
    expected = run(method, base).to_dict()
    base["klines"].append([301 * D, 100, 900, 1, 400, 1000, 302 * D - 1])
    assert run(method, base).to_dict() == expected


@pytest.mark.parametrize("field,value,error", [
    ("market", "FUTURES", "SPOT_DATA_REQUIRED"),
    ("symbol", "ETHUSDT", "SYMBOL_MISMATCH"),
    ("interval", "4h", "INTERVAL_MISMATCH"),
    ("source", "", "SOURCE_REQUIRED"),
])
def test_metadata_mismatch_blocks_both(field, value, error):
    feed = snapshot()
    feed[field] = value
    for method in ("wyckoff", "smc"):
        result = run(method, feed)
        assert result.status == "DATA_UNAVAILABLE"
        assert error in result.errors
        assert result.thesis is None


@pytest.mark.parametrize("mutation", ["gap", "duplicate", "nan", "negative_volume", "bad_ohlc", "stale", "short", "bad_close"])
def test_invalid_ohlcv_or_history_never_reaches_strategy(mutation):
    feed = snapshot()
    rows = feed["klines"]
    if mutation == "gap": rows.pop(150)
    if mutation == "duplicate": rows[150] = list(rows[149])
    if mutation == "nan": rows[150][4] = float("nan")
    if mutation == "negative_volume": rows[150][5] = -1
    if mutation == "bad_ohlc": rows[150][2] = 98
    if mutation == "stale": rows.pop(299)
    if mutation == "short": del rows[:5]
    if mutation == "bad_close": rows[150][6] += 1
    for module, name in [(wyckoff_brain, "analyze_wyckoff"), (smc_brain, "analyze_smc")]:
        with patch.object(module, name, side_effect=AssertionError("must validate first")):
            result = module.analyze(feed, symbol="BTCUSDT", timeframe="1h", as_of_ms=300 * D)
        assert result.status == "DATA_UNAVAILABLE"


def test_close_equal_to_cutoff_is_closed_but_next_millisecond_is_not_required():
    feed = snapshot()
    closed = validate_closed_klines(feed["klines"], "1h", 300, now_ms=300 * D - 1)
    assert closed[-1][0] == 299 * D


@pytest.mark.parametrize("method", ["wyckoff", "smc"])
def test_no_chase_and_no_duplicate_position(method):
    feed = snapshot()
    feed["klines"][299][2] = 105
    feed["klines"][299][4] = 104
    result = run(method, feed)
    assert result.status == "WATCH"
    assert "NO_CHASE_WAIT_FOR_RETRACE" in result.blockers
    assert run(method, has_open_position=True).status == "BLOCKED"
    assert run(method, cooldown_active=True).status == "BLOCKED"


@pytest.mark.parametrize("method", ["wyckoff", "smc"])
def test_stopped_setup_cannot_reappear_when_price_recovers(method):
    feed = snapshot()
    feed["klines"][298][3] = 97
    assert run(method, feed).status == "INVALIDATED"


@pytest.mark.parametrize("method", ["wyckoff", "smc"])
def test_expired_and_nonfinite_risk_inputs_block(method):
    assert run(method, config=BrainConfig(max_setup_age_bars=1)).status == "NO_TRADE"
    assert run(method, account_equity=float("nan")).status == "BLOCKED"
    assert run(method, exposure_pct=60).status == "BLOCKED"


def test_fee_adjustment_can_block_otherwise_acceptable_geometry():
    assert run("smc").status == "BUY_READY"
    result = run("smc", config=BrainConfig(fee_pct_per_side=1.0, slippage_pct_per_side=0.5))
    assert result.status == "BLOCKED"
    assert result.blockers == ["NET_REWARD_RISK_BELOW_MINIMUM"]


def test_choc_alone_cannot_trigger_smc_buy():
    evidence = smc_evidence()
    evidence.events = [replace(evidence.events[0], kind="CHOCH")]
    with patch.object(smc_brain, "analyze_smc", return_value=evidence):
        result = smc_brain.analyze(snapshot(), symbol="BTCUSDT", timeframe="1h", as_of_ms=300 * D)
    assert result.status == "WATCH"
    assert result.thesis is None


def test_smc_rejects_mitigated_order_block_and_already_traded_target():
    for mutation in ("mitigated", "target_taken"):
        evidence = smc_evidence()
        feed = snapshot()
        if mutation == "mitigated":
            evidence.order_blocks = [replace(evidence.order_blocks[0], status="MITIGATED")]
        else:
            feed["klines"][298][2] = 109
        with patch.object(smc_brain, "analyze_smc", return_value=evidence):
            result = smc_brain.analyze(feed, symbol="BTCUSDT", timeframe="1h", as_of_ms=300 * D)
        assert result.status == "WATCH"
        assert result.thesis is None


def test_unmocked_engines_and_cli_on_flat_snapshot(tmp_path):
    feed = snapshot()
    for module in (wyckoff_brain, smc_brain):
        result = module.analyze(feed, symbol="BTCUSDT", timeframe="1h", as_of_ms=300 * D)
        assert result.status in {"WATCH", "NO_TRADE"}
        assert result.analysis is not None and not result.errors
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(feed))
    result = subprocess.run([sys.executable, "scripts/run_spot_brain.py", "--method", "both",
                             "--symbol", "BTCUSDT", "--input", str(path), "--as-of-ms", str(300 * D)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert [d["method"] for d in report["decisions"]] == ["WYCKOFF_ONLY", "SMC_ONLY"]
    assert report["execution"] == "READ_ONLY_NO_ORDERS"


def test_unmocked_wyckoff_inherits_original_accumulation_pattern():
    import runpy
    fixtures = runpy.run_path("tests/test_wyckoff.py")
    candle = fixtures["candle"]
    pattern = fixtures["make_accumulation_sequence"]()
    pattern.append(candle(25, 109.5, 110, 109.1, 109.3, 1000))
    bars = [candle(i, 99.5, 109, 91, 100, 1000) for i in range(274)]
    bars += [replace(c, timestamp=(i + 274) * 14_400_000) for i, c in enumerate(pattern)]
    feed = {"symbol": "BTCUSDT", "market": "SPOT", "interval": "4h", "source": "SYNTHETIC_TEST_NOT_LIVE",
            "klines": [[c.timestamp, c.open, c.high, c.low, c.close, c.volume,
                        c.timestamp + 14_400_000 - 1] for c in bars]}
    result = wyckoff_brain.analyze(feed, symbol="BTCUSDT", timeframe="4h", as_of_ms=300 * 14_400_000)
    assert result.status == "BUY_READY", result.to_dict()
    assert result.thesis.entry_zone.source == "WYCKOFF_SOS_LPS_RETEST"
    assert "Projected" in result.thesis.target_reason


def test_unmocked_smc_bos_retest_has_no_wyckoff_dependency():
    feed = snapshot()
    closes = [108,106,104,102,100,98,96,98,100,102,100,99,98,99,100,
              101,100,99,98,99,100,101,100,99,98.5,99,102,104,100,100]
    for i, close in enumerate(closes, 270):
        feed["klines"][i] = [i * D, close - .2, close + .6, close - .6, close, 1000, (i + 1) * D - 1]
    rows = feed["klines"]
    for index, field, value in [(270,2,110), (276,3,95), (279,2,103),
                                (282,3,97), (291,2,102), (294,3,97.8)]:
        rows[index][field] = value
    rows[295][1:6] = [100,100.2,98.5,99,900]
    rows[296][1:6] = [99,102.2,98.8,102,2000]
    rows[297][1:6] = [102,105,101.8,104,2000]
    rows[298][1:6] = [104,104.1,99.6,100,900]
    rows[299][1:6] = [100,100.4,99.6,100,900]
    with patch("src.wyckoff.analyze_wyckoff", side_effect=AssertionError("must not call")):
        result = smc_brain.analyze(feed, symbol="BTCUSDT", timeframe="1h", as_of_ms=300 * D)
    assert result.status == "BUY_READY", result.to_dict()
    assert result.thesis.entry_zone.source == "BULLISH_OB"
    assert result.thesis.target_level == 110


def test_bad_snapshot_envelope_and_fractional_timestamps_fail_closed():
    for module in (wyckoff_brain, smc_brain):
        result = module.analyze([], symbol="BTCUSDT", timeframe="1h", as_of_ms=300 * D)
        assert result.errors == ["INVALID_SNAPSHOT_ENVELOPE"]
    feed = snapshot()
    feed["klines"][150][0] += .5
    assert run("smc", feed).status == "DATA_UNAVAILABLE"
