"""Automated Verification Suite for Institutional Engine Audit & Corrections.

Covers all mandatory logic invariants:
1. Bullish market
2. Bearish market
3. Mixed timeframe market (MTF alignment < 90% on conflict)
4. Range market (Regime classification & elevated gates)
5. Liquidity sweep (sweep alone never auto-triggers without structure)
6. False breakout (wick-only breakoffs never emit BOS/CHoCH)
7. Valid FVG (displaced FVG vs non-displaced/filled FVG)
8. Invalid Order Block (mitigated/un-displaced OB rejected cleanly)
9. Price inside entry zone (consistent status + zero INSIDE/OUTSIDE contradiction)
10. Price outside entry zone
11. Candle confirmation missing
12. Conflicting MTF signals & non-contradictory why_rejected
13. Duplicate signal prevention & active paper-trade lock
14. Stale price & stale feed prevention
15. Confluence Score vs Trade Eligibility separation & Signal History logging
"""

import json
import threading
import time
import urllib.request
import unittest
from datetime import datetime, timezone

from forex.mtf import analyze_multi_timeframe
from forex.regime import detect_market_regime
from forex.smc import find_swings, detect_market_structure, detect_order_blocks, detect_fair_value_gaps, analyze_smc
from forex.liquidity import detect_liquidity_sweeps, analyze_liquidity
from forex.confluence import validate_entry_zones, evaluate_trade_eligibility
from forex.signals import evaluate_confluence_signal
from forex.observe import SignalStateManager, observe_pair, SIGNAL_STATE_MANAGER, get_signal_history
from forex.dashboard import DashboardServer, DashboardRequestHandler, HTML_TEMPLATE, PAPER_JOURNAL


def _bar(ts: int, o: float, h: float, l: float, c: float, vol: int = 1200) -> dict:
    return {
        "timestamp": ts,
        "time": ts,
        "open": round(o, 2),
        "high": round(h, 2),
        "low": round(l, 2),
        "close": round(c, 2),
        "volume": vol,
    }


def _build_trend_candles(n: int = 240, start: float = 3650.0, step: float = 0.45, base_ts: int = 1794800000) -> list:
    out = []
    p = start
    for i in range(n):
        o = p
        c = p + step
        hi = max(o, c) + abs(step) * 0.45 + 0.25
        lo = min(o, c) - abs(step) * 0.35 - 0.15
        out.append(_bar(base_ts + i * 300, o, hi, lo, c, 1200 + (i % 5) * 100))
        p = c
    return out


