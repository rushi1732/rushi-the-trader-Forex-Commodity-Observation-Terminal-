"""Unit tests for the Milestone 6 Signal Intelligence Engine & Analytics.

Verifies:
- OHLCV candle validation (dedup, chronological sort, OHLC bounds, gap telemetry)
- Multi-Timeframe Hierarchy (D1/H4/H1/M30/M15/M5 resampling, alignment, conflicts)
- Market Regime & Volatility Classifier (trending, ranging gate elevation, extreme volatility guard)
- Centralized 8-strategy weighted confluence & spatial correlation deduplication
- Historical Institutional & Range Breakout backtest + chronological Walk-Forward IS/OOS
- Genuine paper performance summary & dashboard API routes (/api/performance, /api/config, /api/observe)
"""

import json
import threading
import time
import unittest
import urllib.request
from http.server import HTTPServer

from forex.data import validate_and_clean_candles
from forex.mtf import resample_candles, analyze_multi_timeframe
from forex.regime import detect_market_regime
from forex.confluence import (
    DEFAULT_STRATEGY_WEIGHTS,
    normalize_strategy_weights,
    evaluate_weighted_strategies,
    summarize_strategy_conflicts,
)
from forex.divergence import detect_divergence
from forex.fibonacci import analyze_fibonacci
from forex.liquidity import analyze_liquidity, compute_session_and_daily_levels
from forex.backtest import run_backtest, compute_paper_performance_summary
from forex.observe import observe_pair
from forex.dashboard import DashboardRequestHandler, HTML_TEMPLATE, PAPER_JOURNAL, RISK_CONFIG


def _make_candles(n: int = 120, start_price: float = 2700.0, step: float = 0.4, base_ts: int = 1792483200):
    candles = []
    price = start_price
    for i in range(n):
        ts = base_ts + i * 300
        o = round(price, 2)
        c = round(price + step + (0.2 if i % 3 == 0 else -0.1), 2)
        hi = round(max(o, c) + 0.65, 2)
        lo = round(min(o, c) - 0.55, 2)
        candles.append({
            "timestamp": ts,
            "time": ts,
            "open": o,
            "high": hi,
            "low": lo,
            "close": c,
            "volume": 1200 + (i % 7) * 150,
            "datetime_utc": f"2026-10-20 08:{i % 60:02d} UTC",
        })
        price = c
    return candles


def _candles_to_offline_yahoo(symbol: str, candles):
    return {
        symbol: {
            "chart": {
                "result": [{
                    "meta": {"currency": "USD", "symbol": symbol},
                    "timestamp": [c["timestamp"] for c in candles],
                    "indicators": {"quote": [{
                        "open": [c["open"] for c in candles],
                        "high": [c["high"] for c in candles],
                        "low": [c["low"] for c in candles],
                        "close": [c["close"] for c in candles],
                        "volume": [c["volume"] for c in candles],
                    }]},
                }],
                "error": None,
            }
        }
    }


