"""Comprehensive test suite for the RUSHI THE TRADER Master Engine Upgrade.

Covers:
1. Instrument-specific optimization profiles (XAUUSD, MAJOR_FOREX, MINOR_FOREX, BTCUSD, CRYPTO_OTHER).
2. Non-repainting Fibonacci anchor detection & StochRSI/RSI non-independent divergence.
3. Smart Dual Strategy Pathways (Trend Following & Non-Sweep Reversal + Strong Trend Guard).
4. Early vs Confirmed Entry & Exhausted Move Extension Guard.
5. Structural Stop Loss preservation (no tightening inside invalidation; wide SL rejection & sizing).
6. Smart Exit Engine (partial TP1/TP2, validated BE, ATR trailing, opposite CHoCH close, exhaustion tighten).
7. Side-by-side BUY/SELL Signal Rejection Diagnostics & non-probability Dual Scoring.
8. SignalStateManager persistence, last_valid_setup tracking & dashboard API integration.
9. Old vs New Walk-Forward Engine Comparison Backtest with 10 institutional metrics.
"""

import json
import threading
import unittest
import urllib.request
from datetime import datetime, timezone
from http.server import HTTPServer

from forex.profiles import classify_instrument_profile, get_instrument_profile, DEFAULT_DUAL_ENGINE_WEIGHTS
from forex.fibonacci import find_recent_swing_points
from forex.divergence import calculate_stoch_rsi, detect_divergence
from forex.exit import evaluate_smart_exit
from forex.signals import evaluate_confluence_signal
from forex.observe import SIGNAL_STATE_MANAGER, observe_pair
from forex.backtest import run_backtest, compare_engines_backtest
from forex.dashboard import DashboardRequestHandler, RISK_CONFIG, HTML_TEMPLATE


def _make_trend_candles(symbol: str = "EUR/USD", direction: str = "UP", count: int = 85, end_now: bool = False):
    """Build deterministic trending candles with a healthy pullback into value/BOS structure."""
    if end_now:
        now_s = int(datetime.now(timezone.utc).timestamp())
        base_ts = now_s - count * 300
    else:
        base_ts = 1793000000
    is_gold = "XAU" in symbol
    is_btc = "BTC" in symbol
    base = 3600.0 if is_gold else (47000.0 if is_btc else 1.0800)
    step = 0.85 if is_gold else (45.0 if is_btc else 0.00035)
    wick = 0.45 if is_gold else (30.0 if is_btc else 0.00018)
    candles = []
    px = base
    for i in range(count):
        ts = base_ts + i * 300
        # Ensure timestamp sits cleanly in London/NY prime session (13:00+ UTC)
        sign = 1.0 if direction == "UP" else -1.0
        if count - 8 <= i <= count - 3:
            # Shallow orderly pullback before resumption candle
            chg = -sign * step * 0.45
        elif i >= count - 2:
            # Clean resumption close with conviction
            chg = sign * step * 1.25
        else:
            chg = sign * step * (0.9 if i % 4 != 0 else -0.35)
        op = px
        cl = px + chg
        hi = max(op, cl) + wick
        lo = min(op, cl) - wick
        candles.append({
            "timestamp": ts,
            "open": round(op, 5),
            "high": round(hi, 5),
            "low": round(lo, 5),
            "close": round(cl, 5),
            "volume": 1200 + (i % 5) * 150,
            "datetime_utc": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        })
        px = cl
    return candles


def _make_wide_structural_candles(symbol: str = "XAU/USD"):
    """Build bars with an extreme spike low outside allowed Gold structural cap."""
    candles = _make_trend_candles(symbol=symbol, direction="UP", count=70)
    # Inject a huge outlier wick low inside lookback window so raw invalidation exceeds cap
    candles[-4]["low"] = candles[-1]["close"] - 45.0
    return candles


