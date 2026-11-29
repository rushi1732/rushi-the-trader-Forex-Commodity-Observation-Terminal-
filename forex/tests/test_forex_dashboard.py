"""Unit tests for the browser-based Paper Observation Dashboard.

Verifies:
- Dashboard HTML contains required safety banners and Gold futures disclaimers.
- Strictly forbids 'aggregate bank feeds' wording for Gold.
- API endpoints enforce paper_mode and return valid observation state.
- Stale/closed market states return 'NO SIGNAL' / closed market indicators.
- Paper simulation calculates realistic fills without live broker execution.
"""

import json
import threading
import time
import unittest
import urllib.request
import urllib.parse
from http.server import HTTPServer
from forex.dashboard import DashboardRequestHandler, HTML_TEMPLATE, PAPER_JOURNAL, GOLD_CALIBRATION, TWELVE_DATA_CONFIG
from forex.data import parse_twelve_data_chart, fetch_twelve_data_chart


class TestForexDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Configure offline mock chart data so tests do not rely on external networks
        mock_fx = {
            "chart": {
                "result": [{
                    "meta": {"currency": "USD", "symbol": "EURUSD=X"},
                    "timestamp": [1792483200 + i * 300 for i in range(25)],
                    "indicators": {"quote": [{
                        "open": [1.0850] * 25,
                        "high": [1.0860] * 25,
                        "low": [1.0840] * 25,
                        "close": [1.0855] * 25,
                        "volume": [1000] * 25,
                    }]}
                }],
                "error": None,
            }
        }
        mock_gold = {
            "chart": {
                "result": [{
                    "meta": {"currency": "USD", "symbol": "GC=F"},
                    "timestamp": [1792483200 + i * 300 for i in range(25)],
                    "indicators": {"quote": [{
                        "open": [2740.0] * 25,
                        "high": [2745.0] * 25,
                        "low": [2738.0] * 25,
                        "close": [2742.0] * 25,
                        "volume": [100] * 25,
                    }]}
                }],
                "error": None,
            }
        }
        DashboardRequestHandler.OFFLINE_DATA = {
            "EURUSD=X": mock_fx,
            "EUR/USD": mock_fx,
            "GC=F": mock_gold,
            "XAU/USD": mock_gold,
        }

        # Start test HTTP server on an ephemeral loopback port
        cls.server = HTTPServer(("127.0.0.1", 0), DashboardRequestHandler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        DashboardRequestHandler.OFFLINE_DATA = None
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        from forex.dashboard import RISK_CONFIG, PAPER_JOURNAL
        RISK_CONFIG["daily_loss_limit_usd"] = 150.0
        RISK_CONFIG["max_risk_per_trade_usd"] = 50.0
        RISK_CONFIG["max_open_positions"] = 3
        PAPER_JOURNAL.clear()
        PAPER_JOURNAL.extend([
            {
                "id": "SIM-101",
                "symbol": "XAU/USD",
                "side": "BUY",
                "simulated_fill": 2740.18,
                "stop_price": 2735.00,
                "target_price": 2750.54,
                "lot_size": 0.10,
                "units": 10,
                "unit_label": "oz",
                "risk_usd": 50.00,
                "pnl_usd": 0.0,
                "timestamp": "2026-10-30 09:15 ET",
                "status": "OPEN",
                "note": "London session simulated breakout setup",
            }
        ])

    def test_dashboard_html_safety_banners(self):
        """Verify dashboard HTML contains mandatory paper-only safety ribbons and notices."""
        url = f"http://127.0.0.1:{self.port}/"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Paper-Trading-Only"), "true")
            html = resp.read().decode("utf-8")

        # Required safety notices
        self.assertIn("SIMULATED PAPER OBSERVATION ONLY", html)
        self.assertIn("ZERO BROKER CONNECTIVITY", html)
        self.assertIn("Futures Benchmark", html)
        self.assertIn("not OTC spot/interbank aggregate feeds", html)
        self.assertIn("COMEX Gold Futures (GC=F)", html)

        # Strictly forbid old 'aggregate bank feeds' wording for Gold
        self.assertNotIn("aggregate bank feeds", html.lower())

    def test_api_pairs(self):
        """Verify /api/pairs returns list of supported currency and commodity pairs."""
        url = f"http://127.0.0.1:{self.port}/api/pairs"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            pairs = json.loads(resp.read().decode("utf-8"))
            self.assertIn("XAU/USD", pairs)
            self.assertIn("BTC/USD", pairs)
            self.assertEqual(len(pairs), 2)

    def test_api_observe_xau_gold(self):
        """Verify /api/observe for XAU/USD identifies GC=F futures benchmark and paper mode."""
        url = f"http://127.0.0.1:{self.port}/api/observe?symbol=XAU/USD"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))

        self.assertEqual(data["symbol"], "XAU/USD")
        self.assertTrue(data.get("paper_mode"))
        self.assertIn("COMEX Gold Futures", data.get("source", ""))
        self.assertIn("not OTC spot interbank feeds", data.get("disclaimer", ""))
        self.assertNotIn("aggregate bank feeds", data.get("source", "").lower())
        self.assertNotIn("aggregate bank feeds", data.get("disclaimer", "").lower())

    def test_api_observe_closed_or_stale_shows_no_signal(self):
        """Verify that when market is closed, observe endpoint returns status NO SIGNAL with reason."""
        url = f"http://127.0.0.1:{self.port}/api/observe?symbol=EUR/USD"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))

        # On weekend or outside session, status must be NO SIGNAL with explicit reason
        if data.get("status") == "NO SIGNAL":
            self.assertTrue("reason" in data)
            self.assertTrue("closed" in data["reason"].lower() or "stale" in data["reason"].lower())

    def test_api_paper_simulate(self):
        """Verify /api/paper/simulate calculates paper fill, lot size, and USD risk."""
        url = f"http://127.0.0.1:{self.port}/api/paper/simulate"
        payload = {
            "symbol": "XAU/USD",
            "side": "BUY",
            "entry_price": 2740.00,
            "stop_price": 2735.00,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            sim = json.loads(resp.read().decode("utf-8"))

        self.assertTrue(sim["allowed"])
        self.assertEqual(sim["lot_size"], 0.10)
        self.assertEqual(sim["units"], 10)  # 10 oz
        self.assertAlmostEqual(sim["max_loss_usd"], 50.0, places=1)
        self.assertEqual(sim["warning"], "SIMULATED  -  NOT A REAL TRADE")

    def test_api_paper_journal_crud(self):
        """Verify journal listing and adding new simulated entries."""
        # 1. Fetch current journal
        url = f"http://127.0.0.1:{self.port}/api/paper/journal"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            initial = json.loads(resp.read().decode("utf-8"))
            self.assertIsInstance(initial, list)

        # 2. Add simulated paper trade
        new_trade = {
            "symbol": "EUR/USD",
            "side": "BUY",
            "simulated_fill": 1.0865,
            "stop_price": 1.0845,
            "target_price": 1.0905,
            "note": "Unit test journal injection"
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(new_trade).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["success"])
            self.assertEqual(res["entry"]["symbol"], "EUR/USD")
            self.assertEqual(res["entry"]["status"], "OPEN")

    def test_api_skills_returns_all_11_skills(self):
        """Verify /api/skills returns all 11 modular skills with roles, inputs, and outputs."""
        url = f"http://127.0.0.1:{self.port}/api/skills"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Paper-Trading-Only"), "true")
            skills = json.loads(resp.read().decode("utf-8"))

        self.assertEqual(len(skills), 11)
        expected_ids = {
            "trader-scanner", "trader-news", "trader-analyst",
            "trader-entry", "trader-exit", "trader-risk",
            "trader-budget", "trader-broker", "trader-alerts",
            "trader-pelosi", "trader-timemachine"
        }
        actual_ids = {s["id"] for s in skills}
        self.assertEqual(actual_ids, expected_ids)

        for s in skills:
            self.assertIn("name", s)
            self.assertIn("folder", s)
            self.assertIn("role", s)
            self.assertIn("inputs", s)
            self.assertIn("outputs", s)
            self.assertIn("status", s)
            self.assertTrue(len(s["inputs"]) > 0)
            self.assertTrue(len(s["outputs"]) > 0)

    def test_broker_skill_strictly_disabled(self):
        """Verify trader-broker is strictly labeled 'Disabled  -  no execution' and rejects run requests."""
        url_skills = f"http://127.0.0.1:{self.port}/api/skills"
        with urllib.request.urlopen(url_skills, timeout=5) as resp:
            skills = json.loads(resp.read().decode("utf-8"))
        broker_skill = next(s for s in skills if s["id"] == "trader-broker")
        self.assertEqual(broker_skill["status"], "Disabled  -  no execution")
        self.assertFalse(broker_skill["is_executable"])

        # Attempt to trigger trader-broker
        url_run = f"http://127.0.0.1:{self.port}/api/skills/run"
        payload = {"skill_id": "trader-broker", "input": "place_stock_order"}
        req = urllib.request.Request(
            url_run,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertFalse(res["allowed"])
            self.assertEqual(res["status"], "Disabled  -  no execution")
            self.assertIn("Disabled  -  no execution", res["error"])
            self.assertIn("trader-broker IS DISABLED", res["output"])

    def test_api_skills_run_paper_simulation(self):
        """Verify analytical skills return valid paper simulation outputs without broker access."""
        url = f"http://127.0.0.1:{self.port}/api/skills/run"
        test_skills = ["trader-scanner", "trader-entry", "trader-exit", "trader-risk", "trader-budget", "trader-timemachine"]

        for sk in test_skills:
            payload = {"skill_id": sk, "input": "test-paper"}
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(res["allowed"], f"Skill {sk} should allow paper simulation")
                self.assertIn("output", res)
                self.assertTrue(len(res["output"]) > 20)

    def test_dashboard_html_renders_11_skills(self):
        """Verify dashboard HTML includes the 11 skills container and dynamic loader."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        self.assertIn("11 Modular Trading Skills", html)
        self.assertIn("skillsContainer", html)
        self.assertIn("fetchSkills", html)
        self.assertIn("runSkill", html)
        self.assertIn("PACK: 10 PAPER ACTIVE / 1 DISABLED", html)

    def test_dashboard_html_auto_signal_engine(self):
        """Verify dashboard HTML contains Automatic Signal Engine hero card and elements."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        self.assertIn("Automatic Signal Engine", html)
        self.assertIn("autoSignalHero", html)
        self.assertIn("autoSignalBadge", html)
        self.assertIn("autoSignalAction", html)
        self.assertIn("autoSignalReason", html)
        self.assertIn("btnLogAutoSignal", html)
        self.assertIn("autoSignalStrategy", html)
        self.assertIn("autoSignalTimeframe", html)
        self.assertIn("autoSignalEntry", html)
        self.assertIn("autoSignalStop", html)
        self.assertIn("autoSignalTarget", html)
        self.assertIn("autoSignalTarget2", html)
        self.assertIn("autoSignalConfluence", html)
        self.assertIn("autoSignalRR", html)
        self.assertIn("autoSignalTime", html)
        self.assertIn("const elStrategy = document.getElementById('autoSignalStrategy')", html)
        self.assertIn("const elEntry = document.getElementById('autoSignalEntry')", html)
        self.assertIn("const elStop = document.getElementById('autoSignalStop')", html)

    def test_api_paper_log_signal_success(self):
        """Verify confirmed automatic signal is logged into paper journal with AUTO- prefix."""
        url = f"http://127.0.0.1:{self.port}/api/paper/log-signal"
        payload = {
            "symbol": "XAU/USD",
            "action": "BUY",
            "entry_reference": 2742.0,
            "stop_loss": 2735.0,
            "take_profit": 2756.0,
            "strategy": "trader-scanner (Asian Breakout) + trader-entry (Candle Close) + trader-exit (2R Plan)",
            "timeframe": "5m",
            "reason": "Confirmed BUY breakout beyond 2740.00",
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["success"])
            entry = res["entry"]
            self.assertTrue(entry["id"].startswith("AUTO-"))
            self.assertEqual(entry["side"], "BUY")
            self.assertEqual(entry["symbol"], "XAU/USD")
            self.assertEqual(entry["simulated_fill"], 2742.0)
            self.assertEqual(entry["unit_label"], "oz")
            self.assertIn("Asian Breakout", entry["note"])

    def test_api_paper_log_signal_rejects_no_signal(self):
        """Verify /api/paper/log-signal refuses to log unconfirmed NO SIGNAL states."""
        url = f"http://127.0.0.1:{self.port}/api/paper/log-signal"
        payload = {
            "symbol": "EUR/USD",
            "action": "NO SIGNAL",
            "reason": "Market closed",
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.fail("Expected HTTP 400 Bad Request")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)
            err_data = json.loads(e.read().decode("utf-8"))
            self.assertIn("Cannot log journal entry when signal is NO SIGNAL", err_data["error"])

    def test_dashboard_html_new_components(self):
        """Verify dashboard HTML contains chart canvas, backtest UI, data health bar, and CSV export."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        # Chart components
        self.assertIn('id="chartCanvas"', html)
        self.assertIn('id="chartStatsBar"', html)
        self.assertIn('id="chartTitle"', html)
        self.assertIn("EMA 9", html)
        self.assertIn("EMA 21", html)

        # Backtest panel
        self.assertIn('id="backtestMetrics"', html)
        self.assertIn('id="btWinRate"', html)
        self.assertIn('id="btProfitFactor"', html)
        self.assertIn('id="btNetPnl"', html)
        self.assertIn("Historical Strategy Backtest", html)

        # Data health status bar
        self.assertIn('class="health-bar"', html)
        self.assertIn('id="healthBenchmark"', html)

        # Risk modal & paper journal removed check
        self.assertIn('id="riskModal"', html)
        self.assertNotIn("Paper Observation Journal (Simulated Positions)", html)

    def test_api_chart_endpoint(self):
        """Verify /api/chart returns candles, EMA indicators, and benchmark notice."""
        url = f"http://127.0.0.1:{self.port}/api/chart?symbol=XAU/USD&interval=5m"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["symbol"], "XAU/USD")
            self.assertEqual(data["interval"], "5m")
            self.assertTrue(len(data["candles"]) > 0)
            self.assertIn("ema9", data)
            self.assertIn("ema21", data)
            self.assertIn("signal_markers", data)
            self.assertIn("COMEX Gold Futures", data["benchmark_notice"])

    def test_api_backtest_endpoint(self):
        """Verify /api/backtest executes historical replay and returns performance metrics."""
        url = f"http://127.0.0.1:{self.port}/api/backtest?symbol=XAU/USD&interval=5m&range=5d"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["status"], "COMPLETED")
            self.assertEqual(data["symbol"], "XAU/USD")
            self.assertIn("summary", data)
            summary = data["summary"]
            self.assertIn("win_rate_pct", summary)
            self.assertIn("total_trades", summary)
            self.assertIn("profit_factor", summary)
            self.assertIn("net_pnl_usd", summary)
            self.assertIn("disclaimer", data)

    def test_api_health_endpoint(self):
        """Verify /api/health returns feed status, GC=F benchmark verification, and broker disconnect."""
        url = f"http://127.0.0.1:{self.port}/api/health?symbol=XAU/USD"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["status"], "HEALTHY")
            self.assertTrue(data["benchmark_verified"])
            self.assertTrue(data["broker_disconnected"])
            self.assertIn("COMEX Gold Futures", data["benchmark_notice"])

    def test_api_config_get_and_post(self):
        """Verify /api/config allows reading and updating risk limits."""
        url = f"http://127.0.0.1:{self.port}/api/config"
        # GET config
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            cfg = json.loads(resp.read().decode("utf-8"))
            self.assertIn("daily_loss_limit_usd", cfg)
            self.assertIn("max_risk_per_trade_usd", cfg)
            self.assertIn("max_open_positions", cfg)
            self.assertTrue(cfg.get("paper"))

        # POST config
        update_payload = {
            "daily_loss_limit_usd": 200.0,
            "max_risk_per_trade_usd": 75.0,
            "max_open_positions": 4,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(update_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["success"])
            self.assertEqual(res["config"]["daily_loss_limit_usd"], 200.0)
            self.assertEqual(res["config"]["max_risk_per_trade_usd"], 75.0)
            self.assertEqual(res["config"]["max_open_positions"], 4)

    def test_api_paper_journal_export_csv(self):
        """Verify /api/paper/journal/export returns valid text/csv format."""
        url = f"http://127.0.0.1:{self.port}/api/paper/journal/export"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/csv", resp.headers.get("Content-Type", ""))
            csv_content = resp.read().decode("utf-8")
            self.assertIn("ID,Symbol,Side,SimulatedFill,StopLoss,TakeProfit,LotSize,Units,RiskUSD,PnLUSD,Timestamp,Status,Strategy", csv_content)

    def test_twelve_data_websocket_client_present_in_html(self):
        """Verify HTML includes Twelve Data Real-Time WebSocket connection, reconnect logic, and BTC/USD support."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        self.assertIn("wss://ws.twelvedata.com/v1/quotes/price", html)
        self.assertIn("initTwelveDataWebSocket", html)
        self.assertIn("scheduleTwelveDataWsReconnect", html)
        self.assertIn("renderLiveRealtimeTick", html)
        self.assertIn("BTC/USD", html)
        self.assertIn("Twelve Data Real-Time", html)
        self.assertNotIn("wss://stream.binance.com", html)
        self.assertNotIn("PAXG/USDT", html)

    def test_api_tick_ingestion_and_journal_sync(self):
        """Verify /api/tick ingests live ticks and auto-resolves paper journal positions on hit TP."""
        from forex.dashboard import LIVE_TICKS, PAPER_JOURNAL
        # Ensure SIM-101 is OPEN with target 2750.54
        trade = next((t for t in PAPER_JOURNAL if t.get("id") == "SIM-101"), None)
        self.assertIsNotNone(trade)
        self.assertEqual(trade["status"], "OPEN")

        # Send tick higher than take-profit
        url = f"http://127.0.0.1:{self.port}/api/tick"
        payload = {
            "symbol": "XAU/USD",
            "mid": 2755.00,
            "bid": 2754.90,
            "ask": 2755.10,
            "last": 2755.00,
            "timestamp": int(time.time() * 1000)
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["success"])

        # Verify tick cached
        self.assertIn("XAU/USD", LIVE_TICKS)
        self.assertEqual(LIVE_TICKS["XAU/USD"]["mid"], 2755.00)

        # Verify SIM-101 position resolved to HIT TP
        self.assertEqual(trade["status"], "CLOSED (HIT TP)")
        self.assertEqual(trade["exit_price"], 2750.54)
        self.assertAlmostEqual(trade["pnl_usd"], 100.0, places=1)

    def test_gold_spot_calibration_api_and_html(self):
        """Verify calibration modal, buttons, GET/POST /api/calibrate endpoints, and chart offset."""
        from forex.dashboard import GOLD_CALIBRATION
        # 1. HTML check
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("calibrateModal", html)
        self.assertIn("openCalibrateModal", html)
        self.assertIn("calcOffsetFromTarget", html)
        self.assertIn("saveCalibration", html)

        # 2. GET /api/calibrate
        cal_url = f"http://127.0.0.1:{self.port}/api/calibrate"
        with urllib.request.urlopen(cal_url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertIn("offset", data)

        # 3. POST /api/calibrate with -12.95 offset
        post_payload = {
            "offset": -12.95,
            "target_broker": "TradingView OANDA",
            "target_price": 3896.00
        }
        req = urllib.request.Request(
            cal_url,
            data=json.dumps(post_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["success"])
            self.assertEqual(res["calibration"]["offset"], -12.95)

        self.assertEqual(GOLD_CALIBRATION["offset"], -12.95)

        # 4. Check /api/chart applies offset
        chart_url = f"http://127.0.0.1:{self.port}/api/chart?symbol=XAU/USD"
        with urllib.request.urlopen(chart_url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            chart = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(chart.get("calibrated_offset"), -12.95)

        # Reset calibration to 0
        reset_req = urllib.request.Request(
            cal_url,
            data=json.dumps({"offset": 0.0, "target_broker": "Spot XAU/USD"}).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(reset_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(GOLD_CALIBRATION["offset"], 0.0)

    def test_strategy_decision_matrix_and_trade_rationale(self):
        """Verify Strategy Decision Matrix, Why BUY/SELL logic, and 4-rule checklist in HTML."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("matrix-card", html)
        self.assertIn("matrixDecisionBox", html)
        self.assertIn("matrixActionLabel", html)
        self.assertIn("matrixDecisionSummary", html)
        self.assertIn("chkSessionStatus", html)
        self.assertIn("chkTrendStatus", html)
        self.assertIn("chkBreakoutStatus", html)
        self.assertIn("chkRiskStatus", html)
        self.assertIn("matrixLevelHigh", html)
        self.assertIn("matrixLevelLow", html)
        self.assertIn("matrixStrategiesPanel", html)
        self.assertIn("matrixStrategiesGrid", html)
        self.assertIn("updateStrategyMatrix", html)

    def test_twelve_data_api_config_get_and_post(self):
        """Verify GET and POST /api/twelvedata endpoints."""
        url = f"http://127.0.0.1:{self.port}/api/twelvedata"
        # 1. GET current config
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Paper-Trading-Only"), "true")
            cfg = json.loads(resp.read().decode("utf-8"))
            self.assertIn("api_key", cfg)
            self.assertIn("enabled", cfg)
            self.assertEqual(cfg["api_key"], "73345dbfbdc94360af524b86732676d2")

        # 2. POST update config
        update_payload = {
            "api_key": "test_api_key_12345",
            "enabled": False
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(update_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["success"])
            self.assertEqual(res["config"]["api_key"], "test_api_key_12345")
            self.assertFalse(res["config"]["enabled"])

        # 3. Restore user's API key
        restore_payload = {
            "api_key": "73345dbfbdc94360af524b86732676d2",
            "enabled": True
        }
        restore_req = urllib.request.Request(
            url,
            data=json.dumps(restore_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(restore_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(TWELVE_DATA_CONFIG["api_key"], "73345dbfbdc94360af524b86732676d2")
        self.assertTrue(TWELVE_DATA_CONFIG["enabled"])

    def test_twelve_data_html_elements(self):
        """Verify Twelve Data UI controls, modal, and WebSocket script in HTML."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("btnTwelveData", html)
        self.assertIn("tdStatusLabel", html)
        self.assertIn("tdBannerBadge", html)
        self.assertIn("twelveDataModal", html)
        self.assertIn("tdApiKey", html)
        self.assertIn("tdEnabled", html)
        self.assertIn("openTwelveDataModal", html)
        self.assertIn("saveTwelveDataConfig", html)
        self.assertIn("initTwelveDataWebSocket", html)

    def test_twelve_data_chart_parsing(self):
        """Verify parse_twelve_data_chart parses Twelve Data JSON into chronological candles."""
        sample_td_json = {
            "meta": {
                "symbol": "XAU/USD",
                "interval": "5min",
                "currency_base": "Gold",
                "currency_quote": "USD",
                "exchange": "Retail Spot"
            },
            "values": [
                {
                    "datetime": "2026-11-02 11:35:00",
                    "open": "3896.10",
                    "high": "3897.50",
                    "low": "3895.80",
                    "close": "3896.80",
                    "volume": "450"
                },
                {
                    "datetime": "2026-11-02 11:30:00",
                    "open": "3894.50",
                    "high": "3896.40",
                    "low": "3894.20",
                    "close": "3896.00",
                    "volume": "520"
                }
            ],
            "status": "ok"
        }
        res = parse_twelve_data_chart(sample_td_json, symbol="XAU/USD", interval="5m")
        self.assertEqual(res["symbol"], "XAU/USD")
        self.assertEqual(res["candles_count"], 2)
        self.assertEqual(res["latest_price"], 3896.80)
        self.assertEqual(res["price_type"], "SPOT_RETAIL_MID")
        candles = res["candles"]
        self.assertEqual(candles[0]["time"], "11:30")
        self.assertEqual(candles[0]["close"], 3896.00)
        self.assertEqual(candles[1]["time"], "11:35")
        self.assertEqual(candles[1]["close"], 3896.80)

        # Also verify fetch_twelve_data_chart with offline mock
        chart = fetch_twelve_data_chart(
            symbol="XAU/USD",
            interval="5m",
            offline_data=sample_td_json
        )
        self.assertEqual(chart["candles_count"], 2)
        self.assertEqual(chart["latest_price"], 3896.80)

    def test_institutional_api_and_chart(self):
        """Verify GET /api/institutional and /api/chart institutional components."""
        # 1. /api/institutional endpoint
        url = f"http://127.0.0.1:{self.port}/api/institutional?symbol=EUR/USD"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Paper-Trading-Only"), "true")
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["symbol"], "EUR/USD")
            self.assertIn("confluence_signal", data)
            self.assertIn("smc", data)
            self.assertIn("fibonacci", data)
            self.assertIn("liquidity", data)
            self.assertIn("ict", data)

        # 2. /api/chart endpoint with institutional overlays
        url_chart = f"http://127.0.0.1:{self.port}/api/chart?symbol=EUR/USD&interval=5m"
        with urllib.request.urlopen(url_chart, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            chart_data = json.loads(resp.read().decode("utf-8"))
            self.assertIn("smc", chart_data)
            self.assertIn("fibonacci", chart_data)
            self.assertIn("liquidity", chart_data)
            self.assertIn("ict", chart_data)
            self.assertIn("confluence_signal", chart_data)

    def test_signals_scan_api_and_scanner_elements(self):
        """Verify GET /api/signals/scan endpoint and scanner HTML UI components."""
        # 1. /api/signals/scan endpoint
        url = f"http://127.0.0.1:{self.port}/api/signals/scan"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Paper-Trading-Only"), "true")
            scan = json.loads(resp.read().decode("utf-8"))
            self.assertIn("results", scan)
            self.assertIn("count", scan)
            self.assertGreater(scan["count"], 0)
            first = scan["results"][0]
            self.assertIn("symbol", first)
            self.assertIn("action", first)
            self.assertIn("confluence_score", first)
            self.assertIn("trend", first)
            self.assertIn("zone", first)
            self.assertIn("liquidity_state", first)
            self.assertIn("killzone", first)

        # 2. Scanner HTML elements
        url_html = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_html, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("scannerTableBody", html)
        self.assertIn("fetchScannerSignals", html)
        self.assertIn("selectScannerPair", html)
        self.assertIn("toggleSMC", html)
        self.assertIn("toggleFVG", html)
        self.assertIn("toggleFib", html)
        self.assertIn("toggleLiq", html)


    def test_symbol_isolation_and_pair_pruning(self):
        """Verify only XAU/USD and BTC/USD exist and live ticks never bleed across symbols."""
        # 1. API pairs is strictly XAU/USD and BTC/USD
        url_pairs = f"http://127.0.0.1:{self.port}/api/pairs"
        with urllib.request.urlopen(url_pairs, timeout=5) as resp:
            pairs = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(pairs, ["XAU/USD", "BTC/USD"])

        # 2. Main HTML pair select contains only XAU/USD and BTC/USD
        url_html = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_html, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn('<option value="XAU/USD">', html)
        self.assertIn('<option value="BTC/USD">', html)
        self.assertNotIn('<option value="EUR/USD">', html)
        self.assertNotIn('<option value="GBP/USD">', html)

        # 3. Post BTC tick and verify XAU does not take BTC price
        btc_tick = {
            "symbol": "BTC/USD",
            "mid": 78549.99,
            "bid": 78545.0,
            "ask": 78555.0,
            "last": 78549.99,
            "timestamp": int(time.time() * 1000)
        }
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/tick",
            data=json.dumps(btc_tick).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)

        # Query Gold observation and verify BTC price never leaked into Gold
        url_gold = f"http://127.0.0.1:{self.port}/api/observe?symbol=XAU/USD"
        with urllib.request.urlopen(url_gold, timeout=5) as resp:
            gold_obs = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(gold_obs["symbol"], "XAU/USD")
        self.assertNotEqual(gold_obs.get("indicative_mid"), 78549.99)
        auto_sig = gold_obs.get("auto_signal", {})
        if auto_sig and auto_sig.get("entry_reference"):
            self.assertNotEqual(auto_sig.get("entry_reference"), 78549.99)

    def test_female_voice_audio_alerts(self):
        """Verify female voice AI audio alert engine, buttons, and toast in dashboard HTML."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        self.assertIn("btnVoiceAlerts", html)
        self.assertIn("voiceStatusLabel", html)
        self.assertIn("btnTestVoice", html)
        self.assertIn("testFemaleVoice", html)
        self.assertIn("voiceBadgeIndicator", html)
        self.assertIn("speakFemaleVoice", html)
        self.assertIn("findBestFemaleVoice", html)
        self.assertIn("announceSignalVoice", html)
        self.assertIn("formatGradeForVoice", html)
        self.assertIn("showVoiceToast", html)
        self.assertIn("voice-toast", html)
        self.assertIn("SpeechSynthesisUtterance", html)
        self.assertIn("playChime", html)
        self.assertIn("neerja", html)
        self.assertIn("en-IN", html)
        self.assertIn("Test Indian Voice", html)
        self.assertIn("Indian Voice: Active", html)

    def test_female_voice_reliability_and_queue(self):
        """Verify garbage collection keep-alive, sequential queue, and repeat heartbeat in HTML."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        self.assertIn("audioUnlockPill", html)
        self.assertIn("unlockAudioDirectly", html)
        self.assertIn("window._activeSpeechUtterance", html)
        self.assertIn("_speechWatchdog", html)
        self.assertIn("speechQueue", html)
        self.assertIn("processNextSpeechQueue", html)
        self.assertIn("REPEAT_ALERT_INTERVAL_MS", html)
        self.assertIn("lastScannerNotifiedBySymbol", html)
        self.assertIn("lastAnnouncedActionBySymbol", html)


    def test_alert_buttons_toggle_active_and_deactive(self):
        """Verify that alert buttons support bidirectional active / deactive toggle states."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        self.assertIn("btnNotif", html)
        self.assertIn("notifStatusLabel", html)
        self.assertIn("toggleNotifications", html)
        self.assertIn("updateNotificationsUI", html)
        self.assertIn("toggleVoiceAlerts", html)
        self.assertIn("updateVoiceAlertsUI", html)
        self.assertIn("Indian Voice: Deactivated", html)
        self.assertIn("Alerts: Deactivated", html)
        self.assertIn("localStorage.setItem('notificationsEnabled'", html)
        self.assertIn("localStorage.setItem('voiceAlertsEnabled'", html)

    def test_opening_welcome_animation_and_greeting(self):
        """Verify the opening welcome curtain animation and blockers are completely removed for instant open access."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")

        self.assertNotIn("welcomeFullPageOverlay", html)
        self.assertNotIn("welcome-fullpage-card", html)
        self.assertNotIn("triggerWelcomeExperience", html)
        self.assertNotIn("dismissCurtainScreen", html)
        self.assertNotIn("deviceLockOverlay", html)
        self.assertNotIn("vipActivationModal", html)


    def test_google_site_verification(self):
        """Verify Google Search Console HTML verification file and head meta tag."""
        # 1. Verification HTML File Endpoint
        url_file = f"http://127.0.0.1:{self.port}/googleb3e3c0a986c6ae10.html"
        with urllib.request.urlopen(url_file, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get_content_type(), "text/html")
            body = resp.read().decode("utf-8")
            self.assertEqual(body.strip(), "google-site-verification: googleb3e3c0a986c6ae10.html")

        # 2. Verification Meta Tag in Head
        url_home = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_home, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn('<meta name="google-site-verification" content="googleb3e3c0a986c6ae10">', html)

        # 3. Security Anti-Hack Check: Random fake verification file MUST return 404
        url_fake = f"http://127.0.0.1:{self.port}/google99999999fake.html"
        try:
            with urllib.request.urlopen(url_fake, timeout=5) as resp:
                self.assertEqual(resp.status, 404)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 404)

    def test_favicon_and_brand_logo(self):
        """Verify favicon link, profile avatar, and image endpoints."""
        url_home = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_home, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn('href="/favicon.png"', html)
        self.assertIn('href="/favicon.ico"', html)
        self.assertIn('src="/rushi_profile.jpg"', html)

        # Test favicon and image endpoints
        for endpoint, ctype in (
            ("/favicon.png", "image/png"),
            ("/rushi_profile.jpg", "image/jpeg"),
        ):
            url_img = f"http://127.0.0.1:{self.port}{endpoint}"
            with urllib.request.urlopen(url_img, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(ctype, resp.headers.get_content_type())
                data = resp.read()
                self.assertGreater(len(data), 1000)

    def test_sitemap_and_robots(self):
        """Verify sitemap.xml and robots.txt endpoints and contents."""
        # 1. sitemap.xml
        url_sitemap = f"http://127.0.0.1:{self.port}/sitemap.xml"
        with urllib.request.urlopen(url_sitemap, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("xml", resp.headers.get_content_type())
            content = resp.read().decode("utf-8")
            self.assertIn("<urlset", content)
            self.assertIn("https://rushithetraderdashboard.vercel.app/", content)

        # 2. robots.txt
        url_robots = f"http://127.0.0.1:{self.port}/robots.txt"
        with urllib.request.urlopen(url_robots, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/plain", resp.headers.get_content_type())
            content = resp.read().decode("utf-8")
            self.assertIn("User-agent: *", content)
            self.assertIn("Sitemap: https://rushithetraderdashboard.vercel.app/sitemap.xml", content)

    def test_audio_mp3_and_tts_endpoints(self):
        """Verify studio MP3 audio files and Cloud TTS endpoint."""
        # 1. Studio MP3 File Endpoint
        url_audio = f"http://127.0.0.1:{self.port}/audio/welcome_morning.mp3"
        with urllib.request.urlopen(url_audio, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("audio/mpeg", resp.headers.get_content_type())
            data = resp.read()
            self.assertGreater(len(data), 5000)

        # 2. Test Voice MP3
        url_test = f"http://127.0.0.1:{self.port}/audio/test_voice.mp3"
        with urllib.request.urlopen(url_test, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("audio/mpeg", resp.headers.get_content_type())
            data = resp.read()
            self.assertGreater(len(data), 5000)

        # 3. HTML includes playRealAudio
        url_home = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_home, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("playRealAudio", html)
        self.assertIn("/audio/signal_buy_gold.mp3", html)

    def test_service_worker_and_mobile_notification_endpoints(self):
        """Verify Service Worker endpoint and Mobile Notification Bar features."""
        # 1. /sw.js service worker endpoint
        url_sw = f"http://127.0.0.1:{self.port}/sw.js"
        with urllib.request.urlopen(url_sw, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("javascript", resp.headers.get_content_type().lower())
            body = resp.read().decode("utf-8")
            self.assertIn("notificationclick", body)
            self.assertIn("registration.showNotification", body)

        # 2. HTML contains mobile notification bar hooks
        url_home = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_home, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("initServiceWorker", html)
        self.assertIn("testMobileNotification", html)
        self.assertIn("btnTestNotif", html)
        self.assertIn("showNotification", html)
        self.assertIn("/sw.js", html)

    def test_paper_journal_close_and_clear_endpoints(self):
        """Verify manual trade close and clear endpoints for paper journal."""
        from forex.dashboard import PAPER_JOURNAL
        # 1. Start clean
        PAPER_JOURNAL.clear()

        # Add a simulated trade
        payload_add = {
            "symbol": "XAU/USD",
            "side": "BUY",
            "simulated_fill": 2740.0,
            "stop_price": 2732.5,
            "target_price": 2766.5,
        }
        req_add = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/paper/journal",
            data=json.dumps(payload_add).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req_add, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res.get("success"))
            trade_id = res["entry"]["id"]

        self.assertEqual(len(PAPER_JOURNAL), 1)
        self.assertEqual(PAPER_JOURNAL[0]["status"], "OPEN")

        # 2. Close the trade via /api/paper/journal/close
        payload_close = {"id": trade_id, "exit_price": 2755.0}
        req_close = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/paper/journal/close",
            data=json.dumps(payload_close).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req_close, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res_close = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res_close.get("success"))

        self.assertEqual(PAPER_JOURNAL[0]["status"], "CLOSED (MANUAL)")
        self.assertEqual(PAPER_JOURNAL[0]["exit_price"], 2755.0)

        # 3. Clear journal via /api/paper/journal/clear
        req_clear = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/paper/journal/clear",
            data=json.dumps({}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req_clear, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            res_clear = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res_clear.get("success"))

        self.assertEqual(len(PAPER_JOURNAL), 0)

    def test_multi_target_tp3_in_html(self):
        """Verify Take Profit 3 is present and Paper Observation Journal is completely removed."""
        url_home = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_home, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("autoSignalTarget3", html)
        self.assertIn("Take Profit 3", html)
        self.assertNotIn("Paper Observation Journal (Simulated Positions)", html)
        self.assertNotIn("btnClearJournal", html)
        self.assertNotIn("btnExportCsv", html)
        self.assertNotIn('id="journalBody"', html)

    def test_card_5_historical_strategy_backtest(self):
        """Verify Card 5 is standalone Historical Strategy Backtest and trade tracker is removed."""
        url_home = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url_home, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        # 1. Standalone Historical Strategy Backtest Card
        self.assertIn("cardHistoricalBacktest", html)
        self.assertIn("Historical Strategy Backtest (Range Breakout & 2R Exit)", html)
        self.assertIn("backtestMetrics", html)
        self.assertIn("btWinRate", html)
        self.assertIn("btTotalTrades", html)
        self.assertIn("btNetPnl", html)
        self.assertIn("btProfitFactor", html)
        self.assertIn("btMaxDrawdown", html)
        self.assertIn("btAvgWinLoss", html)
        self.assertIn("backtestBody", html)
        self.assertIn("btnRunBacktest", html)
        self.assertIn("runBacktest", html)
        # 2. Verify Automatic Signal Engine Trade Tracker is completely removed
        self.assertNotIn("cardAutoSignalTrades", html)
        self.assertNotIn("Automatic Signal Engine - Trade Tracker", html)
        self.assertNotIn("tabContentAutoTrades", html)
        self.assertNotIn("tabBtnAutoTrades", html)
        self.assertNotIn("autoTradesBody", html)
        self.assertNotIn("btnToggleMoreSigTrades", html)
        self.assertNotIn("statNetPnlAutoTrades", html)
        self.assertNotIn("switchCard5Tab", html)
        self.assertNotIn("toggleMoreSigTrades", html)
        self.assertNotIn("renderAutoTradesTable", html)
        self.assertNotIn("checkAndAutoLogSignal", html)
        self.assertNotIn("updateLiveTradesPnL", html)

    def test_api_price_and_fast_quote_endpoint(self):
        """Verify /api/price and /api/quote return low-latency live spot quotes."""
        # Test Gold price
        url_gold = f"http://127.0.0.1:{self.port}/api/price?symbol=XAU/USD"
        with urllib.request.urlopen(url_gold, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("application/json", resp.headers.get("Content-Type", ""))
            data = json.loads(resp.read().decode("utf-8"))
            self.assertIn("mid", data)
            self.assertIn("bid", data)
            self.assertIn("ask", data)
            self.assertIn("source", data)
            self.assertTrue(
                "LIVE" in data.get("data_freshness", "") or "CACHED" in data.get("data_freshness", "")
            )

        # Test BTC quote
        url_btc = f"http://127.0.0.1:{self.port}/api/quote?symbol=BTC/USD"
        with urllib.request.urlopen(url_btc, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data_btc = json.loads(resp.read().decode("utf-8"))
            self.assertIn("mid", data_btc)
            self.assertIn("bid", data_btc)
            self.assertIn("ask", data_btc)
            self.assertIn("BTC", data_btc.get("symbol", ""))

    def test_fast_price_ticker_present_in_html(self):
        """Verify HTML includes fetchFastPrice, renderFastPriceTick, and 1.5s interval."""
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("fetchFastPrice", html)
        self.assertIn("renderFastPriceTick", html)
        self.assertIn("setInterval(fetchFastPrice", html)
        self.assertIn("/api/price", html)


if __name__ == "__main__":
    unittest.main()