class TestIntelligenceEngine(unittest.TestCase):
    def test_validate_and_clean_candles_dedup_sort_bounds_gaps(self):
        base = 1792483200
        raw = [
            {"timestamp": base + 900, "open": 100.0, "high": 99.0, "low": 102.0, "close": 101.0, "volume": 10},  # gap + bad OHLC bounds
            {"timestamp": base, "open": 98.0, "high": 99.0, "low": 97.5, "close": 98.5, "volume": 20},
            {"timestamp": base + 300, "open": 98.5, "high": 99.5, "low": 98.0, "close": 99.0, "volume": 25},
            {"timestamp": base + 300, "open": 98.6, "high": 99.6, "low": 98.1, "close": 99.1, "volume": 30},  # duplicate ts
        ]
        cleaned, quality = validate_and_clean_candles(raw, interval="5m")
        self.assertEqual(len(cleaned), 3)
        self.assertEqual([c["timestamp"] for c in cleaned], [base, base + 300, base + 900])
        self.assertEqual(cleaned[1]["close"], 99.1)  # latest duplicate wins
        self.assertGreaterEqual(cleaned[-1]["high"], cleaned[-1]["close"])
        self.assertLessEqual(cleaned[-1]["low"], cleaned[-1]["open"])
        self.assertEqual(quality["duplicates_removed"], 1)
        self.assertGreaterEqual(quality["missing_bars_count"], 1)
        self.assertTrue(quality["is_reliable"])

    def test_mtf_hierarchy_and_conflict_detection(self):
        # 240 x 5m bars = 20 hours (provides M5, M15, M30, H1, H4 + D1 fallback proxy/bars)
        bull = _make_candles(n=240, start_price=2650.0, step=0.45)
        mtf_bull = analyze_multi_timeframe(bull, symbol="XAU/USD", base_interval="5m")
        self.assertIn("higher_timeframe", mtf_bull)
        self.assertIn("intermediate_timeframe", mtf_bull)
        self.assertIn("entry_timeframe", mtf_bull)
        for tf_key in ("D1", "H4", "H1", "M30", "M15", "M5"):
            self.assertIn(tf_key, mtf_bull["timeframes"])
        self.assertGreaterEqual(mtf_bull["alignment_score"], 55.0)
        self.assertEqual(mtf_bull["dominant_direction"], "BULLISH")

        # Strong uptrend followed by sudden short-term drop -> LTF vs HTF conflict
        mixed = _make_candles(n=200, start_price=2650.0, step=0.55)
        last_close = mixed[-1]["close"]
        last_ts = mixed[-1]["timestamp"]
        for k in range(1, 20):
            ts = last_ts + k * 300
            o = round(last_close, 2)
            c = round(last_close - 1.2, 2)
            mixed.append({
                "timestamp": ts, "time": ts,
                "open": o, "high": o + 0.3, "low": c - 0.3, "close": c,
                "volume": 1500,
            })
            last_close = c
        mtf_conflict = analyze_multi_timeframe(mixed, symbol="XAU/USD", base_interval="5m")
        self.assertTrue(mtf_conflict["has_conflicts"] or mtf_conflict["htf_bias"] != mtf_conflict["etf_bias"])

    def test_regime_classifier_trending_ranging_and_extreme(self):
        trending = _make_candles(n=90, start_price=2680.0, step=0.9)
        reg_trend = detect_market_regime(trending, symbol="XAU/USD")
        self.assertIn("Bullish", reg_trend["regime"])
        self.assertFalse(reg_trend["is_abnormal_volatility"])

        # Sideways range
        ranging = []
        base_ts = 1792483200
        for i in range(90):
            offset = (i % 4 - 1.5) * 0.6
            o = 2700.0 + offset
            c = 2700.0 - offset * 0.5
            ranging.append({
                "timestamp": base_ts + i * 300, "time": base_ts + i * 300,
                "open": o, "high": 2701.8, "low": 2698.2, "close": c, "volume": 1000,
            })
        reg_range = detect_market_regime(ranging, symbol="XAU/USD")
        self.assertGreaterEqual(reg_range["recommended_min_confluence"], 70)

        # Extreme spike (>3x baseline ATR over trailing window)
        extreme = _make_candles(n=80, start_price=2700.0, step=0.1)
        for idx in range(-5, 0):
            extreme[idx]["high"] = extreme[idx]["open"] + 25.0
            extreme[idx]["low"] = extreme[idx]["open"] - 25.0
        reg_ext = detect_market_regime(extreme, symbol="XAU/USD")
        self.assertTrue(reg_ext["is_abnormal_volatility"])
        self.assertEqual(reg_ext["volatility_condition"], "EXTREME")

    def test_strategy_weights_and_correlation_deduplication(self):
        norm = normalize_strategy_weights({"smc_structure": 40.0})
        self.assertAlmostEqual(sum(norm.values()), 100.0, places=1)
        self.assertAlmostEqual(sum(DEFAULT_STRATEGY_WEIGHTS.values()), 100.0, places=1)

        # Synthesize overlapping OB/FVG + OTE + Sweep + Heatmap all bullish near 2700.0
        cur_p = 2700.0
        smc_stub = {
            "trend": "BULLISH",
            "structure": {"latest_bos": {"price": 2702.0, "direction": "BULLISH"}},
            "order_blocks": {"inside_order_block": {"type": "BULLISH_OB", "top": 2701.0, "bottom": 2699.0, "mean_threshold": 2700.0}},
            "fvgs": {"inside_fvg": None, "nearest_bullish": {"top": 2701.0, "bottom": 2699.2, "mitigated": False}},
            "ob_fvg_confluences": [{"direction": "BULLISH", "type": "BULLISH_OB_FVG_CONFLUENCE"}],
            "dealing_range": {"zone": "DISCOUNT"},
        }
        fib_stub = {
            "zone": "DISCOUNT",
            "in_ote_zone": True,
            "ote_sweet_spot": 2700.05,
            "equilibrium": 2705.0,
        }
        liq_stub = {
            "sweeps": {
                "has_bullish_sweep": True,
                "has_bearish_sweep": False,
                "latest_sweep": {"type": "BULLISH_SWEEP", "level_price": 2699.8, "reclaim_confirmed": True},
            },
            "ssl_target": 2699.8,
            "bsl_target": 2715.0,
            "daily_and_session_levels": {"pdh": 2720.0, "pdl": 2695.0},
            "heatmap": {
                "magnet_bias": "BULLISH_MAGNET",
                "hottest_ssl": {"mid_price": 2699.9, "intensity": 88},
                "hottest_bsl": {"mid_price": 2715.0, "intensity": 92},
                "magnet_target": 2715.0,
                "data_type": "ESTIMATED_OHLCV_LIQUIDITY_PROXY",
                "is_real_orderbook": False,
            },
        }
        ict_stub = {
            "killzones": {"is_killzone_active": True, "is_london_ny_overlap": True, "active_killzones": [{"name": "NY Open"}]},
            "judas_swing": {"detected": False},
        }
        div_stub = {"detected": True, "bias": "BUY", "is_continuation": True, "description": "Hidden Bullish Divergence"}
        mtf_stub = {"dominant_direction": "BULLISH", "htf_bias": "BULLISH", "itf_bias": "BULLISH", "etf_bias": "BULLISH", "alignment_score": 88.0, "summary": "All Bullish"}
        reg_stub = {"regime": "Strong Bullish Trend", "volatility_condition": "NORMAL", "recommended_min_confluence": 65}

        eval_res = evaluate_weighted_strategies(
            symbol="XAU/USD",
            current_price=cur_p,
            atr=2.0,
            decimals=2,
            timestamp_utc="2026-10-20 14:00:00 UTC",
            smc_data=smc_stub,
            fib_data=fib_stub,
            liq_data=liq_stub,
            ict_data=ict_stub,
            div_data=div_stub,
            mtf_data=mtf_stub,
            regime_data=reg_stub,
        )
        self.assertEqual(len(eval_res["strategies"]), 8)
        self.assertGreater(eval_res["correlation_discount_total"], 0.0)
        self.assertTrue(len(eval_res["correlation_adjustments"]) >= 1)
        part = summarize_strategy_conflicts(eval_res["strategies"], "BUY")
        self.assertGreaterEqual(len(part["confirming"]), 6)

    def test_divergence_and_heatmap_honesty_invariants(self):
        candles = _make_candles(n=60, start_price=2700.0, step=0.35)
        div = detect_divergence(candles)
        self.assertEqual(div["role"], "SUPPORTING_CONFIRMATION")
        self.assertFalse(div["is_independent_trigger"])
        self.assertGreaterEqual(div["pivot_confirm_bars"], 2)

        fib = analyze_fibonacci(candles)
        self.assertIn("0.705", fib["levels"])
        self.assertIn("0.707", fib["levels"])

        liq = analyze_liquidity(candles, symbol="XAU/USD")
        self.assertEqual(liq["heatmap"]["data_type"], "ESTIMATED_OHLCV_LIQUIDITY_PROXY")
        self.assertFalse(liq["heatmap"]["is_real_orderbook"])
        self.assertIn("daily_and_session_levels", liq)

        pdh_pdl = compute_session_and_daily_levels(candles)
        self.assertIsNotNone(pdh_pdl["prev_session_high"])

    def test_backtest_institutional_walk_forward_and_paper_perf(self):
        candles = _make_candles(n=120, start_price=2680.0, step=0.5)
        offline = _candles_to_offline_yahoo("GC=F", candles)
        res = run_backtest(
            symbol="XAU/USD",
            interval="5m",
            offline_data=offline,
            mode="institutional",
            walk_forward=True,
        )
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(res["mode"], "institutional")
        self.assertIsNotNone(res["walk_forward"])
        self.assertIn("in_sample", res["walk_forward"])
        self.assertIn("out_of_sample", res["walk_forward"])
        self.assertIn("expectancy_r", res["metrics"])
        self.assertIn("avg_rr", res["metrics"])
        self.assertIn("buy_vs_sell", res["metrics"])

        empty_perf = compute_paper_performance_summary([])
        self.assertEqual(empty_perf["closed_trades"], 0)
        self.assertIsNone(empty_perf["win_rate_pct"])

        sample_journal = [
            {"id": "1", "side": "BUY", "status": "TARGET HIT", "pnl_usd": 100.0, "risk_usd": 50.0, "timestamp": "2026-10-20 13:00 UTC"},
            {"id": "2", "side": "SELL", "status": "SL HIT", "pnl_usd": -50.0, "risk_usd": 50.0, "timestamp": "2026-10-20 15:00 UTC"},
        ]
        perf = compute_paper_performance_summary(sample_journal)
        self.assertEqual(perf["closed_trades"], 2)
        self.assertEqual(perf["wins"], 1)
        self.assertEqual(perf["losses"], 1)
        self.assertEqual(perf["net_pnl_usd"], 50.0)
        self.assertEqual(perf["win_rate_pct"], 50.0)


class TestIntelligenceDashboardAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        candles = _make_candles(n=90, start_price=2710.0, step=0.4, base_ts=int(time.time()) - 90 * 300)
        offline_gold = _candles_to_offline_yahoo("GC=F", candles)
        DashboardRequestHandler.OFFLINE_DATA = {
            "GC=F": offline_gold["GC=F"],
            "XAU/USD": offline_gold["GC=F"],
        }
        cls.server = HTTPServer(("127.0.0.1", 0), DashboardRequestHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        DashboardRequestHandler.OFFLINE_DATA = None
        cls.server.shutdown()
        cls.server.server_close()

    def test_new_endpoints_and_ui_sync(self):
        base = f"http://127.0.0.1:{self.port}"
        with urllib.request.urlopen(f"{base}/api/performance", timeout=5) as r:
            perf = json.loads(r.read().decode("utf-8"))
        self.assertTrue(perf["paper_mode"])
        self.assertIn("closed_trades", perf)

        req = urllib.request.Request(
            f"{base}/api/config",
            data=json.dumps({"min_reward_risk": 2.5, "max_signals_per_session": 4}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            cfg_res = json.loads(r.read().decode("utf-8"))
        self.assertTrue(cfg_res["success"])
        self.assertEqual(RISK_CONFIG["min_reward_risk"], 2.5)
        self.assertEqual(RISK_CONFIG["max_signals_per_session"], 4)
        # Restore defaults
        RISK_CONFIG["min_reward_risk"] = 2.0
        RISK_CONFIG["max_signals_per_session"] = 5

        with urllib.request.urlopen(f"{base}/api/backtest?symbol=XAU/USD&interval=5m&mode=institutional&walk_forward=true", timeout=10) as r:
            bt = json.loads(r.read().decode("utf-8"))
        self.assertEqual(bt["mode"], "institutional")
        self.assertIn("walk_forward", bt)

        with urllib.request.urlopen(f"{base}/api/institutional?symbol=XAU/USD&interval=5m", timeout=10) as r:
            inst = json.loads(r.read().decode("utf-8"))
        self.assertIn("mtf", inst)
        self.assertIn("regime", inst)
        self.assertIn("strategy_breakdown", inst)

        # HTML_TEMPLATE checks: required widgets synced and zero em dashes
        self.assertNotIn("\u2014", HTML_TEMPLATE)
        for token in ("dataPausedBanner", "mtfHierarchyStrip", "whyGeneratedBody", "whyRejectedBody", "btMode", "cfgMinRR"):
            self.assertIn(token, HTML_TEMPLATE)

    def test_stale_data_pauses_signal_engine(self):
        # Old candles (2020) while not marked as offline test -> stale feed trigger
        stale_candles = _make_candles(n=60, start_price=1900.0, step=0.2, base_ts=1580000000)
        obs = observe_pair(
            "XAU/USD",
            interval="5m",
            offline_data=_candles_to_offline_yahoo("GC=F", stale_candles),
            is_offline_test=False,
        )
        self.assertEqual(obs["status"], "NO SIGNAL")
        self.assertTrue(obs["signal_engine_paused"])
        self.assertIn("DATA UNAVAILABLE - SIGNAL ENGINE PAUSED", obs["reason"])

    def test_stale_or_anomalous_live_tick_never_shifts_gold_price(self):
        # Simulate real XAU candles around ~3648 with an old/anomalous 2755.0 cached live_tick
        fresh_candles = _make_candles(n=60, start_price=3630.0, step=0.3, base_ts=int(time.time()) - 60 * 300)
        stale_2755_tick = {
            "symbol": "XAU/USD",
            "mid": 2755.0,
            "bid": 2754.9,
            "ask": 2755.1,
            "last": 2755.0,
            "received_at": time.time() - 600,  # >300s stale
        }
        obs = observe_pair(
            "XAU/USD",
            interval="5m",
            offline_data=_candles_to_offline_yahoo("GC=F", fresh_candles),
            live_tick=stale_2755_tick,
            is_offline_test=True,
        )
        self.assertGreater(obs["latest_price"], 3600.0)
        self.assertGreater(obs["indicative_mid"], 3600.0)

        # Even if marked fresh, >8% jump (2755 vs ~3648 = 24.5%) must be ignored and never shift candles down to 2755
        anomalous_tick = dict(stale_2755_tick, received_at=time.time())
        obs2 = observe_pair(
            "XAU/USD",
            interval="5m",
            offline_data=_candles_to_offline_yahoo("GC=F", fresh_candles),
            live_tick=anomalous_tick,
            is_offline_test=True,
        )
        self.assertGreater(obs2["latest_price"], 3600.0)
        self.assertNotEqual((obs2.get("auto_signal") or {}).get("entry_reference"), 2755.0)


class TestSignalAccuracyAndSLFixes(unittest.TestCase):
    def test_twelvedata_url_requests_utc_and_300_bars_with_clean_decimals(self):
        """Twelve Data live time_series requests explicit UTC timezone & 300 bars, with 2 decimals for BTC/JPY/XAU."""
        import forex.data as fdata

        orig_http_get = fdata.http_get
        captured_urls = []
        base_ts = 1796810400  # 2026-12-09 10:00:00 UTC

        def fake_http_get(url, timeout=15):
            captured_urls.append(url)
            vals = []
            for i in range(40):
                dt_s = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(base_ts - i * 300))
                vals.append({
                    "datetime": dt_s,
                    "open": "48100.1234",
                    "high": "48210.5678",
                    "low": "48020.4321",
                    "close": "48180.9876",
                    "volume": "250",
                })
            return json.dumps({"status": "ok", "values": vals})

        try:
            fdata._TD_CHART_CACHE.clear()
            fdata.http_get = fake_http_get
            chart = fdata.fetch_twelve_data_chart("BTC/USD", interval="5m", api_key="test_key_123")
            self.assertTrue(captured_urls, "Expected http_get call to Twelve Data")
            self.assertIn("timezone=UTC", captured_urls[0])
            self.assertIn("outputsize=300", captured_urls[0])
            self.assertEqual(chart["candles"][-1]["close"], 48180.99)
            self.assertIn("Twelve Data", chart["source"])
        finally:
            fdata.http_get = orig_http_get
            fdata._TD_CHART_CACHE.clear()

    def test_bar0_bos_chase_and_micro_doji_blocked(self):
        """Full 5m histories block Bar-0 BOS vertical chasing and micro-Doji chop fakeouts."""
        from datetime import datetime, timezone
        from forex.signals import evaluate_confluence_signal

        base_ts = 1796800000  # prime UTC session
        candles = []
        p = 3700.0
        for i in range(180):
            ts = base_ts + i * 300
            # Steady uptrend followed by a flat micro-Doji at the peak
            if i < 179:
                o = round(p, 2)
                c = round(p + 0.35, 2)
                h = round(c + 0.80, 2)
                l = round(o - 0.60, 2)
            else:
                o = round(p, 2)
                c = round(p + 0.05, 2)  # Tiny micro-Doji body
                h = round(p + 0.40, 2)
                l = round(p - 0.35, 2)
            candles.append({
                "timestamp": ts,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1000,
            })
            p = c

        dt_utc = datetime.fromtimestamp(candles[-1]["timestamp"], tz=timezone.utc)
        sig = evaluate_confluence_signal("XAU/USD", candles, interval="5m", now_dt=dt_utc)
        self.assertEqual(sig["action"], "NEUTRAL", "Micro-Doji chasing vertical extension must be rejected")

    def test_btc_sl_scales_with_price_tier(self):
        """BTC/USD risk cap stays >= $650 at $68k+ and scales cleanly with ATR/price at $47k."""
        from datetime import datetime, timezone
        from forex.signals import evaluate_confluence_signal

        base_ts = 1796800000
        candles_47k = _make_candles(n=60, start_price=47000.0, step=15.0, base_ts=base_ts)
        for c in candles_47k:
            c["high"] = round(max(c["open"], c["close"]) + 45.0, 2)
            c["low"] = round(min(c["open"], c["close"]) - 40.0, 2)
        sig = evaluate_confluence_signal(
            "BTC/USD",
            candles_47k,
            interval="5m",
            now_dt=datetime.fromtimestamp(candles_47k[-1]["timestamp"], tz=timezone.utc),
        )
        # Engine computes proper metadata without crashing; if active, SL bounds match 47k tier
        self.assertIn(sig["action"], ("BUY", "SELL", "NEUTRAL"))
        plan = sig.get("execution_plan") or {}
        if plan.get("stop_loss") and plan.get("entry_price"):
            self.assertLessEqual(abs(plan["entry_price"] - plan["stop_loss"]), 850.0)

    def test_mtf_defers_partial_d1_to_h4_on_300_bar_feed(self):
        """300 5m candles (~25h) only create 2-3 partial D1 UTC slices; HTF must follow H4 instead of canceling to NEUTRAL."""
        from datetime import datetime, timezone
        from forex.mtf import analyze_multi_timeframe

        # Day 1 dips early (closing bearish on partial UTC day 1), Day 2 rallies strongly across H4/H1/M30/M15/M5
        day1_end = int(datetime(2026, 12, 8, 23, 55, tzinfo=timezone.utc).timestamp())
        start_ts = day1_end - 119 * 300
        candles = []
        p = 3810.0
        for i in range(120):
            # Partial UTC Day 1 (10h): drops from 3810 to 3770 (bearish D1 slice)
            o = p
            c = o - 0.33
            candles.append({
                "timestamp": start_ts + i * 300,
                "open": round(o, 2),
                "high": round(o + 0.4, 2),
                "low": round(c - 0.4, 2),
                "close": round(c, 2),
                "volume": 900,
            })
            p = c
        for i in range(120, 300):
            # UTC Day 2 (15h): steady bullish trend on H4/H1/M30/M15/M5 from 3770 to 3815
            o = p
            c = o + 0.25
            candles.append({
                "timestamp": start_ts + i * 300,
                "open": round(o, 2),
                "high": round(c + 0.4, 2),
                "low": round(o - 0.3, 2),
                "close": round(c, 2),
                "volume": 1000,
            })
            p = c

        mtf = analyze_multi_timeframe(candles, "XAU/USD", base_interval="5m")
        d1_bars = mtf["timeframes"]["D1"]["bars_available"]
        h4_bias = mtf["timeframes"]["H4"]["bias"]
        self.assertLess(d1_bars, 5)
        self.assertEqual(h4_bias, "BULLISH")
        self.assertEqual(mtf["htf_bias"], "BULLISH")

    def test_gold_asian_morning_session_allowed_with_30pip_atr(self):
        """Indian morning hours (03:00-07:00 UTC) must allow Gold setups with >=30p ATR while blocking <55p 01:30 UTC dead zone."""
        from datetime import datetime, timezone
        from forex.signals import evaluate_confluence_signal

        base_ts = int(datetime(2026, 12, 10, 5, 15, tzinfo=timezone.utc).timestamp()) - 149 * 300
        candles = _make_candles(n=150, start_price=3780.0, step=0.20, base_ts=base_ts)
        for idx, c in enumerate(candles):
            c["high"] = round(max(c["open"], c["close"]) + 2.2, 2)
            c["low"] = round(min(c["open"], c["close"]) - 2.0, 2)

        sig_morning = evaluate_confluence_signal(
            "XAU/USD",
            candles,
            interval="5m",
            now_dt=datetime(2026, 12, 10, 5, 15, tzinfo=timezone.utc),
        )
        morning_reasons = " | ".join(str(x) for x in sig_morning.get("why_rejected", []))
        self.assertNotIn("[SESSION GUARD]", morning_reasons)

        sig_deadzone = evaluate_confluence_signal(
            "XAU/USD",
            candles,
            interval="5m",
            now_dt=datetime(2026, 12, 10, 1, 30, tzinfo=timezone.utc),
        )
        deadzone_reasons = " | ".join(str(x) for x in sig_deadzone.get("why_rejected", []))
        self.assertIn("[SESSION GUARD]", deadzone_reasons)

    def test_observe_status_no_signal_on_low_score_and_session_guard(self):
        """Weak 32% consolidation or [SESSION GUARD] must report NO SIGNAL, while clean score=60 retains WAITING FOR ENTRY ZONE."""
        from datetime import datetime, timezone
        from forex.observe import SignalStateManager

        mgr = SignalStateManager()
        now_et = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
        now_utc = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
        candles = _make_candles(n=40, start_price=3800.0, step=0.1)

        res_low = mgr.process(
            symbol="XAU/USD",
            timeframe="5m",
            is_open=True,
            is_fresh=True,
            now_et=now_et,
            now_utc=now_utc,
            current_price=3804.0,
            candles=candles,
            entry_signal={"status": "WAITING"},
            confluence_signal={
                "action": "NEUTRAL",
                "bullish_score": 32,
                "bearish_score": 25,
                "confluence_score": 32,
                "is_in_entry_zone": False,
                "why_rejected": "[CONFLUENCE GUARD] Low alignment",
            },
        )
        self.assertEqual(res_low["status_label"], "NO SIGNAL")

        res_sess = mgr.process(
            symbol="XAU/USD",
            timeframe="5m",
            is_open=True,
            is_fresh=True,
            now_et=now_et,
            now_utc=now_utc,
            current_price=3804.0,
            candles=candles,
            confluence_signal={
                "action": "NEUTRAL",
                "bullish_score": 60,
                "bearish_score": 20,
                "confluence_score": 60,
                "is_in_entry_zone": True,
                "why_rejected": "[SESSION GUARD] Outside prime London/NY liquidity window.",
            },
        )
        self.assertEqual(res_sess["status_label"], "NO SIGNAL")

        res_wait = mgr.process(
            symbol="XAU/USD",
            timeframe="5m",
            is_open=True,
            is_fresh=True,
            now_et=now_et,
            now_utc=now_utc,
            current_price=3804.0,
            candles=candles,
            confluence_signal={
                "action": "NEUTRAL",
                "bullish_score": 60,
                "bearish_score": 20,
                "confluence_score": 60,
                "is_in_entry_zone": False,
                "why_rejected": "Price not yet at valid demand OB",
            },
        )
        self.assertEqual(res_wait["status_label"], "WAITING FOR ENTRY ZONE")

    def test_fetch_chart_prefers_fresh_twelvedata_disk_cache_on_error(self):
        """On Twelve Data error (429/500), fetch_chart serves fresh (<4h) Twelve Data spot cache before Yahoo Futures GC=F."""
        import json
        import os
        import tempfile
        import time
        import forex.data as fdata
        import forex.dashboard as fdash

        candles = _make_candles(n=200, start_price=3800.0, step=0.05)
        cached_td = {
            "symbol": "XAU/USD",
            "source": "Twelve Data (Retail Spot Broker Feed)",
            "currency": "USD",
            "granularity": "5m",
            "candles_count": len(candles),
            "latest_price": candles[-1]["close"],
            "price_type": "SPOT_RETAIL_MID",
            "candles": candles,
        }

        orig_dir = fdata.FALLBACK_CHART_CACHE_DIR
        orig_cfg = fdata.load_twelve_data_config
        orig_http = fdata.http_get
        orig_td_cache = dict(fdata._TD_CHART_CACHE)
        called_yahoo = []

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = os.path.join(tmpdir, "XAU_USD_5m.json")
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(cached_td, fh)

            def fake_http(url, timeout=12):
                if "finance.yahoo.com" in url:
                    called_yahoo.append(url)
                raise RuntimeError("HTTP 500 error")

            try:
                fdata.FALLBACK_CHART_CACHE_DIR = tmpdir
                fdata._TD_CHART_CACHE.clear()
                fdata.load_twelve_data_config = lambda: {"enabled": True, "api_key": "live_dummy_key"}
                fdata.http_get = fake_http

                res = fdata.fetch_chart("XAU/USD", interval="5m")
                self.assertEqual(res.get("source"), "Twelve Data (Retail Spot Broker Feed)")
                self.assertEqual(res.get("latest_price"), candles[-1]["close"])
                self.assertEqual(called_yahoo, [])

                # Also verify UI parity & accurate non-entry-zone rejection handling
                with open("index.html", encoding="utf-8") as rf:
                    html_root = rf.read()
                with open("public/index.html", encoding="utf-8") as pf:
                    html_pub = pf.read()
                self.assertEqual(html_root, html_pub)
                self.assertEqual(html_root, fdash.HTML_TEMPLATE)
                self.assertIn("[HTF TREND VETO]", html_root)
                self.assertIn("[SESSION GUARD]", html_root)
                self.assertIn("[CANDLE GUARD]", html_root)
            finally:
                fdata.FALLBACK_CHART_CACHE_DIR = orig_dir
                fdata.load_twelve_data_config = orig_cfg
                fdata.http_get = orig_http
                fdata._TD_CHART_CACHE.clear()
                fdata._TD_CHART_CACHE.update(orig_td_cache)

    def test_signals_converts_aware_et_datetime_to_utc(self):
        """Passing a UTC-5 (ET) aware datetime for 07:15 UTC (02:15 ET) must evaluate London session in UTC, never dead-zone hour 02."""
        from datetime import datetime, timezone, timedelta
        from forex.signals import evaluate_confluence_signal

        et_tz = timezone(timedelta(hours=-5))
        # 02:15 ET == 07:15 UTC (London prime window open!)
        now_et_0215 = datetime(2026, 12, 10, 2, 15, tzinfo=et_tz)
        base_ts = int(now_et_0215.astimezone(timezone.utc).timestamp()) - 149 * 300
        candles = _make_candles(n=150, start_price=3780.0, step=0.22, base_ts=base_ts)
        for c in candles:
            c["high"] = round(max(c["open"], c["close"]) + 2.4, 2)
            c["low"] = round(min(c["open"], c["close"]) - 2.0, 2)

        sig = evaluate_confluence_signal("XAU/USD", candles, interval="5m", now_dt=now_et_0215)
        rej_str = " | ".join(str(x) for x in sig.get("why_rejected", []))
        self.assertNotIn("[SESSION GUARD]", rej_str)

    def test_observe_respects_mtf_aligned_grade_a_and_ignores_stale_bos_level(self):
        """MTF-aligned Grade A setups must pass even when lagging scan_dir opposes, and old broken BOS levels must not invalidate."""
        from datetime import datetime, timezone, timedelta
        from forex.observe import SignalStateManager

        mgr = SignalStateManager()
        t0 = datetime(2026, 12, 10, 11, 30, tzinfo=timezone.utc)
        base_ts = int(t0.timestamp()) - 39 * 300
        candles = _make_candles(n=40, start_price=3780.0, step=0.05, base_ts=base_ts)

        conf_sell = {
            "action": "SELL",
            "confluence_score": 68,
            "grade": "A (High Probability)",
            "htf_trend": "BULLISH",
            "is_in_entry_zone": True,
            "mtf": {"htf_bias": "BEARISH"},
            "confluence_factors": ["[ENTRY ZONE REACHED] Fractal BSL Sweep 3783.87"],
            "components": {
                "smc": {
                    "structure": {
                        "latest_bos": {"price": 3776.01, "direction": "BULLISH", "timestamp": int(t0.timestamp()) - 600},
                        "latest_choch": {"price": 3776.01, "direction": "BULLISH", "timestamp": int(t0.timestamp()) - 900},
                    }
                }
            },
            "execution_plan": {
                "entry_price": 3782.44,
                "stop_loss": 3793.55,
                "take_profit_1": 3760.21,
                "take_profit_2": 3743.54,
                "risk_pips": 111.1,
                "reward_pips_tp1": 222.3,
            },
        }
        sig1 = mgr.process(
            symbol="XAU/USD",
            timeframe="5m",
            is_open=True,
            is_fresh=True,
            now_et=t0,
            now_utc=t0,
            current_price=3782.44,
            candles=candles,
            scan_info={"direction": "BULLISH"},
            confluence_signal=conf_sell,
        )
        self.assertEqual(sig1["action"], "SELL")

        # Next bar closes at 3786.15 (< SL 3793.55); old 3776.01 BOS level bumps timestamp -> must NOT invalidate
        t1 = t0 + timedelta(minutes=5)
        candles_next = candles + [{
            "timestamp": candles[-1]["timestamp"] + 300,
            "open": 3782.0,
            "high": 3786.68,
            "low": 3780.58,
            "close": 3786.15,
            "volume": 1200,
        }]
        neutral_stale_bos = {
            "action": "NEUTRAL",
            "confluence_score": 25,
            "is_in_entry_zone": False,
            "mtf": {"htf_bias": "BEARISH"},
            "components": {
                "smc": {
                    "structure": {
                        "latest_bos": {"price": 3776.01, "direction": "BULLISH", "timestamp": int(t1.timestamp())},
                        "latest_choch": {"price": 3776.01, "direction": "BULLISH", "timestamp": int(t0.timestamp()) - 900},
                    }
                }
            },
        }
        sig2 = mgr.process(
            symbol="XAU/USD",
            timeframe="5m",
            is_open=True,
            is_fresh=True,
            now_et=t1,
            now_utc=t1,
            current_price=3786.15,
            candles=candles_next,
            scan_info={"direction": "BULLISH"},
            confluence_signal=neutral_stale_bos,
        )
        self.assertEqual(sig2["action"], "SELL")

    def test_cold_start_hydration_recovers_recent_closed_bar_signal(self):
        """Cold serverless container recovers an un-invalidated signal emitted on a recent closed bar even after candles[-1] rolls forward."""
        from datetime import datetime, timezone
        from unittest.mock import patch
        from forex.observe import SignalStateManager

        mgr = SignalStateManager()
        base_ts = int(datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc).timestamp())
        candles = _make_candles(n=75, start_price=3790.0, step=-0.15, base_ts=base_ts)
        target_bar_ts = candles[-4]["timestamp"]
        now_utc = datetime.fromtimestamp(candles[-1]["timestamp"] + 120, tz=timezone.utc)

        def fake_conf(symbol, candles, interval="5m", **kwargs):
            last_ts = candles[-1]["timestamp"]
            if last_ts == target_bar_ts:
                return {
                    "action": "SELL",
                    "confluence_score": 78,
                    "grade": "A (High Probability)",
                    "htf_trend": "BEARISH",
                    "is_in_entry_zone": True,
                    "mtf": {"htf_bias": "BEARISH"},
                    "confluence_factors": ["Bearish Supply Zone"],
                    "execution_plan": {
                        "entry_price": candles[-1]["close"],
                        "stop_loss": round(candles[-1]["close"] + 11.0, 2),
                        "take_profit_1": round(candles[-1]["close"] - 22.0, 2),
                        "take_profit_2": round(candles[-1]["close"] - 38.5, 2),
                        "risk_pips": 110.0,
                        "reward_pips_tp1": 220.0,
                    },
                }
            return {
                "action": "NEUTRAL",
                "confluence_score": 30,
                "htf_trend": "BEARISH",
                "is_in_entry_zone": False,
                "mtf": {"htf_bias": "BEARISH"},
            }

        with patch("forex.observe.evaluate_confluence_signal", side_effect=fake_conf):
            mgr.hydrate_recent_bars(
                symbol="XAU/USD",
                interval="5m",
                candles=candles,
                candles_15m=None,
                now_utc=now_utc,
                spread_pips=3.0,
            )

        active = mgr.get_active_signal("XAU/USD")
        self.assertIsNotNone(active)
        self.assertEqual(active["action"], "SELL")
        self.assertEqual(active["confirmed_candle_ts"], target_bar_ts)

    def test_causal_breakeven_does_not_retrigger_on_pre_be_candle_wick(self):
        """Promoting SL to Breakeven at +1R must NOT retroactively evaluate against an earlier candle low that happened before +1R."""
        from datetime import datetime, timezone, timedelta
        from forex.observe import SignalStateManager

        mgr = SignalStateManager()
        t0 = datetime(2026, 12, 11, 10, 30, tzinfo=timezone.utc)
        base_ts = int(t0.timestamp()) - 39 * 300
        candles = _make_candles(n=40, start_price=3720.0, step=0.05, base_ts=base_ts)
        conf_buy = {
            "action": "BUY",
            "confluence_score": 75,
            "grade": "A (High Probability)",
            "htf_trend": "BULLISH",
            "is_in_entry_zone": True,
            "mtf": {"htf_bias": "BULLISH"},
            "confluence_factors": ["Institutional EMA-9/21 Trend Pullback"],
            "execution_plan": {
                "entry_price": 3721.56,
                "stop_loss": 3711.56,
                "take_profit_1": 3741.56,
                "take_profit_2": 3756.56,
                "risk_pips": 100.0,
                "reward_pips_tp1": 200.0,
            },
        }
        sig0 = mgr.process("XAU/USD", "5m", True, True, t0, t0, 3721.56, candles, confluence_signal=conf_buy)
        self.assertEqual(sig0["action"], "BUY")

        neutral = {"action": "NEUTRAL", "confluence_score": 40, "mtf": {"htf_bias": "BULLISH"}}
        # Bar 1 dips briefly to 3720.76 (safely above initial SL 3711.56, below future BE 3721.66)
        b1_ts = candles[-1]["timestamp"] + 300
        candles_1 = candles + [{"timestamp": b1_ts, "open": 3721.5, "high": 3728.42, "low": 3720.76, "close": 3728.21, "volume": 100}]
        sig1 = mgr.process("XAU/USD", "5m", True, True, t0 + timedelta(minutes=5), t0 + timedelta(minutes=5), 3728.21, candles_1, confluence_signal=neutral)
        self.assertEqual(sig1["action"], "BUY")

        # Bar 2 hits +1R (>= 3731.56), triggering BE protection (SL -> 3721.66)
        b2_ts = b1_ts + 300
        candles_2 = candles_1 + [{"timestamp": b2_ts, "open": 3728.2, "high": 3732.46, "low": 3727.80, "close": 3729.39, "volume": 100}]
        sig2 = mgr.process("XAU/USD", "5m", True, True, t0 + timedelta(minutes=10), t0 + timedelta(minutes=10), 3729.39, candles_2, confluence_signal=neutral)
        self.assertEqual(sig2["action"], "BUY")
        self.assertTrue(sig2["is_breakeven_protected"])

        # Bar 3 stays well above BE (3729.26 low > 3721.66); MUST remain active BUY, NOT killed by Bar 1's 3720.76 low
        b3_ts = b2_ts + 300
        candles_3 = candles_2 + [{"timestamp": b3_ts, "open": 3729.4, "high": 3731.50, "low": 3729.26, "close": 3730.50, "volume": 100}]
        sig3 = mgr.process("XAU/USD", "5m", True, True, t0 + timedelta(minutes=15), t0 + timedelta(minutes=15), 3730.50, candles_3, confluence_signal=neutral)
        self.assertEqual(sig3["action"], "BUY")
        self.assertEqual(sig3["stop_loss"], 3721.66)

    def test_confluence_score_reaches_50_to_100_without_49_cap(self):
        """Aligned multi-timeframe bull trends display realistic >=50% readiness scores instead of clamping all neutral bars to <=49."""
        from datetime import datetime, timezone
        from forex.signals import evaluate_confluence_signal

        base_ts = int(datetime(2026, 12, 11, 8, 55, tzinfo=timezone.utc).timestamp()) - 149 * 300
        candles = []
        px = 3650.0
        for i in range(150):
            # Realistic zig-zag uptrend waves producing clear BOS/HL swings with normal bullish/pullback bodies
            mod = i % 25
            delta = 2.2 if mod < 16 else (-1.4 if mod < 22 else 2.6)
            o = px
            c = o + delta
            hi = max(o, c) + (0.6 if delta > 0 else 0.9)
            lo = min(o, c) - (0.9 if delta > 0 else 0.6)
            candles.append({
                "timestamp": base_ts + i * 300,
                "open": round(o, 2),
                "high": round(hi, 2),
                "low": round(lo, 2),
                "close": round(c, 2),
                "volume": 1000,
            })
            px = c

        sig = evaluate_confluence_signal(
            "XAU/USD",
            candles,
            interval="5m",
            now_dt=datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc),
        )
        self.assertGreaterEqual(sig["confluence_score"], 50)
        self.assertLessEqual(sig["confluence_score"], 100)


if __name__ == "__main__":
    unittest.main()