class TestEngineAuditCorrections(unittest.TestCase):
    def setUp(self):
        SIGNAL_STATE_MANAGER.reset()
        self.mgr = SignalStateManager()
        self.now_utc = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)  # Prime NY open UTC (Thursday)
        self.now_et = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

    def test_01_bullish_market_mtf_and_regime(self):
        candles = _build_trend_candles(n=240, start=3650.0, step=0.45)
        mtf = analyze_multi_timeframe(candles, "XAU/USD", base_interval="5m")
        reg = detect_market_regime(candles, symbol="XAU/USD")
        self.assertEqual(mtf["dominant_direction"], "BULLISH")
        self.assertEqual(mtf["htf_direction"], "BULLISH")
        self.assertEqual(mtf["etf_direction"], "BULLISH")
        self.assertFalse(mtf["contradiction_detected"])
        self.assertGreaterEqual(mtf["alignment_score"], 90.0)
        self.assertEqual(reg["regime_category"], "TRENDING")
        self.assertEqual(reg["direction"], "BULLISH")

    def test_02_bearish_market_mtf_and_regime(self):
        candles = _build_trend_candles(n=240, start=3850.0, step=-0.45)
        mtf = analyze_multi_timeframe(candles, "XAU/USD", base_interval="5m")
        reg = detect_market_regime(candles, symbol="XAU/USD")
        self.assertEqual(mtf["dominant_direction"], "BEARISH")
        self.assertEqual(mtf["htf_direction"], "BEARISH")
        self.assertEqual(mtf["etf_direction"], "BEARISH")
        self.assertFalse(mtf["contradiction_detected"])
        self.assertGreaterEqual(mtf["alignment_score"], 90.0)
        self.assertEqual(reg["regime_category"], "TRENDING")
        self.assertEqual(reg["direction"], "BEARISH")

    def test_03_mixed_timeframe_never_reports_90_percent_alignment(self):
        candles = _build_trend_candles(n=210, start=3600.0, step=0.50)
        last_c = candles[-1]["close"]
        last_ts = candles[-1]["timestamp"]
        # Sharp 25-bar short-term drop opposing H4/H1 trend -> M15/M5 turn BEARISH
        for k in range(1, 26):
            o = last_c
            c = o - 1.40
            candles.append(_bar(last_ts + k * 300, o, o + 0.30, c - 0.30, c, 1800))
            last_c = c
        mtf = analyze_multi_timeframe(candles, "XAU/USD", base_interval="5m")
        self.assertTrue(mtf["has_conflicts"] or mtf["contradiction_detected"])
        self.assertLess(mtf["alignment_score"], 90.0, "Mixed/contradicting MTF must NEVER claim >= 90% alignment!")
        self.assertGreater(len(mtf["opposing_timeframes"]), 0)

    def test_04_range_market_classification_and_no_signal_floor(self):
        base_ts = int(self.now_utc.timestamp()) - 90 * 300
        ranging = []
        for i in range(90):
            phase = i % 4
            o = 3700.0 + (-0.6 if phase in (0, 1) else 0.6)
            c = 3700.0 + (0.4 if phase in (1, 2) else -0.4)
            ranging.append(_bar(base_ts + i * 300, o, 3701.8, 3698.2, c, 900))
        reg = detect_market_regime(ranging, symbol="XAU/USD")
        self.assertEqual(reg["regime_category"], "RANGE / CONSOLIDATION")
        self.assertTrue(reg["is_ranging"])
        self.assertGreaterEqual(reg["recommended_min_confluence"], 70)
        sig = evaluate_confluence_signal("XAU/USD", ranging, interval="5m", now_dt=self.now_utc)
        self.assertEqual(sig["action"], "NEUTRAL")

    def test_05_liquidity_sweep_alone_cannot_generate_signal(self):
        base_ts = int(self.now_utc.timestamp()) - 40 * 300
        candles = []
        # Flat range 3700..3706 with EQL at 3700.0; sweep candle dips to 3697.5 and reclaims 3700.5
        # without any bullish BOS/CHoCH structure or FVG/OB setup supporting BUY.
        for i in range(38):
            p = 3703.0 + (0.5 if i % 2 == 0 else -0.5)
            lo = 3700.0 if i in (8, 22) else p - 1.0
            candles.append(_bar(base_ts + i * 300, p, p + 1.2, lo, p, 900))
        candles.append(_bar(base_ts + 38 * 300, 3700.6, 3700.9, 3697.5, 3700.4, 1500))
        liq = analyze_liquidity(candles, "XAU/USD")
        self.assertTrue(liq["sweeps"]["has_bullish_sweep"])
        self.assertTrue(liq["sweeps"]["latest_sweep"]["requires_structure_confirmation"])
        sig = evaluate_confluence_signal("XAU/USD", candles, interval="5m", now_dt=self.now_utc)
        self.assertNotEqual(sig["action"], "BUY", "Sweep alone without structural confirmation must never fire BUY!")

    def test_06_false_breakout_wick_only_ignored_by_structure(self):
        base_ts = 1794800000
        candles = []
        # Build uptrend swings up to SH=3720.0, SL=3710.0, then a wick-only pierce above 3720 (high=3724, close=3718)
        for i in range(10):
            candles.append(_bar(base_ts + i * 300, 3705 + i, 3706 + i, 3704 + i, 3705.5 + i))
        # Pivot SH around bar 10 (3720.0)
        candles.append(_bar(base_ts + 10 * 300, 3716.0, 3720.0, 3715.0, 3718.0))
        for i in range(11, 16):
            candles.append(_bar(base_ts + i * 300, 3717 - (i - 10) * 1.2, 3717.5 - (i - 10) * 1.2, 3710.0 if i == 13 else 3711.0, 3716.5 - (i - 10) * 1.2))
        for i in range(16, 21):
            candles.append(_bar(base_ts + i * 300, 3711 + (i - 15), 3718.0, 3710.5, 3717.0))
        # Wick-only false breakout above 3720 closing back at 3718.5
        candles.append(_bar(base_ts + 21 * 300, 3717.0, 3724.5, 3716.5, 3718.5, 2200))
        swings = find_swings(candles, lookback=2)
        struct = detect_market_structure(candles, swings)
        self.assertIsNone(struct["latest_bos"], "Wick-only breakout must NEVER trigger BOS")
        self.assertGreaterEqual(len(struct.get("wick_only_breaks", [])), 1)

    def test_07_valid_fvg_vs_invalid_fvg_detection(self):
        base_ts = 1794800000
        candles = [_bar(base_ts + i * 300, 3700.0, 3701.0, 3699.0, 3700.2) for i in range(12)]
        # Strong displacement Bullish FVG: c1 high = 3701.0, c2 displacement body = +9.0, c3 low = 3706.0 (gap 3701..3706)
        candles.append(_bar(base_ts + 12 * 300, 3700.2, 3701.0, 3699.8, 3700.8))  # c1
        candles.append(_bar(base_ts + 13 * 300, 3700.8, 3710.0, 3700.5, 3709.5))  # c2 massive displacement
        candles.append(_bar(base_ts + 14 * 300, 3709.5, 3712.0, 3706.0, 3711.0))  # c3
        # Retrace directly inside FVG [3701..3706] at 3704.0 without filling below 3701.0
        candles.append(_bar(base_ts + 15 * 300, 3709.0, 3709.5, 3703.5, 3704.0))
        fvg = detect_fair_value_gaps(candles, current_price=3704.0)
        self.assertIsNotNone(fvg["inside_fvg"])
        self.assertTrue(fvg["inside_fvg"]["valid"])
        self.assertEqual(fvg["inside_fvg"]["type"], "BULLISH_FVG")

    def test_08_invalid_order_block_mitigated_or_weak_rejected(self):
        base_ts = 1794800000
        candles = [_bar(base_ts + i * 300, 3700.0, 3704.0, 3696.0, 3700.0) for i in range(14)]
        # Weak red candle c0 (tiny displacement < 0.90 * ATR=8.0) -> INVALID OB
        candles.append(_bar(base_ts + 14 * 300, 3700.5, 3701.0, 3699.5, 3700.0))  # c0
        candles.append(_bar(base_ts + 15 * 300, 3700.0, 3701.5, 3699.8, 3701.2))  # c1 weak
        candles.append(_bar(base_ts + 16 * 300, 3701.2, 3702.2, 3701.0, 3702.0))  # c2 weak (disp=2.0 < 7.2)
        candles.append(_bar(base_ts + 17 * 300, 3702.0, 3702.3, 3699.8, 3700.5))
        smc = analyze_smc(candles, current_price=3700.5)
        obs = smc["order_blocks"]
        self.assertIsNone(obs["inside_order_block"], "Weak non-displaced OB must NOT classify price as INSIDE ORDER BLOCK")
        self.assertEqual(len(obs["active_bullish_ob"]), 0)
        self.assertGreaterEqual(len(obs.get("invalid_order_blocks", [])), 1)

    def test_09_and_10_inside_vs_outside_entry_zone_single_truth(self):
        base_ts = 1794800000
        candles = [_bar(base_ts + i * 300, 3700.0, 3701.0, 3699.0, 3700.2) for i in range(15)]
        candles.append(_bar(base_ts + 15 * 300, 3700.5, 3701.0, 3699.8, 3700.8))  # c1
        candles.append(_bar(base_ts + 16 * 300, 3700.8, 3711.0, 3700.5, 3710.5))  # c2 disp
        candles.append(_bar(base_ts + 17 * 300, 3710.5, 3713.0, 3706.5, 3712.0))  # c3 -> FVG 3701.0..3706.5
        # Unconfirmed red tap into FVG -> WAITING FOR CONFIRMATION (is_inside_any_zone True, not OUTSIDE!)
        candles.append(_bar(base_ts + 18 * 300, 3711.0, 3711.5, 3703.5, 3704.0))
        sig_wait = evaluate_confluence_signal("XAU/USD", candles, interval="5m", live_price=3704.0, now_dt=self.now_utc)
        self.assertEqual(sig_wait["entry_zone_validation"]["status"], "WAITING FOR CONFIRMATION")
        self.assertTrue(sig_wait["entry_zone_validation"]["is_inside_any_zone"])
        self.assertFalse(any("OUTSIDE ENTRY ZONE" in r for r in sig_wait["why_rejected"]))

        # Confirmed bullish candle close inside FVG [3701.0..3706.5] -> INSIDE FVG, NEVER contains OUTSIDE ENTRY ZONE
        candles.append(_bar(base_ts + 19 * 300, 3703.2, 3705.9, 3702.8, 3705.2, 1600))
        sig_in = evaluate_confluence_signal("XAU/USD", candles, interval="5m", live_price=3705.2, now_dt=self.now_utc)
        ez_in = sig_in["entry_zone_validation"]
        self.assertTrue(ez_in["consistency_verified"])
        self.assertTrue(ez_in["is_inside_any_zone"])
        self.assertEqual(ez_in["status"], "INSIDE FVG")
        self.assertTrue(sig_in["is_in_entry_zone"])
        self.assertFalse(any("OUTSIDE ENTRY ZONE" in r for r in sig_in["why_rejected"]))

        # Test 10: Price OUTSIDE all entry zones -> status OUTSIDE ENTRY ZONE, action NEUTRAL
        sig_out = evaluate_confluence_signal("XAU/USD", candles, interval="5m", live_price=3745.0, now_dt=self.now_utc)
        ez_out = sig_out["entry_zone_validation"]
        self.assertTrue(ez_out["consistency_verified"])
        self.assertFalse(ez_out["is_inside_any_zone"])
        self.assertEqual(ez_out["status"], "OUTSIDE ENTRY ZONE")
        self.assertFalse(sig_out["is_in_entry_zone"])
        self.assertEqual(sig_out["action"], "NEUTRAL")

    def test_11_missing_candle_confirmation_blocks_buy(self):
        candles = _build_trend_candles(n=55, start=3700.0, step=0.45, base_ts=int(self.now_utc.timestamp()) - 56 * 300)
        # Replace final candle with massive red bearish dump closing at low (no bullish close confirmation)
        last = candles[-1]
        candles.append(_bar(last["timestamp"] + 300, last["close"] + 0.5, last["close"] + 0.6, last["close"] - 4.8, last["close"] - 4.6, 2800))
        sig = evaluate_confluence_signal("XAU/USD", candles, interval="5m", live_price=candles[-1]["close"], now_dt=self.now_utc)
        self.assertNotEqual(sig["action"], "BUY")
        self.assertFalse(sig["trade_eligibility"]["checks"]["candle_confirmation"]["passed"])

    def test_12_conflicting_mtf_never_mixes_buy_and_sell_blocks(self):
        # Bullish HTF followed by sudden red pullback: MTF conflicts, why_rejected must stay coherent to dominant bias
        candles = _build_trend_candles(n=215, start=3620.0, step=0.45, base_ts=int(self.now_utc.timestamp()) - 230 * 300)
        lc = candles[-1]["close"]
        lt = candles[-1]["timestamp"]
        for k in range(1, 15):
            candles.append(_bar(lt + k * 300, lc, lc + 0.2, lc - 1.2, lc - 1.0, 1500))
            lc -= 1.0
        sig = evaluate_confluence_signal("XAU/USD", candles, interval="5m", now_dt=self.now_utc)
        self.assertEqual(sig["action"], "NEUTRAL")
        rej_joined = " | ".join(sig["why_rejected"])
        # Never emit simultaneously both BUY prohibited and SELL prohibited in the same rejection panel
        self.assertFalse(("BUY prohibited" in rej_joined and "SELL prohibited" in rej_joined))

    def test_13_duplicate_signal_prevention_and_active_trade_lock(self):
        candles = _build_trend_candles(n=25, start=3760.0, step=0.20, base_ts=int(self.now_utc.timestamp()) - 25 * 300)
        live = candles[-1]["close"]
        conf_buy = {
            "action": "BUY",
            "confluence_score": 82,
            "grade": "A+ (Elite Institutional)",
            "htf_trend": "BULLISH",
            "is_in_entry_zone": True,
            "entry_zone_validation": {"status": "INSIDE ORDER BLOCK", "is_inside_any_zone": True},
            "trade_eligibility": {"eligible": True, "status": "ELIGIBLE", "eligibility_score": 100},
            "execution_plan": {
                "entry_price": live,
                "stop_loss": round(live - 12.0, 2),
                "take_profit_1": round(live + 24.0, 2),
                "take_profit_2": round(live + 42.0, 2),
                "take_profit_3": round(live + 54.0, 2),
                "risk_pips": 120.0,
                "rr_ratio_tp1": 2.0,
            },
        }
        sig1 = self.mgr.process("XAU/USD", "5m", True, True, self.now_et, self.now_utc, live, candles, confluence_signal=conf_buy)
        self.assertEqual(sig1["action"], "BUY")
        self.assertTrue(sig1["signal_id"].startswith("SIG-XAUUSD-5m-"))

        # Clear active slot manually and retry on exact same confirmed candle -> DUPLICATE GUARD blocks it
        with self.mgr._lock:
            self.mgr._active_signals.clear()
        sig_dup = self.mgr.process("XAU/USD", "5m", True, True, self.now_et, self.now_utc, live, candles, confluence_signal=conf_buy)
        self.assertEqual(sig_dup["action"], "NO SIGNAL")
        self.assertIn("DUPLICATE GUARD", sig_dup["reason"])

        # Fresh candle with external active paper trade still open -> ACTIVE TRADE GUARD blocks it
        self.mgr.reset("XAU/USD")
        sig_locked = self.mgr.process(
            "XAU/USD", "5m", True, True, self.now_et, self.now_utc, live, candles,
            confluence_signal=conf_buy, risk_limits={"has_active_paper_trade": True},
        )
        self.assertEqual(sig_locked["action"], "NO SIGNAL")
        self.assertIn("ACTIVE TRADE GUARD", sig_locked["reason"])

    def test_14_stale_price_and_stale_feed_prevention(self):
        candles = _build_trend_candles(n=25, start=3760.0, step=0.20, base_ts=int(self.now_utc.timestamp()) - 25 * 300)
        plan_px = candles[-1]["close"]
        drifted_px = round(plan_px + 25.0, 2)  # Exceeds max drift and/or invalidates SL geometry
        conf_buy = {
            "action": "BUY",
            "confluence_score": 82,
            "grade": "A+ (Elite Institutional)",
            "is_in_entry_zone": True,
            "execution_plan": {
                "entry_price": plan_px,
                "stop_loss": round(plan_px - 10.0, 2),
                "take_profit_1": round(plan_px + 20.0, 2),
            },
        }
        sig_stale = self.mgr.process("XAU/USD", "5m", True, True, self.now_et, self.now_utc, drifted_px, candles, confluence_signal=conf_buy)
        self.assertEqual(sig_stale["action"], "NO SIGNAL")
        self.assertIn("STALE PRICE GUARD", sig_stale["reason"])

        # Unfresh/stale timestamp feed
        sig_paused = self.mgr.process("XAU/USD", "5m", True, False, self.now_et, self.now_utc, plan_px, candles, confluence_signal=conf_buy)
        self.assertEqual(sig_paused["action"], "NO SIGNAL")
        self.assertTrue(sig_paused["signal_engine_paused"])
        self.assertIn("DATA UNAVAILABLE", sig_paused["reason"])

    def test_15_confluence_vs_eligibility_separation_72_pct_rejected(self):
        ez = {"status": "OUTSIDE ENTRY ZONE", "is_inside_any_zone": False, "inside_bullish_zone": False, "inside_bearish_zone": False}
        mtf = {"dominant_direction": "BULLISH", "htf_direction": "BULLISH", "htf_bias": "BULLISH", "alignment_score": 78.0, "opposing_timeframes": ["M5"]}
        smc = {"structure": {"trend": "BULLISH", "latest_bos": {"type": "BOS_BULLISH", "direction": "BULLISH"}}}
        liq = {"sweeps": {"has_bullish_sweep": False}, "heatmap": {"magnet_bias": "BULLISH_MAGNET"}}
        reg = {"regime": "Strong Bullish Trend", "regime_category": "TRENDING", "volatility_condition": "NORMAL", "is_abnormal_volatility": False}

        elig = evaluate_trade_eligibility(
            candidate_side="NEUTRAL",
            confluence_score=72,
            required_confluence=65,
            mtf_data=mtf,
            smc_data=smc,
            liq_data=liq,
            entry_zone_validation=ez,
            regime_data=reg,
            candle_confirmed=False,
            risk_plan_valid=False,
            spread_ok=True,
        )
        self.assertFalse(elig["eligible"], "72% confluence outside zone & without candle close must NEVER be eligible!")
        self.assertIn(elig["status"], ("WAIT", "REJECTED"))
        self.assertEqual(elig["confluence_score"], 72)
        self.assertGreaterEqual(len(elig["rejection_reasons"]), 2)

    def test_16_signal_history_and_paper_only_api_parity(self):
        candles = _build_trend_candles(n=60, start=3700.0, step=0.25, base_ts=int(self.now_utc.timestamp()) - 60 * 300)
        observe_pair("XAU/USD", interval="5m", offline_data={"candles": candles}, now_dt=self.now_utc, is_offline_test=False)
        hist = get_signal_history("XAU/USD", limit=20)
        self.assertGreaterEqual(len(hist), 1)
        self.assertTrue(hist[0]["signal_id"].startswith("SIG-"))
        self.assertTrue(hist[0]["paper_mode"])
        self.assertIn("biasDisplay", HTML_TEMPLATE)
        self.assertIn("eligStatus", HTML_TEMPLATE)

        # Verify live HTTP handler /api/signals/history enforces paper-only mode
        srv = DashboardServer(("127.0.0.1", 0), DashboardRequestHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/signals/history?symbol=XAU/USD") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("X-Paper-Trading-Only"), "true")
                payload = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(payload["paper_mode"])
                self.assertGreaterEqual(payload["count"], 1)
                self.assertEqual(payload["symbol"], "XAU/USD")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