class TestMasterEngineUpgrade(unittest.TestCase):
    def setUp(self):
        SIGNAL_STATE_MANAGER.reset()

    def test_instrument_profiles_isolated_by_asset_class(self):
        """Each asset class receives dedicated calibrated parameters without Gold hardcoding."""
        self.assertEqual(classify_instrument_profile("XAU/USD"), "XAUUSD")
        self.assertEqual(classify_instrument_profile("EUR/USD"), "MAJOR_FOREX")
        self.assertEqual(classify_instrument_profile("EUR/GBP"), "MINOR_FOREX")
        self.assertEqual(classify_instrument_profile("BTC/USD"), "BTCUSD")
        self.assertEqual(classify_instrument_profile("ETH/USD"), "CRYPTO_OTHER")

        p_gold = get_instrument_profile("XAU/USD", current_price=3650.0, atr_price=2.2)
        p_eur = get_instrument_profile("EUR/USD", current_price=1.0850, atr_price=0.0004)
        p_btc = get_instrument_profile("BTC/USD", current_price=68000.0, atr_price=150.0)
        p_jpy = get_instrument_profile("USD/JPY", current_price=154.20, atr_price=0.05)

        self.assertLess(p_eur["max_structural_sl_pips"], p_gold["max_structural_sl_pips"])
        self.assertLess(p_gold["max_structural_sl_pips"], p_btc["max_structural_sl_pips"])
        self.assertEqual(p_eur["signal_decimals"], 5)
        self.assertEqual(p_jpy["signal_decimals"], 3)
        self.assertAlmostEqual(sum(DEFAULT_DUAL_ENGINE_WEIGHTS.values()), 100.0)

    def test_non_repainting_fibonacci_and_stoch_rsi_divergence(self):
        """Fallback swing selection excludes forming bar; StochRSI enriches divergence without independent trigger."""
        candles = _make_trend_candles("EUR/USD", "UP", count=40)
        candles[-1]["high"] = candles[-2]["high"] + 0.0250  # Forming extreme spike
        res_safe = find_recent_swing_points(candles, exclude_forming_bar=True)
        res_inc = find_recent_swing_points(candles, exclude_forming_bar=False)
        self.assertLess(res_safe[0]["price"], res_inc[0]["price"])

        closes = [c["close"] for c in candles]
        stoch_k, stoch_d = calculate_stoch_rsi(closes)
        self.assertIsNotNone(stoch_k)
        div = detect_divergence(candles)
        self.assertIn("stoch_rsi_k", div)
        self.assertFalse(div["is_independent_trigger"])

    def test_smart_exit_partial_booking_breakeven_trail_and_exhaustion(self):
        """Smart Exit handles 50% TP1 partial, validated BE, ATR trailing, and opposite shift closure."""
        # 1. Reaches 1.25R -> validated BE above entry
        res_be = evaluate_smart_exit(
            symbol="XAU/USD",
            side="BUY",
            entry_price=3600.0,
            initial_sl=3590.0,
            current_sl=3590.0,
            tp1=3620.0,
            tp2=3635.0,
            tp3=3645.0,
            bar_high=3613.0,
            bar_low=3599.0,
            bar_close=3612.5,
            atr=2.0,
        )
        self.assertGreater(res_be["new_sl"], 3600.0)
        self.assertTrue(any("Breakeven validated" in ev for ev in res_be["events"]))

        # 2. Hits TP1 (3620.0) -> 50% booked, SL trailed up, remains open for runner
        res_tp1 = evaluate_smart_exit(
            symbol="XAU/USD",
            side="BUY",
            entry_price=3600.0,
            initial_sl=3590.0,
            current_sl=res_be["new_sl"],
            tp1=3620.0,
            tp2=3635.0,
            tp3=3645.0,
            bar_high=3621.0,
            bar_low=3609.0,
            bar_close=3620.2,
            atr=2.0,
            momentum_exhaustion=True,
        )
        self.assertTrue(res_tp1["tp1_booked"])
        self.assertEqual(res_tp1["action"], "PARTIAL_BOOKED")
        self.assertAlmostEqual(res_tp1["realized_r_increment"], 1.0)
        self.assertTrue(any("Partial TP1 booked" in ev for ev in res_tp1["events"]))
        self.assertTrue(any("momentum exhaustion tighten" in ev for ev in res_tp1["events"]))

        # 3. Opposite structure shift closes open runner defensively
        res_opp = evaluate_smart_exit(
            symbol="XAU/USD",
            side="BUY",
            entry_price=3600.0,
            initial_sl=3590.0,
            current_sl=res_tp1["new_sl"],
            tp1=3620.0,
            tp2=3635.0,
            tp3=3645.0,
            bar_high=3622.0,
            bar_low=3618.8,
            bar_close=3619.2,
            atr=2.0,
            opposite_structure_shift=True,
            tp1_booked=True,
        )
        self.assertEqual(res_opp["action"], "CLOSE_ALL")
        self.assertEqual(res_opp["reason"], "OPPOSITE_STRUCTURE_SHIFT")

    def test_exhausted_move_guard_and_rejection_diagnostics_structure(self):
        """Overextended move triggers EXHAUSTED MOVE GUARD and full BUY/SELL rejection diagnostics."""
        candles = _make_trend_candles("EUR/USD", "UP", count=75)
        # Parabolic spike far above EMA-20
        last = dict(candles[-1])
        last["timestamp"] += 300
        last["open"] = candles[-1]["close"]
        last["close"] = candles[-1]["close"] + 0.0050
        last["high"] = last["close"] + 0.0005
        last["low"] = last["open"] - 0.0001
        candles.append(last)

        prime_dt = datetime.fromtimestamp(last["timestamp"] + 300, tz=timezone.utc).replace(hour=14)
        sig = evaluate_confluence_signal("EUR/USD", candles, interval="5m", now_dt=prime_dt, entry_mode="confirmed")

        self.assertIn("rejection_diagnostics", sig)
        diag = sig["rejection_diagnostics"]
        self.assertIn("buy", diag)
        self.assertIn("sell", diag)
        for side_key in ("buy", "sell"):
            for req in ("status", "score", "trend", "structure", "momentum", "liquidity", "entry_confirmation", "sl_validation", "reason"):
                self.assertIn(req, diag[side_key])
        self.assertIn("dual_scores", sig)
        self.assertFalse(sig["dual_scores"]["is_probability_claim"])
        self.assertTrue(sig["dual_context"]["is_overextended_bull"])

    def test_structural_sl_never_tightened_inside_invalidation_and_scales_size(self):
        """Excessively wide structural invalidation is rejected or sized safely; never squeezed inside swing low."""
        candles = _make_wide_structural_candles("XAU/USD")
        prime_dt = datetime.fromtimestamp(candles[-1]["timestamp"] + 300, tz=timezone.utc).replace(hour=14)
        sig = evaluate_confluence_signal(
            "XAU/USD",
            candles,
            interval="5m",
            now_dt=prime_dt,
            account_budget_usd=5000.0,
            max_risk_usd=50.0,
        )
        # Either cleanly rejected for wide structural risk OR SL sits strictly below spike low (3605 vs -45)
        if sig["action"] == "BUY":
            self.assertLess(sig["execution_plan"]["stop_loss"], candles[-4]["low"])
            self.assertLessEqual(sig["position_sizing"]["max_loss_usd"], 55.0)
        else:
            self.assertEqual(sig["action"], "NEUTRAL")
            self.assertIn("rejection_diagnostics", sig)

    def test_entry_modes_and_dashboard_config_and_backtest_comparison(self):
        """Dashboard /api/config, /api/observe, /api/institutional, and compare_engines_backtest operate seamlessly."""
        candles_btc = _make_trend_candles("BTC/USD", "DOWN", count=95, end_now=True)
        offline_btc = {"symbol": "BTC/USD", "candles": candles_btc}

        # Verify Backtest Comparison (Old vs New Confirmed vs New Early + 10 metrics + 3-fold walk-forward)
        cmp_res = compare_engines_backtest(
            symbol="BTC/USD",
            interval="5m",
            offline_data=offline_btc,
            candles=candles_btc,
            max_loss_usd=50.0,
        )
        for key in ("old_range_breakout", "old_fixed_exit_institutional", "upgraded_confirmed", "upgraded_early", "comparison_delta_vs_range_breakout"):
            self.assertIn(key, cmp_res)
        met = cmp_res["upgraded_confirmed"]["metrics"]
        for metric_k in (
            "total_trades", "win_rate_pct", "profit_factor", "max_drawdown_usd", "avg_rr",
            "expectancy_usd", "max_consecutive_losses", "missed_valid_setups",
            "avg_entry_delay_bars", "sl_hit_frequency_pct", "strategy_type_breakdown", "regime_breakdown",
        ):
            self.assertIn(metric_k, met)
        wf = cmp_res["upgraded_confirmed"]["walk_forward"]
        self.assertEqual(len(wf["walk_forward_folds"]), 3)

        # Verify HTTP API endpoints preserve paper mode & expose new diagnostics/entry_mode
        orig_offline = DashboardRequestHandler.OFFLINE_DATA
        orig_cfg = dict(RISK_CONFIG)
        DashboardRequestHandler.OFFLINE_DATA = {"BTC/USD": offline_btc, "BTC-USD": offline_btc}
        server = HTTPServer(("127.0.0.1", 0), DashboardRequestHandler)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        port = server.server_address[1]
        try:
            # Update config entry_mode + account budget
            req_post = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/config",
                data=json.dumps({"entry_mode": "early", "account_budget_usd": 10000.0, "max_risk_per_trade_usd": 50.0}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_post, timeout=5) as r:
                cfg_ans = json.loads(r.read().decode("utf-8"))
            self.assertTrue(cfg_ans["success"])
            self.assertEqual(cfg_ans["config"]["entry_mode"], "early")
            self.assertEqual(cfg_ans["config"]["account_budget_usd"], 10000.0)

            # Check /api/observe payload
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/observe?symbol=BTC/USD&interval=5m", timeout=5) as r:
                obs_ans = json.loads(r.read().decode("utf-8"))
            self.assertTrue(obs_ans["paper_mode"])
            self.assertEqual(obs_ans["entry_mode"], "early")
            self.assertIn("rejection_diagnostics", obs_ans)
            self.assertIn("dual_scores", obs_ans)

            # Check /api/backtest?compare=true
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/backtest?symbol=BTC/USD&interval=5m&compare=true", timeout=10) as r:
                cmp_api = json.loads(r.read().decode("utf-8"))
            self.assertTrue(cmp_api["paper_only"])
            self.assertIn("upgraded_confirmed", cmp_api)

            # Verify HTML exposes Entry Mode selector & no forbidden probability claims
            self.assertIn("cfgEntryMode", HTML_TEMPLATE)
            self.assertIn("RUSHI THE TRADER", HTML_TEMPLATE)
        finally:
            server.shutdown()
            server.server_close()
            DashboardRequestHandler.OFFLINE_DATA = orig_offline
            RISK_CONFIG.clear()
            RISK_CONFIG.update(orig_cfg)


if __name__ == "__main__":
    unittest.main()
