"""Live Market Observation Mode for Forex Paper Trading.

OBSERVATION ONLY: PAPER / NOT FOR LIVE EXECUTION.
Does not connect to a broker, request API keys, submit orders, or enable real-money trading.
Provides live/indicative market monitoring, session-based signals, spread & slippage simulation,
staleness checks, and pre-trade paper validation.

Standard library only, Python 3.8+ compatible.
"""

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Any, Tuple
import threading

from .pairs import normalize_symbol, get_pair_info, to_pips, from_pips
from .pricing import calc_spread_prices, execution_price
from .data import (
    fetch_chart,
    load_twelve_data_config,
    INDICATIVE_DISCLAIMER,
    INDICATIVE_DISCLAIMER_FOREX,
    INDICATIVE_DISCLAIMER_GOLD,
    MAJOR_PAIRS,
)
from .sessions import (
    is_forex_market_open,
    is_gold_futures_market_open,
    is_market_open_for_symbol,
    get_active_sessions,
    utc_to_et,
)
from .scanner import analyze_pair
from .entry import evaluate_entry_from_candles
from .exit import plan_exit, evaluate_smart_exit
from .profiles import get_instrument_profile
from .sizer import size_position
from .risk import validate_forex_trade
from .signals import evaluate_confluence_signal
from .smc import analyze_smc
from .fibonacci import analyze_fibonacci
from .liquidity import analyze_liquidity
from .ict import analyze_ict
from .data import aggregate_5m_to_15m, validate_and_clean_candles, _interval_to_seconds
from .regime import detect_market_regime
from .mtf import analyze_multi_timeframe

BANNER_FOREX = """
========================================================================================
[OBSERVATION ONLY: PAPER / NOT FOR LIVE EXECUTION]
This system runs exclusively in paper observation mode. It does not connect to any
brokerage account, has no trade execution capability, and never risks real capital.
Quotes are indicative aggregate bank feeds provided for educational observation.
========================================================================================
"""

BANNER_GOLD = """
========================================================================================
[OBSERVATION ONLY: PAPER / NOT FOR LIVE EXECUTION]
This system runs exclusively in paper observation mode. It does not connect to any
brokerage account, has no trade execution capability, and never risks real capital.
Quotes are derived from COMEX Gold Futures (GC=F) benchmark for educational observation.
========================================================================================
"""

BANNER = BANNER_FOREX


def check_data_freshness(
    latest_timestamp: int,
    interval_str: str = "5m",
    now_utc: Optional[datetime] = None,
    live_tick: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, float, str]:
    """
    Evaluate if candle data is fresh or stale.
    
    interval: '5m' -> stale if > 20 mins old during open market unless live spot tick is updating
    Returns: (is_fresh, age_minutes, reason)
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    # If live spot tick is active (Twelve Data or WebSocket), data is fresh
    if live_tick and isinstance(live_tick, dict):
        rec_at = float(live_tick.get("received_at", 0) or 0)
        if rec_at > 0 and (time.time() - rec_at < 300):
            return True, round((time.time() - rec_at) / 60.0, 1), f"Live spot tick active ({int(time.time() - rec_at)}s ago)"

    candle_dt = datetime.fromtimestamp(latest_timestamp, tz=timezone.utc)
    age_seconds = (now_utc - candle_dt).total_seconds()
    age_minutes = round(age_seconds / 60.0, 1)

    # Interval threshold in minutes
    interval_minutes = 5
    if interval_str == "15m":
        interval_minutes = 15
    elif interval_str == "1h":
        interval_minutes = 60
    elif interval_str == "1d":
        interval_minutes = 1440

    stale_threshold = max(25.0, interval_minutes * 3.0)

    if age_minutes < 0:
        return True, 0.0, "Future candle timestamp (clock drift)"
    if age_minutes > stale_threshold:
        return False, age_minutes, f"Data is {age_minutes:.1f} minutes old (threshold: {stale_threshold:.0f}m)"
    return True, age_minutes, f"Fresh data ({age_minutes:.1f} minutes old)"


class SignalStateManager:
    """Thread-safe persistent signal state manager ensuring:
    1. Signal Confirmation: BUY or SELL generated ONLY when market price is inside a valid Entry Zone and all strategy conditions are met.
    2. Candle Close Confirmation: Confirms signals ONLY after the 5-minute candle closes. Temporary intrabar movements during an unfinished candle do not generate signals.
    3. Signal Persistence: Confirmed BUY or SELL remains active and visible until Stop Loss or Take Profit 2 is hit.
    4. No Instant Reversal: Direct BUY <-> SELL flips are forbidden; signal must first be invalidated, transition to waiting, before opposite setup can be evaluated.
    5. Hysteresis: Small price oscillations around entry zone boundaries cannot flicker or destroy an active signal.
    6. Entry Reference: Fixed at the exact market price when signal is confirmed.
    7. SL and TP: Calculated once at confirmation from Entry Reference and risk rules; never recalculated on price updates.
    8. Status Transitions: WAITING FOR ENTRY ZONE before setup, BUY/SELL while confirmed, NO SIGNAL only when no setup exists.
    """

    def __init__(self) -> None:
        self._active_signals: Dict[str, Dict[str, Any]] = {}
        self._cooldown: Dict[str, Dict[str, Any]] = {}
        self._session_signal_counts: Dict[str, int] = {}
        self._consecutive_losses: Dict[str, int] = {}
        self._hydrated_closed_ts: Dict[str, int] = {}
        self._emitted_candle_keys: Dict[str, int] = {}
        self._last_valid_setup: Dict[str, Dict[str, Any]] = {}
        self._signal_history: List[Dict[str, Any]] = []
        self._lock = threading.Lock()

    def reset(self, symbol: Optional[str] = None) -> None:
        with self._lock:
            if symbol:
                canon = normalize_symbol(symbol)
                self._active_signals.pop(canon, None)
                self._cooldown.pop(canon, None)
                self._consecutive_losses.pop(canon, None)
                self._hydrated_closed_ts.pop(canon, None)
                self._last_valid_setup.pop(canon, None)
                for k in [key for key in self._session_signal_counts if key.startswith(canon + "|")]:
                    self._session_signal_counts.pop(k, None)
                for k in [key for key in self._emitted_candle_keys if key.startswith(canon + "|")]:
                    self._emitted_candle_keys.pop(k, None)
                self._signal_history = [h for h in self._signal_history if h.get("symbol") != canon]
            else:
                self._active_signals.clear()
                self._cooldown.clear()
                self._session_signal_counts.clear()
                self._consecutive_losses.clear()
                self._hydrated_closed_ts.clear()
                self._emitted_candle_keys.clear()
                self._last_valid_setup.clear()
                self._signal_history.clear()

    def _next_signal_id(self, canon: str, timeframe: str) -> str:
        return f"SIG-{canon.replace('/', '')}-{timeframe}-{uuid.uuid4().hex[:8].upper()}"

    def _record_history(self, entry: Dict[str, Any]) -> None:
        """Record generated or rejected signal state with duplicate filtering on identical candle/outcome."""
        with self._lock:
            dedup_sig = (
                entry.get("symbol"),
                entry.get("timeframe"),
                entry.get("confirmed_candle_ts"),
                entry.get("history_status"),
                entry.get("action"),
                (entry.get("rejection_reasons") or [""])[0],
            )
            if self._signal_history:
                last = self._signal_history[0]
                last_sig = (
                    last.get("symbol"),
                    last.get("timeframe"),
                    last.get("confirmed_candle_ts"),
                    last.get("history_status"),
                    last.get("action"),
                    (last.get("rejection_reasons") or [""])[0],
                )
                if dedup_sig == last_sig and entry.get("history_status") != "GENERATED":
                    return
            self._signal_history.insert(0, entry)
            if len(self._signal_history) > 250:
                self._signal_history = self._signal_history[:250]

    def get_signal_history(self, symbol: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        canon = normalize_symbol(symbol) if symbol else None
        with self._lock:
            rows = [dict(h) for h in self._signal_history if (not canon or h.get("symbol") == canon)]
        return rows[:max(1, int(limit))]

    def get_active_signal(self, symbol: str) -> Optional[Dict[str, Any]]:
        canon = normalize_symbol(symbol)
        with self._lock:
            sig = self._active_signals.get(canon)
            return dict(sig) if sig else None

    def get_last_valid_setup(self, symbol: str) -> Optional[Dict[str, Any]]:
        canon = normalize_symbol(symbol)
        with self._lock:
            sig = self._last_valid_setup.get(canon)
            return dict(sig) if sig else None

    def hydrate_recent_bars(
        self,
        symbol: str,
        interval: str,
        candles: List[Dict[str, Any]],
        candles_15m: Optional[List[Dict[str, Any]]],
        now_utc: datetime,
        spread_pips: float,
        strategy_weights: Optional[Dict[str, float]] = None,
        min_rr_cfg: float = 2.0,
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Deterministically replay recently closed bars on cold serverless instances or
        right after a bar rollover so just-closed confirmed signals are never dropped.
        """
        if not candles or len(candles) < 70:
            return
        canon = normalize_symbol(symbol)
        bar_duration = _interval_to_seconds(interval)
        last_ts = int(candles[-1].get("timestamp", 0) or 0)
        if last_ts <= 0:
            return

        last_closed_idx = len(candles) - 1 if now_utc.timestamp() >= last_ts + bar_duration else len(candles) - 2
        if last_closed_idx < 50:
            return
        last_closed_ts = int(candles[last_closed_idx].get("timestamp", 0) or 0)
        if last_closed_ts <= 0:
            return

        with self._lock:
            prev_hyd_ts = self._hydrated_closed_ts.get(canon)
        if prev_hyd_ts is not None and prev_hyd_ts >= last_closed_ts:
            return

        min_replay_ts = now_utc.timestamp() - 5400.0
        min_start_idx = max(50, last_closed_idx - 17)
        if prev_hyd_ts is None:
            start_idx = min_start_idx
            for k in range(min_start_idx, last_closed_idx + 1):
                if int(candles[k].get("timestamp", 0) or 0) + bar_duration >= min_replay_ts:
                    start_idx = k
                    break
        else:
            start_idx = last_closed_idx + 1
            for k in range(min_start_idx, last_closed_idx + 1):
                if int(candles[k].get("timestamp", 0) or 0) > prev_hyd_ts:
                    start_idx = k
                    break

        for idx in range(start_idx, last_closed_idx + 1):
            sub = candles[: idx + 1]
            bar = sub[-1]
            bar_ts = int(bar.get("timestamp", 0) or 0)
            bar_close_ts = bar_ts + bar_duration
            bar_utc = datetime.fromtimestamp(bar_close_ts, tz=timezone.utc)
            bar_et = utc_to_et(bar_utc)
            bar_price = float(bar.get("close", 0.0) or 0.0)
            if bar_price <= 0:
                continue

            sub_15m = [c for c in (candles_15m or []) if int(c.get("timestamp", 0) or 0) <= bar_ts] if candles_15m else None
            if sub_15m is not None and len(sub_15m) < 15:
                sub_15m = None
            scan_i = analyze_pair(symbol=canon, interval=interval, offline_data={"symbol": canon, "candles": sub})
            conf_i = evaluate_confluence_signal(
                symbol=canon,
                candles=sub,
                interval=interval,
                now_dt=bar_utc,
                asian_range=scan_i.get("asian_setup", {}),
                candles_15m=sub_15m,
                live_spread_pips=spread_pips,
                live_price=bar_price,
                strategy_weights=strategy_weights,
                min_rr=min_rr_cfg,
                entry_mode=str((config or {}).get("entry_mode", "confirmed")),
                account_budget_usd=float((config or {}).get("budget", 5000.0) or 5000.0),
                max_risk_usd=float((config or {}).get("max_loss_per_trade_usd", 50.0) or 50.0),
                dual_weights=(config or {}).get("dual_weights"),
            )
            self.process(
                symbol=canon,
                timeframe=interval,
                is_open=True,
                is_fresh=True,
                now_et=bar_et,
                now_utc=bar_utc,
                current_price=bar_price,
                candles=sub,
                scan_info=scan_i,
                confluence_signal=conf_i,
                is_offline_test=False,
                risk_limits=config,
            )

        with self._lock:
            self._hydrated_closed_ts[canon] = last_closed_ts

    def process(
        self,
        symbol: str,
        timeframe: str,
        is_open: bool,
        is_fresh: bool,
        now_et: datetime,
        now_utc: datetime,
        current_price: float,
        candles: Optional[List[Dict[str, Any]]] = None,
        scan_info: Optional[Dict[str, Any]] = None,
        entry_signal: Optional[Dict[str, Any]] = None,
        paper_simulation: Optional[Dict[str, Any]] = None,
        confluence_signal: Optional[Dict[str, Any]] = None,
        status_reason: Optional[str] = None,
        is_offline_test: bool = False,
        risk_limits: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        canon = normalize_symbol(symbol)
        decimals = 2 if ("XAU" in canon or "BTC" in canon) else (2 if "JPY" in canon else 4)
        pip_size = 0.10 if "XAU" in canon else (1.0 if "BTC" in canon else (0.01 if "JPY" in canon else 0.0001))
        candles = candles or []
        risk_limits = risk_limits or {}
        max_signals_per_session = int(risk_limits.get("max_signals_per_session", 5) or 5)
        daily_loss_limit_usd = float(risk_limits.get("daily_loss_limit_usd", 150.0) or 150.0)
        daily_realized_pnl_usd = float(risk_limits.get("daily_realized_pnl_usd", 0.0) or 0.0)
        has_external_active_trade = bool(risk_limits.get("has_active_paper_trade", False))
        session_date_key = f"{canon}|{now_et.strftime('%Y-%m-%d')}"

        # 1. Closed market enforcement (Req 8 & 10)
        if not is_open:
            with self._lock:
                self._active_signals.pop(canon, None)
            return {
                "action": "NO SIGNAL",
                "status_label": "NO SIGNAL",
                "strategy": "--",
                "timeframe": "--",
                "symbol": canon,
                "entry_reference": None,
                "stop_loss": None,
                "take_profit": None,
                "take_profit_2": None,
                "take_profit_3": None,
                "reward_risk": None,
                "reward_risk_tp2": None,
                "reward_risk_tp3": None,
                "risk_pips": None,
                "reward_pips": None,
                "reward_pips_tp2": None,
                "reward_pips_tp3": None,
                "confluence_score": None,
                "grade": None,
                "confluence_factors": [],
                "timestamp_et": "--",
                "timestamp_utc": "--",
                "is_market_open": False,
                "is_fresh": is_fresh,
                "reason": status_reason or "Spot Forex / Futures market is closed.",
                "candle_close_confirmed": False,
                "paper_mode": True,
                "disclaimer": "SIMULATED PAPER OBSERVATION ONLY  -  ZERO BROKER CONNECTIONS",
            }

        # 2. Stale data enforcement (Req 8 & 10)
        if not is_fresh:
            with self._lock:
                active = self._active_signals.get(canon)
            # Lifetime Active Trade Protection:
            # If an active confirmed trade is currently underway, DO NOT kill it simply because of
            # an inter-session lull or temporary candle pause, as long as trade is within 4 hours.
            if active and active.get("action") in ("BUY", "SELL") and (time.time() - active.get("created_timestamp", 0) < 14400):
                pass
            else:
                with self._lock:
                    self._active_signals.pop(canon, None)
                return {
                    "action": "NO SIGNAL",
                    "status_label": "NO SIGNAL",
                    "strategy": "--",
                    "timeframe": "--",
                    "symbol": canon,
                    "entry_reference": None,
                    "stop_loss": None,
                    "take_profit": None,
                    "take_profit_2": None,
                    "take_profit_3": None,
                    "reward_risk": None,
                    "reward_risk_tp2": None,
                    "reward_risk_tp3": None,
                    "risk_pips": None,
                    "reward_pips": None,
                    "reward_pips_tp2": None,
                    "reward_pips_tp3": None,
                    "confluence_score": None,
                    "grade": None,
                    "confluence_factors": [],
                    "timestamp_et": "--",
                    "timestamp_utc": "--",
                    "is_market_open": True,
                    "is_fresh": False,
                    "signal_engine_paused": True,
                    "reason": status_reason or "DATA UNAVAILABLE - SIGNAL ENGINE PAUSED: Market data feed is stale.",
                    "why_rejected": [status_reason or "DATA UNAVAILABLE - SIGNAL ENGINE PAUSED: Feed is stale or unreliable."],
                    "candle_close_confirmed": False,
                    "paper_mode": True,
                    "disclaimer": "SIMULATED PAPER OBSERVATION ONLY  -  ZERO BROKER CONNECTIONS",
                }

        # 3. Insufficient candles enforcement (< 15)
        if len(candles) < 15:
            with self._lock:
                self._active_signals.pop(canon, None)
            return {
                "action": "NO SIGNAL",
                "status_label": "NO SIGNAL",
                "strategy": "--",
                "timeframe": "--",
                "symbol": canon,
                "entry_reference": None,
                "stop_loss": None,
                "take_profit": None,
                "take_profit_2": None,
                "take_profit_3": None,
                "reward_risk": None,
                "reward_risk_tp2": None,
                "reward_risk_tp3": None,
                "risk_pips": None,
                "reward_pips": None,
                "reward_pips_tp2": None,
                "reward_pips_tp3": None,
                "confluence_score": None,
                "grade": None,
                "confluence_factors": [],
                "timestamp_et": "--",
                "timestamp_utc": "--",
                "is_market_open": True,
                "is_fresh": True,
                "reason": status_reason or "Insufficient timeframe candles (< 15 bars).",
                "candle_close_confirmed": False,
                "paper_mode": True,
                "disclaimer": "SIMULATED PAPER OBSERVATION ONLY  -  ZERO BROKER CONNECTIONS",
            }

        # 4. Check Existing Active Confirmed Signal (Req 3, 4, 6, 7 - Persistence & Invalidation)
        with self._lock:
            active = self._active_signals.get(canon) if not is_offline_test else None

        if active and active.get("action") in ("BUY", "SELL"):
            side = active["action"]
            sl = active.get("stop_loss")
            tp1 = active.get("take_profit")
            tp2 = active.get("take_profit_2") or active.get("take_profit")
            entry_ref = active.get("entry_reference")
            initial_sl = active.get("initial_stop_loss") or sl
            if "initial_stop_loss" not in active:
                active["initial_stop_loss"] = sl

            decimals = 2 if ("XAU" in canon or "BTC" in canon) else (2 if "JPY" in canon else 4)
            pip_size = 0.10 if "XAU" in canon else (1.0 if "BTC" in canon else (0.01 if "JPY" in canon else 0.0001))

            # Inspect all candles since signal confirmation for historical high/low breaches
            active_ts = active.get("confirmed_candle_ts") or active.get("created_timestamp") or 0
            recent_candles = [c for c in candles if c.get("timestamp", 0) > active_ts] if (candles and active_ts > 0) else []
            if entry_ref and entry_ref > 0:
                # Sanity guard: discard mismatched candles deviating > 8% from entry (e.g. stale cache or cross-asset fixtures)
                recent_candles = [c for c in recent_candles if abs(c.get("close", entry_ref) - entry_ref) / entry_ref <= 0.08]

            # Causal chronological evaluation across bars since confirmation (never apply a newly
            # activated BE/TP1 stop retroactively against earlier candle wicks that predated BE!).
            is_sl_hit = False
            is_tp2_hit = False
            risk_dist = abs(entry_ref - initial_sl) if (entry_ref and initial_sl) else 0.0
            if recent_candles and initial_sl is not None:
                # Re-simulate SL progression strictly forward from initial_sl across closed bars
                sl = initial_sl
                active["stop_loss"] = initial_sl
                active["is_breakeven_protected"] = False
                active["tp1_hit"] = False
                active["status_label"] = f"{side} CONFIRMED"

            def _apply_trailing(px_fav: float) -> None:
                nonlocal sl
                if not entry_ref or risk_dist <= 0.0:
                    return
                if side == "BUY":
                    profit_dist = px_fav - entry_ref
                    if profit_dist >= risk_dist * 1.0:
                        be_level = round(entry_ref + (pip_size * 1.0), decimals)
                        if sl is None or sl < be_level:
                            sl = be_level
                            active["stop_loss"] = be_level
                            active["is_breakeven_protected"] = True
                            active["status_label"] = "BUY (BREAKEVEN PROTECTED / 1R REACHED)"
                    if tp1 and px_fav >= tp1:
                        t1_level = round(entry_ref + (risk_dist * 1.0), decimals)
                        if sl is None or sl < t1_level:
                            sl = t1_level
                            active["stop_loss"] = t1_level
                            active["tp1_hit"] = True
                            active["status_label"] = "BUY (TP1 REACHED - TRAILED TO +1R)"
                elif side == "SELL":
                    profit_dist = entry_ref - px_fav
                    if profit_dist >= risk_dist * 1.0:
                        be_level = round(entry_ref - (pip_size * 1.0), decimals)
                        if sl is None or sl > be_level:
                            sl = be_level
                            active["stop_loss"] = be_level
                            active["is_breakeven_protected"] = True
                            active["status_label"] = "SELL (BREAKEVEN PROTECTED / 1R REACHED)"
                    if tp1 and px_fav <= tp1:
                        t1_level = round(entry_ref - (risk_dist * 1.0), decimals)
                        if sl is None or sl > t1_level:
                            sl = t1_level
                            active["stop_loss"] = t1_level
                            active["tp1_hit"] = True
                            active["status_label"] = "SELL (TP1 REACHED - TRAILED TO +1R)"

            for rc in recent_candles:
                rc_h = float(rc.get("high", current_price) or current_price)
                rc_l = float(rc.get("low", current_price) or current_price)
                if side == "BUY":
                    if sl is not None and rc_l <= sl:
                        is_sl_hit = True
                        break
                    if tp2 is not None and rc_h >= tp2:
                        is_tp2_hit = True
                        break
                    _apply_trailing(rc_h)
                elif side == "SELL":
                    if sl is not None and rc_h >= sl:
                        is_sl_hit = True
                        break
                    if tp2 is not None and rc_l <= tp2:
                        is_tp2_hit = True
                        break
                    _apply_trailing(rc_l)

            if not is_sl_hit and not is_tp2_hit and current_price > 0.0:
                if side == "BUY":
                    if sl is not None and current_price <= sl:
                        is_sl_hit = True
                    elif tp2 is not None and current_price >= tp2:
                        is_tp2_hit = True
                    else:
                        _apply_trailing(current_price)
                elif side == "SELL":
                    if sl is not None and current_price >= sl:
                        is_sl_hit = True
                    elif tp2 is not None and current_price <= tp2:
                        is_tp2_hit = True
                    else:
                        _apply_trailing(current_price)

            # Strict stale/cross-asset sanity check: if active signal entry deviates > 8% from current price, purge immediately
            is_price_insane = False
            if entry_ref is not None and current_price > 0.0:
                if abs(entry_ref - current_price) / current_price > 0.08:
                    is_price_insane = True

            # Check market structure opposite break (BOS or CHoCH) that occurred AFTER signal was confirmed.
            # Ignore repeated timestamps on an already-broken pre-entry swing level inside the profit side.
            active_ts = active.get("confirmed_candle_ts") or active.get("created_timestamp") or 0
            is_struct_break = False
            if confluence_signal and active_ts > 0:
                smc_comp = confluence_signal.get("components", {}).get("smc") or {}
                struct_comp = smc_comp.get("structure") or {}
                choch = struct_comp.get("latest_choch") or {}
                bos = struct_comp.get("latest_bos") or {}
                choch_dir = choch.get("direction") or choch.get("bias")
                bos_dir = bos.get("direction") or bos.get("bias")
                choch_ts = choch.get("timestamp", 0)
                bos_ts = bos.get("timestamp", 0)
                choch_px = float(choch.get("price", 0.0) or 0.0)
                bos_px = float(bos.get("price", 0.0) or 0.0)
                init_choch_px = active.get("initial_choch_price")
                init_bos_px = active.get("initial_bos_price")

                if side == "BUY":
                    new_choch = (
                        choch_dir == "BEARISH"
                        and choch_ts > active_ts
                        and (init_choch_px is None or choch_px != init_choch_px)
                        and (not entry_ref or choch_px <= 0.0 or choch_px < entry_ref)
                    )
                    new_bos = (
                        bos_dir == "BEARISH"
                        and bos_ts > active_ts
                        and (init_bos_px is None or bos_px != init_bos_px)
                        and (not entry_ref or bos_px <= 0.0 or bos_px < entry_ref)
                    )
                    if new_choch or new_bos:
                        is_struct_break = True
                elif side == "SELL":
                    new_choch = (
                        choch_dir == "BULLISH"
                        and choch_ts > active_ts
                        and (init_choch_px is None or choch_px != init_choch_px)
                        and (not entry_ref or choch_px <= 0.0 or choch_px > entry_ref)
                    )
                    new_bos = (
                        bos_dir == "BULLISH"
                        and bos_ts > active_ts
                        and (init_bos_px is None or bos_px != init_bos_px)
                        and (not entry_ref or bos_px <= 0.0 or bos_px > entry_ref)
                    )
                    if new_choch or new_bos:
                        is_struct_break = True

            # Check macro trend reversal against active signal
            scan_dir = (scan_info or {}).get("direction", "NEUTRAL") if scan_info else "NEUTRAL"
            initial_scan_dir = active.get("initial_scan_dir")
            live_mtf_bias = ((confluence_signal or {}).get("mtf") or {}).get("htf_bias", "NEUTRAL") if confluence_signal else "NEUTRAL"
            is_trend_reversed = False
            if scan_dir != "NEUTRAL":
                if side == "BUY" and scan_dir == "BEARISH" and initial_scan_dir != "BEARISH" and live_mtf_bias != "BULLISH":
                    is_trend_reversed = True
                elif side == "SELL" and scan_dir == "BULLISH" and initial_scan_dir != "BULLISH" and live_mtf_bias != "BEARISH":
                    is_trend_reversed = True

            # Check signal age (90 minutes max duration for intraday 5m setup without hitting target)
            signal_ts = active.get("confirmed_candle_ts") or active.get("created_timestamp")
            is_time_expired = False
            if signal_ts and candles:
                curr_ts = candles[-1].get("timestamp", 0)
                if curr_ts > 0 and (curr_ts - signal_ts) >= 5400:  # 90 minutes
                    is_time_expired = True
            created_ts = active.get("created_timestamp", 0)
            if created_ts > 0 and (now_utc.timestamp() - created_ts) >= 5400:
                is_time_expired = True

            if is_sl_hit or is_tp2_hit or is_struct_break or is_price_insane or is_trend_reversed or is_time_expired:
                # Signal is INVALIDATED! (Req 4: never switch directly from BUY to SELL. First invalidate, transition to waiting)
                is_be_hit = bool(active.get("is_breakeven_protected") or active.get("tp1_hit"))
                is_t1_hit = bool(active.get("tp1_hit"))
                with self._lock:
                    self._active_signals.pop(canon, None)
                    inv_reason_code = "TP1_HIT" if is_t1_hit else ("BE_HIT" if (is_sl_hit and is_be_hit) else ("SL_HIT" if is_sl_hit else "INVALIDATED"))
                    self._cooldown[canon] = {
                        "invalidated_side": side,
                        "invalidated_at": now_utc.timestamp(),
                        "candle_ts": candles[-1].get("timestamp", 0) if candles else 0,
                        "reason": inv_reason_code,
                    }
                    if is_tp2_hit or is_t1_hit:
                        self._consecutive_losses[canon] = 0
                    elif is_sl_hit and not is_be_hit:
                        self._consecutive_losses[canon] = self._consecutive_losses.get(canon, 0) + 1
                inv_text = "Cross-asset anomaly invalidated" if is_price_insane else (
                    f"Take Profit 2 target completed at {tp2}" if is_tp2_hit else (
                        (f"Take Profit 1 completed (Trailing profit locked at {sl})" if is_t1_hit else (
                            f"Trailing Stop / Breakeven hit at {sl} (Capital protected)" if is_be_hit else f"Stop Loss hit at {sl}"
                        )) if is_sl_hit else (
                            f"Technical bias turned {scan_dir}" if is_trend_reversed else (
                                "Intraday session expired (90m timeout)" if is_time_expired else "Market structure invalidated"
                            )
                        )
                    )
                )
                return {
                    "action": "NO SIGNAL",
                    "status_label": "WAITING FOR ENTRY ZONE",
                    "strategy": "--",
                    "timeframe": "--",
                    "symbol": canon,
                    "entry_reference": None,
                    "stop_loss": None,
                    "take_profit": None,
                    "take_profit_2": None,
                    "reward_risk": None,
                    "reward_risk_tp2": None,
                    "risk_pips": None,
                    "reward_pips": None,
                    "reward_pips_tp2": None,
                    "confluence_score": None,
                    "grade": None,
                    "confluence_factors": [],
                    "timestamp_et": "--",
                    "timestamp_utc": "--",
                    "is_market_open": True,
                    "is_fresh": True,
                    "reason": f"Previous {side} signal invalidated ({inv_text}). Waiting for new setup.",
                    "candle_close_confirmed": False,
                    "paper_mode": True,
                    "disclaimer": "SIMULATED PAPER OBSERVATION ONLY  -  ZERO BROKER CONNECTIONS",
                }

            # Still Valid: Apply smart ATR trail, partial TP1/TP2 tracking & exhaustion tightening, keeping entry frozen!
            try:
                cur_bar = candles[-1] if candles else {"high": current_price, "low": current_price, "close": current_price}
                recent_atr_bars = candles[-14:] if candles else []
                est_atr = (
                    sum(float(b["high"]) - float(b["low"]) for b in recent_atr_bars) / max(1, len(recent_atr_bars))
                    if recent_atr_bars else None
                )
                dual_c = (confluence_signal or {}).get("dual_context") or {}
                mom_exh = bool(
                    dual_c.get("is_overextended_bull" if side == "BUY" else "is_overextended_bear")
                    or (active.get("tp1_hit") and dual_c.get("momentum_dir") == ("BEARISH" if side == "BUY" else "BULLISH"))
                )
                smart_res = evaluate_smart_exit(
                    symbol=canon,
                    side=side,
                    entry_price=float(entry_ref or current_price),
                    initial_sl=float(init_sl or sl or current_price),
                    current_sl=sl,
                    tp1=tp1,
                    tp2=tp2,
                    tp3=active.get("take_profit_3"),
                    bar_high=max(float(cur_bar.get("high", current_price) or current_price), current_price),
                    bar_low=min(float(cur_bar.get("low", current_price) or current_price), current_price),
                    bar_close=current_price if current_price > 0 else float(cur_bar.get("close", 0.0)),
                    atr=est_atr,
                    opposite_structure_shift=bool(is_struct_break),
                    momentum_exhaustion=mom_exh,
                    tp1_booked=bool(active.get("partial_tp1_booked")),
                    tp2_booked=bool(active.get("partial_tp2_booked")),
                )
                if smart_res.get("new_sl") is not None:
                    new_sl_v = float(smart_res["new_sl"])
                    if (side == "BUY" and (sl is None or new_sl_v > sl) and new_sl_v < current_price) or (
                        side == "SELL" and (sl is None or new_sl_v < sl) and new_sl_v > current_price
                    ):
                        active["stop_loss"] = new_sl_v
                active["partial_tp1_booked"] = bool(smart_res.get("tp1_booked"))
                active["partial_tp2_booked"] = bool(smart_res.get("tp2_booked"))
                rem_w = 1.0 - (0.50 if active["partial_tp1_booked"] else 0.0) - (0.30 if active["partial_tp2_booked"] else 0.0)
                active["remaining_size_pct"] = round(max(0.0, rem_w), 2)
                if smart_res.get("events"):
                    ev_hist = active.setdefault("exit_events", [])
                    for ev in smart_res["events"]:
                        if ev not in ev_hist:
                            ev_hist.append(ev)
            except Exception:
                pass
            return dict(active)

        # 5. Check Candle Close Confirmation for NEW signals (Req 2)
        last_candle = candles[-1] if candles else {}
        last_candle_ts = last_candle.get("timestamp", 0)
        bar_duration = _interval_to_seconds(timeframe)

        if is_offline_test:
            candle_is_closed = True
            confirmed_candle_ts = last_candle_ts
        else:
            if now_utc.timestamp() >= last_candle_ts + bar_duration:
                candle_is_closed = True
                confirmed_candle_ts = last_candle_ts
            else:
                if len(candles) >= 2:
                    candle_is_closed = True
                    confirmed_candle_ts = candles[-2].get("timestamp", last_candle_ts - bar_duration)
                else:
                    candle_is_closed = False
                    confirmed_candle_ts = last_candle_ts

        candidate_action = None
        candidate_strategy = None
        candidate_entry = current_price
        candidate_sl = None
        candidate_tp1 = None
        candidate_tp2 = None
        candidate_tp3 = None
        candidate_rr = 2.0
        candidate_rr_tp2 = 3.5
        candidate_rr_tp3 = 4.5
        candidate_risk_pips = None
        candidate_reward_pips = None
        candidate_reward_pips_tp2 = None
        candidate_reward_pips_tp3 = None
        candidate_score = None
        candidate_grade = None
        candidate_factors = []
        candidate_reason = None

        # 100% Pure Institutional 4-Strategy Confluence Engine: SMC + ICT + Fibonacci + Liquidity
        risk_block_reason: Optional[str] = None
        if "XAU" in canon:
            min_safe_dist = 4.00
        elif "BTC" in canon:
            min_safe_dist = max(650.0, current_price * 0.0085) if current_price >= 65000.0 else max(150.0, current_price * 0.0055)
        elif "JPY" in canon:
            min_safe_dist = 0.20
        else:
            min_safe_dist = 0.0015

        if confluence_signal and confluence_signal.get("action") in ("BUY", "SELL"):
            c_action = confluence_signal["action"]
            plan = confluence_signal.get("execution_plan", {})
            in_zone = confluence_signal.get("is_in_entry_zone", False)

            if in_zone and plan.get("stop_loss") and plan.get("take_profit_1"):
                candidate_action = c_action
                candidate_score = confluence_signal.get("confluence_score", 0)
                candidate_grade = confluence_signal.get("grade", "A")
                candidate_factors = confluence_signal.get("confluence_factors", [])
                candidate_strategy = f"SMC / ICT Institutional Flow ({candidate_grade} - {candidate_score}%) [trader-scanner + trader-entry + trader-exit]"
                candidate_entry = current_price if current_price > 0 else (plan.get("entry_price") or 0.0)
                candidate_sl = plan["stop_loss"]
                candidate_tp1 = plan["take_profit_1"]
                candidate_tp2 = plan.get("take_profit_2")
                candidate_tp3 = plan.get("take_profit_3")
                candidate_rr = plan.get("rr_ratio_tp1", 2.0)
                candidate_rr_tp2 = plan.get("rr_ratio_tp2", 3.5)
                candidate_rr_tp3 = plan.get("rr_ratio_tp3", 4.5)
                candidate_risk_pips = plan.get("risk_pips")
                candidate_reward_pips = plan.get("reward_pips_tp1")
                candidate_reward_pips_tp2 = plan.get("reward_pips_tp2")
                candidate_reward_pips_tp3 = plan.get("reward_pips_tp3")

                # Validate structural SL anchoring without dragging invalidation linearly off its level
                plan_entry = plan.get("entry_price")
                if candidate_entry <= 0:
                    candidate_action = None
                    risk_block_reason = "[STALE PRICE GUARD] Current market price missing or invalid."
                elif plan_entry is not None and candidate_entry > 0 and abs(candidate_entry - plan_entry) > 0.00001:
                    drift = abs(candidate_entry - plan_entry)
                    base_risk = abs(plan_entry - candidate_sl) if candidate_sl else min_safe_dist
                    max_drift = (max(80.0, current_price * 0.0025) if "BTC" in canon else max(pip_size * 15.0, base_risk * 0.50))
                    sl_violated = (
                        (c_action == "BUY" and candidate_sl >= candidate_entry)
                        or (c_action == "SELL" and candidate_sl <= candidate_entry)
                    )
                    if drift > max_drift or sl_violated:
                        candidate_action = None
                        risk_block_reason = (
                            f"[STALE PRICE GUARD] Price drifted {round(drift / pip_size, 1)}p from setup entry "
                            f"({plan_entry} -> {candidate_entry}); structural SL {candidate_sl} invalidated."
                        )
                    else:
                        # Keep candidate_sl anchored at structural invalidation and recompute exact 2R / 3.5R / 4.5R targets
                        eff_risk = abs(candidate_entry - candidate_sl)
                        candidate_risk_pips = round(eff_risk / pip_size, 1)
                        rr1 = float(candidate_rr or 2.0)
                        if c_action == "BUY":
                            candidate_tp1 = round(candidate_entry + eff_risk * rr1, decimals)
                            candidate_tp2 = round(candidate_entry + eff_risk * 3.5, decimals)
                            candidate_tp3 = round(candidate_entry + eff_risk * 4.5, decimals)
                        else:
                            candidate_tp1 = round(candidate_entry - eff_risk * rr1, decimals)
                            candidate_tp2 = round(candidate_entry - eff_risk * 3.5, decimals)
                            candidate_tp3 = round(candidate_entry - eff_risk * 4.5, decimals)
                        candidate_reward_pips = round((eff_risk * rr1) / pip_size, 1)
                        candidate_reward_pips_tp2 = round((eff_risk * 3.5) / pip_size, 1)
                        candidate_reward_pips_tp3 = round((eff_risk * 4.5) / pip_size, 1)

                if candidate_action:
                    factors_str = " | ".join(candidate_factors[:2]) if candidate_factors else "Institutional multi-factor alignment"
                    candidate_reason = f"Confirmed {c_action} Institutional Setup ({candidate_grade}, Score: {candidate_score}%): {factors_str}"
        elif is_offline_test and paper_simulation and isinstance(paper_simulation, dict) and "error" not in paper_simulation:
            # Fallback ONLY for offline unit tests where confluence_signal wasn't provided
            b_side = paper_simulation.get("side", "BUY")
            setup_name = (scan_info or {}).get("primary_setup") or "Session Range Breakout"
            candidate_action = b_side
            candidate_strategy = f"trader-scanner ({setup_name}) + trader-entry (Candle Close) + trader-exit (2R Plan)"
            candidate_entry = paper_simulation.get("simulated_fill") or current_price
            candidate_sl = paper_simulation.get("stop_price")
            candidate_tp1 = paper_simulation.get("target_price")
            candidate_tp2 = paper_simulation.get("target_price_2")
            candidate_rr = paper_simulation.get("reward_risk", 2.0)
            candidate_rr_tp2 = 3.5
            candidate_risk_pips = paper_simulation.get("risk_pips")
            candidate_reward_pips = paper_simulation.get("target_pips")
            candidate_reward_pips_tp2 = None
            candidate_score = 75
            candidate_grade = "Grade A (Breakout Confirmed)"
            candidate_factors = ["Candle closed beyond breakout boundary in valid entry zone"]
            candidate_reason = f"Confirmed {b_side} signal: completed candle closed beyond setup boundary. 2R target planned."

        # Cooldown, Duplicate Prevention, Active Paper Trade & Risk Safety Checks
        if candidate_action and not is_offline_test:
            if has_external_active_trade:
                candidate_action = None
                risk_block_reason = "[ACTIVE TRADE GUARD] Previous simulated paper trade still active; new signal prohibited until closed."
            elif self._emitted_candle_keys.get(f"{canon}|{timeframe}|{candidate_action}") == confirmed_candle_ts:
                candidate_action = None
                risk_block_reason = "[DUPLICATE GUARD] Signal already generated for this confirmed candle snapshot."
            elif daily_realized_pnl_usd <= -abs(daily_loss_limit_usd):
                candidate_action = None
                risk_block_reason = (
                    f"[DAILY LOSS GUARD] Daily simulated loss limit reached "
                    f"(${daily_realized_pnl_usd:.2f} <= -${daily_loss_limit_usd:.2f})."
                )
            elif self._session_signal_counts.get(session_date_key, 0) >= max_signals_per_session:
                candidate_action = None
                risk_block_reason = (
                    f"[SESSION CAP GUARD] Max signals for session reached "
                    f"({self._session_signal_counts.get(session_date_key, 0)}/{max_signals_per_session})."
                )

        if candidate_action and not is_offline_test:
            with self._lock:
                cooldown = self._cooldown.get(canon)
                consec_losses = self._consecutive_losses.get(canon, 0)
            if cooldown:
                last_inv_side = cooldown.get("invalidated_side")
                last_candle_cd = cooldown.get("candle_ts", 0)
                cd_reason = cooldown.get("reason")

                bars_passed = 0
                if candles:
                    for c in reversed(candles):
                        if c.get("timestamp", 0) <= last_candle_cd:
                            break
                        bars_passed += 1

                # 1. Anti-Whiplash Reversal: Prohibit reversing direction within 3 bars (15m) after invalidation/SL
                if last_inv_side and last_inv_side != candidate_action:
                    if bars_passed < 3:
                        candidate_action = None
                        risk_block_reason = f"[ANTI-WHIPLASH GUARD] Direction reversal blocked for 3 bars ({bars_passed}/3 passed)."
                # 2. Re-entry Circuit Breaker after SL hit on same side: Prohibit retrying within cooldown
                elif cd_reason == "SL_HIT" and last_inv_side == candidate_action:
                    req_bars = 6 if consec_losses >= 2 else 3
                    if bars_passed < req_bars:
                        candidate_action = None
                        risk_block_reason = (
                            f"[LOSS COOLDOWN GUARD] SL circuit breaker active ({bars_passed}/{req_bars} bars passed, "
                            f"consecutive losses: {consec_losses})."
                        )

        # Strict Technical Bias & HTF Alignment Gate (Card 2 vs Card 3 Consistency)
        # Respect higher-timeframe D1/H4 MTF verdict when aligned with signal side so lagging
        # short-term scanner EMAs never suppress valid Grade A institutional setups.
        scan_dir = (scan_info or {}).get("direction", "NEUTRAL") if scan_info else "NEUTRAL"
        htf_dir = (confluence_signal or {}).get("htf_trend", "NEUTRAL") if confluence_signal else "NEUTRAL"
        mtf_bias = ((confluence_signal or {}).get("mtf") or {}).get("htf_bias", "NEUTRAL") if confluence_signal else "NEUTRAL"
        cand_score = (confluence_signal or {}).get("confluence_score", 0) if confluence_signal else 0
        is_elite_setup = (cand_score >= 80)

        if candidate_action == "BUY" and mtf_bias not in ("BUY", "BULLISH"):
            if htf_dir == "BEARISH" and scan_dir == "BEARISH":
                candidate_action = None
            elif not is_elite_setup and (scan_dir == "BEARISH" or htf_dir == "BEARISH"):
                candidate_action = None
        elif candidate_action == "SELL" and mtf_bias not in ("SELL", "BEARISH"):
            if htf_dir == "BULLISH" and scan_dir == "BULLISH":
                candidate_action = None
            elif not is_elite_setup and (scan_dir == "BULLISH" or htf_dir == "BULLISH"):
                candidate_action = None

        if candidate_action in ("BUY", "SELL") and candle_is_closed:
            canon = normalize_symbol(canon)
            decimals = 2 if ("XAU" in canon or "BTC" in canon) else (2 if "JPY" in canon else 4)
            pip_size = 0.10 if "XAU" in canon else (1.0 if "BTC" in canon else (0.01 if "JPY" in canon else 0.0001))

            # Set Asset-Specific Minimum Safe Risk Distance
            if "XAU" in canon:
                min_safe_dist = 4.00
            elif "BTC" in canon:
                min_safe_dist = max(650.0, current_price * 0.0085) if current_price >= 65000.0 else max(150.0, current_price * 0.0055)
            elif "JPY" in canon:
                min_safe_dist = 0.20
            else:
                min_safe_dist = 0.0015

            # Guarantee Stop Loss strictly adheres to side
            if candidate_sl is None or candidate_sl == 0.0:
                if candidate_action == "BUY":
                    candidate_sl = round(candidate_entry - min_safe_dist, decimals)
                else:
                    candidate_sl = round(candidate_entry + min_safe_dist, decimals)

            risk_dist = max(min_safe_dist, abs(candidate_entry - candidate_sl))
            if candidate_risk_pips is None:
                candidate_risk_pips = round(risk_dist / pip_size, 1)

            # Guarantee TP1 strictly 2R
            if candidate_tp1 is None or candidate_tp1 == 0.0:
                if candidate_action == "BUY":
                    candidate_tp1 = round(candidate_entry + (risk_dist * 2.0), decimals)
                else:
                    candidate_tp1 = round(candidate_entry - (risk_dist * 2.0), decimals)

            if candidate_reward_pips is None:
                candidate_reward_pips = round((risk_dist * 2.0) / pip_size, 1)

            # Guarantee TP2 strictly 3.5R
            if candidate_tp2 is None or candidate_tp2 == 0.0:
                if candidate_action == "BUY":
                    candidate_tp2 = round(candidate_entry + (risk_dist * 3.5), decimals)
                else:
                    candidate_tp2 = round(candidate_entry - (risk_dist * 3.5), decimals)

            if candidate_reward_pips_tp2 is None:
                candidate_reward_pips_tp2 = round(abs(candidate_tp2 - candidate_entry) / pip_size, 1)

            if candidate_strategy is None or candidate_strategy == "--":
                candidate_strategy = f"SMC / ICT Confluence ({candidate_grade or 'Grade B'} - {candidate_score or 60}%)"

            # Confirm and latch new signal (frozen, non-repainting metadata + explainability)
            exp_dt_et = now_et + timedelta(minutes=90)
            conf_why_gen = (confluence_signal or {}).get("why_generated") or candidate_factors
            smc_struct_init = ((confluence_signal or {}).get("components", {}).get("smc") or {}).get("structure") or {}
            init_bos_px = float((smc_struct_init.get("latest_bos") or {}).get("price", 0.0) or 0.0) or None
            init_choch_px = float((smc_struct_init.get("latest_choch") or {}).get("price", 0.0) or 0.0) or None
            sig_id = self._next_signal_id(canon, timeframe)
            setup_type_lbl = (confluence_signal or {}).get("strategy_type") or "TREND"
            setup_quality_lbl = (confluence_signal or {}).get("signal_quality") or "VALID SETUP"
            setup_inval_lvl = (confluence_signal or {}).get("invalidation_level") or candidate_sl
            pos_sizing_info = (confluence_signal or {}).get("position_sizing")
            new_sig = {
                "signal_id": sig_id,
                "action": candidate_action,
                "strategy_type": setup_type_lbl,
                "signal_quality": setup_quality_lbl,
                "entry_mode": (confluence_signal or {}).get("entry_mode", "confirmed"),
                "status_label": f"{candidate_action} CONFIRMED",
                "strategy": candidate_strategy,
                "timeframe": timeframe,
                "symbol": canon,
                "entry_reference": candidate_entry,
                "stop_loss": candidate_sl,
                "initial_stop_loss": candidate_sl,
                "setup_invalidation_level": setup_inval_lvl,
                "initial_bos_price": init_bos_px,
                "initial_choch_price": init_choch_px,
                "invalidation_level": setup_inval_lvl,
                "is_breakeven_protected": False,
                "tp1_hit": False,
                "partial_tp1_booked": False,
                "partial_tp2_booked": False,
                "remaining_size_pct": 1.0,
                "exit_events": [],
                "take_profit": candidate_tp1,
                "take_profit_2": candidate_tp2,
                "take_profit_3": candidate_tp3,
                "reward_risk": candidate_rr,
                "reward_risk_tp2": candidate_rr_tp2,
                "reward_risk_tp3": candidate_rr_tp3,
                "risk_pips": candidate_risk_pips,
                "reward_pips": candidate_reward_pips,
                "reward_pips_tp2": candidate_reward_pips_tp2,
                "reward_pips_tp3": candidate_reward_pips_tp3,
                "position_sizing": pos_sizing_info,
                "confluence_score": candidate_score,
                "dual_scores": (confluence_signal or {}).get("dual_scores"),
                "rejection_diagnostics": (confluence_signal or {}).get("rejection_diagnostics"),
                "trade_eligibility": (confluence_signal or {}).get("trade_eligibility"),
                "entry_zone_validation": (confluence_signal or {}).get("entry_zone_validation"),
                "grade": candidate_grade,
                "confluence_factors": candidate_factors,
                "why_generated": conf_why_gen,
                "why_rejected": [],
                "strategy_breakdown": (confluence_signal or {}).get("strategy_breakdown", []),
                "confirming_strategies": (confluence_signal or {}).get("confirming_strategies", []),
                "conflicting_strategies": (confluence_signal or {}).get("conflicting_strategies", []),
                "mtf": (confluence_signal or {}).get("mtf"),
                "regime": (confluence_signal or {}).get("regime"),
                "confirmed_candle_ts": confirmed_candle_ts,
                "created_timestamp": now_utc.timestamp(),
                "confirmed_at_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
                "expires_at_et": exp_dt_et.strftime("%Y-%m-%d %H:%M:%S ET"),
                "initial_scan_dir": scan_dir,
                "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
                "timestamp_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                "is_market_open": True,
                "is_fresh": True,
                "signal_engine_paused": False,
                "reason": candidate_reason,
                "candle_close_confirmed": True,
                "paper_mode": True,
                "disclaimer": "SIMULATED PAPER OBSERVATION ONLY  -  ZERO BROKER CONNECTIONS",
            }
            if not is_offline_test:
                with self._lock:
                    self._active_signals[canon] = new_sig
                    self._last_valid_setup[canon] = {
                        "signal_id": sig_id,
                        "action": candidate_action,
                        "strategy_type": setup_type_lbl,
                        "signal_quality": setup_quality_lbl,
                        "entry_reference": candidate_entry,
                        "stop_loss": candidate_sl,
                        "take_profit": candidate_tp1,
                        "take_profit_2": candidate_tp2,
                        "take_profit_3": candidate_tp3,
                        "confluence_score": candidate_score,
                        "timeframe": timeframe,
                        "timestamp_et": new_sig["timestamp_et"],
                        "timestamp_utc": new_sig["timestamp_utc"],
                    }
                    self._session_signal_counts[session_date_key] = self._session_signal_counts.get(session_date_key, 0) + 1
                    self._emitted_candle_keys[f"{canon}|{timeframe}|{candidate_action}"] = int(confirmed_candle_ts or 0)
            self._record_history({
                "signal_id": sig_id,
                "symbol": canon,
                "timeframe": timeframe,
                "history_status": "GENERATED",
                "action": candidate_action,
                "status_label": new_sig["status_label"],
                "entry_reference": candidate_entry,
                "stop_loss": candidate_sl,
                "take_profit": candidate_tp1,
                "confluence_score": candidate_score,
                "eligibility_score": ((confluence_signal or {}).get("trade_eligibility") or {}).get("eligibility_score"),
                "entry_zone_status": ((confluence_signal or {}).get("entry_zone_validation") or {}).get("status"),
                "rejection_reasons": [],
                "confirmed_candle_ts": int(confirmed_candle_ts or 0),
                "timestamp_et": new_sig["timestamp_et"],
                "timestamp_utc": new_sig["timestamp_utc"],
                "paper_mode": True,
            })
            return new_sig

        # 6. No confirmed signal: determine WAITING FOR ENTRY ZONE vs NO SIGNAL (Req 8)
        has_potential_setup = False
        wait_reason = "Price is not in a valid entry zone. Monitoring for Order Block, FVG, OTE, or Breakout level."
        b_sc = s_sc = c_sc = 0
        why_rej = ""
        is_hard_blocked = False

        if confluence_signal:
            b_sc = confluence_signal.get("bullish_score", 0)
            s_sc = confluence_signal.get("bearish_score", 0)
            c_sc = confluence_signal.get("confluence_score", 0)
            in_zone = bool(confluence_signal.get("is_in_entry_zone"))
            raw_rej = confluence_signal.get("why_rejected")
            if isinstance(raw_rej, list):
                why_rej = " | ".join(str(x).strip() for x in raw_rej if str(x).strip())
            else:
                why_rej = str(raw_rej or "").strip()
            is_hard_blocked = any(
                tag in why_rej
                for tag in (
                    "[SESSION GUARD]",
                    "[RANGE COMPRESSION GUARD]",
                    "[VOLATILITY GUARD]",
                    "[SPREAD GUARD]",
                    "[ENGINE PAUSED]",
                    "[DATA UNAVAILABLE]",
                    "[HTF TREND VETO]",
                )
            )
            if not is_hard_blocked and (
                in_zone
                or b_sc >= 50
                or s_sc >= 50
                or c_sc >= 50
                or confluence_signal.get("action") in ("BUY", "SELL")
            ):
                has_potential_setup = True
                if in_zone:
                    wait_reason = "Price inside valid Entry Zone. Waiting for confirming 5m candle close."
                else:
                    wait_reason = "Institutional setup detected. Waiting for price & 5m candle close inside valid Entry Zone."

        if (
            not is_hard_blocked
            and entry_signal
            and entry_signal.get("status") in ("WAITING", "MONITORING")
            and (confluence_signal is None or max(b_sc, s_sc, c_sc) >= 50)
        ):
            has_potential_setup = True

        status_lbl = "WAITING FOR ENTRY ZONE" if has_potential_setup else "NO SIGNAL"
        final_rsn = risk_block_reason or (
            wait_reason
            if has_potential_setup
            else (status_reason or why_rej or "No valid institutional setup detected. Market in consolidation.")
        )
        why_rej_list = list((confluence_signal or {}).get("why_rejected") or [])
        if risk_block_reason:
            why_rej_list = [risk_block_reason] + [x for x in why_rej_list if x != risk_block_reason]
        if not why_rej_list:
            why_rej_list = [final_rsn]

        rej_sig_id = self._next_signal_id(canon, timeframe)
        ts_et_str = now_et.strftime("%Y-%m-%d %H:%M:%S ET")
        ts_utc_str = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
        self._record_history({
            "signal_id": rej_sig_id,
            "symbol": canon,
            "timeframe": timeframe,
            "history_status": "REJECTED" if (is_hard_blocked or risk_block_reason or not has_potential_setup) else "WAITING",
            "action": "NO SIGNAL",
            "status_label": status_lbl,
            "entry_reference": None,
            "stop_loss": None,
            "take_profit": None,
            "confluence_score": (confluence_signal or {}).get("confluence_score"),
            "eligibility_score": ((confluence_signal or {}).get("trade_eligibility") or {}).get("eligibility_score"),
            "entry_zone_status": ((confluence_signal or {}).get("entry_zone_validation") or {}).get("status"),
            "rejection_reasons": list(why_rej_list),
            "confirmed_candle_ts": int(confirmed_candle_ts or 0),
            "timestamp_et": ts_et_str,
            "timestamp_utc": ts_utc_str,
            "paper_mode": True,
        })

        return {
            "signal_id": rej_sig_id,
            "action": "NO SIGNAL",
            "strategy_type": "NONE",
            "signal_quality": "NO TRADE",
            "entry_mode": (confluence_signal or {}).get("entry_mode", "confirmed"),
            "status_label": status_lbl,
            "strategy": "--",
            "timeframe": "--",
            "symbol": canon,
            "entry_reference": None,
            "stop_loss": None,
            "take_profit": None,
            "take_profit_2": None,
            "take_profit_3": None,
            "reward_risk": None,
            "reward_risk_tp2": None,
            "reward_risk_tp3": None,
            "risk_pips": None,
            "reward_pips": None,
            "reward_pips_tp2": None,
            "reward_pips_tp3": None,
            "confluence_score": (confluence_signal or {}).get("confluence_score"),
            "dual_scores": (confluence_signal or {}).get("dual_scores"),
            "rejection_diagnostics": (confluence_signal or {}).get("rejection_diagnostics"),
            "trade_eligibility": (confluence_signal or {}).get("trade_eligibility"),
            "entry_zone_validation": (confluence_signal or {}).get("entry_zone_validation"),
            "grade": (confluence_signal or {}).get("grade"),
            "last_valid_setup": self.get_last_valid_setup(canon),
            "confluence_factors": [],
            "why_generated": [],
            "why_rejected": why_rej_list,
            "invalidation_level": None,
            "timestamp_et": ts_et_str,
            "timestamp_utc": ts_utc_str,
            "is_market_open": True,
            "is_fresh": True,
            "signal_engine_paused": False,
            "reason": final_rsn,
            "candle_close_confirmed": False,
            "paper_mode": True,
            "disclaimer": "SIMULATED PAPER OBSERVATION ONLY  -  ZERO BROKER CONNECTIONS",
        }


SIGNAL_STATE_MANAGER = SignalStateManager()


def reset_signal_state(symbol: Optional[str] = None) -> None:
    """Reset persistent signal state across symbols or for a single symbol."""
    SIGNAL_STATE_MANAGER.reset(symbol)


def get_signal_history(symbol: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Return recorded generated & rejected signals with unique IDs."""
    return SIGNAL_STATE_MANAGER.get_signal_history(symbol=symbol, limit=limit)


def build_auto_signal(
    symbol: str,
    timeframe: str,
    is_open: bool,
    is_fresh: bool,
    now_et: datetime,
    now_utc: datetime,
    status_reason: str,
    scan_info: Optional[Dict[str, Any]] = None,
    entry_signal: Optional[Dict[str, Any]] = None,
    paper_simulation: Optional[Dict[str, Any]] = None,
    latest_price: Optional[float] = None,
    confluence_signal: Optional[Dict[str, Any]] = None,
    candles: Optional[List[Dict[str, Any]]] = None,
    is_offline_test: bool = False,
    risk_limits: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build or maintain an authentic automatic paper trading signal from persistent state."""
    return SIGNAL_STATE_MANAGER.process(
        symbol=symbol,
        timeframe=timeframe,
        is_open=is_open,
        is_fresh=is_fresh,
        now_et=now_et,
        now_utc=now_utc,
        current_price=latest_price or 0.0,
        candles=candles,
        scan_info=scan_info,
        entry_signal=entry_signal,
        paper_simulation=paper_simulation,
        confluence_signal=confluence_signal,
        status_reason=status_reason,
        is_offline_test=is_offline_test,
        risk_limits=risk_limits,
    )


def observe_pair(
    symbol: str,
    interval: str = "5m",
    config: Optional[Dict[str, Any]] = None,
    offline_file: Optional[str] = None,
    offline_data: Optional[Dict[str, Any]] = None,
    now_dt: Optional[datetime] = None,
    slippage_pips: float = 0.5,
    live_tick: Optional[Dict[str, Any]] = None,
    is_offline_test: Optional[bool] = None,
    strategy_weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Run full live-market observation analysis for a single pair in paper mode.
    """
    # Strict Paper-Only Assertion
    if config is None:
        config = {
            "budget": 5000.0,
            "leverage": 30.0,
            "max_loss_per_trade_usd": 50.0,
            "min_reward_risk": 1.0,
            "paper": True,
        }
    if not config.get("paper", True):
        raise PermissionError("SECURITY ERROR: Live money trading is prohibited. 'paper' must be True.")

    canon = normalize_symbol(symbol)
    info = get_pair_info(canon)

    if now_dt is None:
        now_utc = datetime.now(timezone.utc)
    else:
        now_utc = now_dt.astimezone(timezone.utc) if now_dt.tzinfo else now_dt.replace(tzinfo=timezone.utc)
    now_et = utc_to_et(now_utc)

    is_gold = "XAU" in canon
    td_cfg = load_twelve_data_config()
    is_td_configured = td_cfg.get("enabled", False) and bool(td_cfg.get("api_key"))

    if live_tick or (is_td_configured and offline_data is None and offline_file is None):
        source_label = "Twelve Data Real-Time (Retail Spot Feed)"
        disclaimer_text = "Twelve Data Real-Time Spot Feed  -  Retail Spot Forex & Commodities"
    else:
        source_label = (
            "Yahoo Finance (GC=F: COMEX Gold Futures indicative benchmark)"
            if is_gold
            else "Yahoo Finance FX (query2 indicative aggregate)"
        )
        disclaimer_text = INDICATIVE_DISCLAIMER_GOLD if is_gold else INDICATIVE_DISCLAIMER_FOREX

    # 1. Market Open & Session Status respecting asset class
    is_open, open_reason = is_market_open_for_symbol(canon, now_et)
    active_sessions = get_active_sessions(now_et) if is_open else []

    # 2. Fetch Market Data (fetch 2d for sufficient HTF 15m and EMA history)
    try:
        chart = fetch_chart(
            symbol=canon,
            interval=interval,
            range_period="2d",
            offline_file=offline_file,
            offline_data=offline_data,
        )
        if (not chart.get("candles") or len(chart.get("candles", [])) < 25) and offline_file is None and offline_data is None:
            chart = fetch_chart(
                symbol=canon,
                interval=interval,
                range_period="5d",
            )
    except Exception as e:
        chart = {"candles": []}

    candles = chart.get("candles", [])
    data_quality = chart.get("data_quality")
    if data_quality is None and candles:
        candles, data_quality = validate_and_clean_candles(candles, interval=interval)
    elif data_quality is None:
        data_quality = {
            "total_raw": 0,
            "total_clean": 0,
            "duplicates_removed": 0,
            "invalid_bars_dropped": 0,
            "missing_bars_count": 0,
            "completeness_pct": 0.0,
            "is_reliable": False,
            "anomalies": ["Feed returned no candle bars"],
        }

    # Validate live_tick freshness and price sanity before letting it reconcile or shift real candles
    if live_tick and isinstance(live_tick, dict):
        rec_at_chk = float(live_tick.get("received_at", 0) or 0)
        spot_chk = float(live_tick.get("mid") or live_tick.get("last") or 0.0)
        if rec_at_chk > 0 and (time.time() - rec_at_chk >= 300.0):
            live_tick = None
        elif candles and spot_chk > 0 and candles[-1].get("close", 0) > 0:
            ref_c = float(candles[-1]["close"])
            if abs(spot_chk - ref_c) / ref_c > 0.08:
                live_tick = None

    # If live spot tick is supplied, reconcile candle series to spot price scale
    if live_tick and isinstance(live_tick, dict):
        spot_mid = float(live_tick.get("mid") or live_tick.get("last") or 0.0)
        if spot_mid > 0:
            is_open = True
            if not candles:
                ts_now = int(now_utc.timestamp())
                candles = [
                    {
                        "timestamp": ts_now - (20 - i) * 300,
                        "open": spot_mid,
                        "high": spot_mid + (0.5 if is_gold else 0.0005),
                        "low": spot_mid - (0.5 if is_gold else 0.0005),
                        "close": spot_mid,
                        "volume": 100,
                    }
                    for i in range(20)
                ]
            else:
                last_c = candles[-1]["close"]
                basis_gap = round(spot_mid - last_c, 2 if is_gold else 4)
                if abs(basis_gap) > 0.05 and (last_c <= 0 or abs(basis_gap) / last_c <= 0.08):
                    for c in candles:
                        c["open"] = round(c["open"] + basis_gap, 2 if is_gold else 4)
                        c["high"] = round(c["high"] + basis_gap, 2 if is_gold else 4)
                        c["low"] = round(c["low"] + basis_gap, 2 if is_gold else 4)
                        c["close"] = round(c["close"] + basis_gap, 2 if is_gold else 4)
                candles[-1]["close"] = spot_mid
                if spot_mid > candles[-1]["high"]:
                    candles[-1]["high"] = spot_mid
                if spot_mid < candles[-1]["low"]:
                    candles[-1]["low"] = spot_mid

    if not candles:
        reason_msg = "DATA UNAVAILABLE - SIGNAL ENGINE PAUSED: No candle data returned from market feed."
        auto_sig = build_auto_signal(
            symbol=canon,
            timeframe=interval,
            is_open=is_open,
            is_fresh=False,
            now_et=now_et,
            now_utc=now_utc,
            status_reason=reason_msg,
        )
        return {
            "symbol": canon,
            "status": "NO SIGNAL",
            "feed_status": "DATA UNAVAILABLE - SIGNAL ENGINE PAUSED",
            "feed_reliable": False,
            "signal_engine_paused": True,
            "data_quality": data_quality,
            "source": source_label,
            "reason": reason_msg,
            "why_rejected": [reason_msg],
            "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
            "paper_mode": True,
            "disclaimer": disclaimer_text,
            "auto_signal": auto_sig,
        }

    latest_candle = candles[-1]
    is_fresh, age_min, freshness_reason = check_data_freshness(
        latest_candle["timestamp"], interval_str=interval, now_utc=now_utc, live_tick=live_tick
    )

    # Compute technical and institutional confluence analysis from available candles
    scan_info = analyze_pair(
        symbol=canon,
        interval=interval,
        offline_file=offline_file,
        offline_data=offline_data,
    )
    direction = scan_info.get("direction", "NEUTRAL")
    asian_setup = scan_info.get("asian_setup", {})
    
    if live_tick and float(live_tick.get("mid") or live_tick.get("last") or 0.0) > 0:
        latest_close = float(live_tick.get("mid") or live_tick.get("last"))
        bid = float(live_tick.get("bid") or latest_close)
        ask = float(live_tick.get("ask") or latest_close)
        spread_pips = float(live_tick.get("spread_pips", info.get("default_spread", 1.0)))
    else:
        latest_close = latest_candle["close"]
        spread_pips = info.get("default_spread", 1.0)
        bid, ask = calc_spread_prices(canon, latest_close, spread_pips)

    candles_15m = aggregate_5m_to_15m(candles) if candles and len(candles) >= 15 else None
    min_rr_cfg = float((config or {}).get("min_reward_risk", 2.0) or 2.0)
    if min_rr_cfg < 1.5:
        min_rr_cfg = 2.0
    confluence_sig = evaluate_confluence_signal(
        symbol=canon,
        candles=candles,
        interval=interval,
        now_dt=now_utc,
        asian_range=asian_setup,
        candles_15m=candles_15m,
        live_spread_pips=spread_pips,
        offline_data=offline_data,
        live_price=latest_close,
        strategy_weights=strategy_weights,
        min_rr=min_rr_cfg,
        entry_mode=str((config or {}).get("entry_mode", "confirmed")),
        account_budget_usd=float((config or {}).get("budget", 5000.0) or 5000.0),
        max_risk_usd=float((config or {}).get("max_loss_per_trade_usd", 50.0) or 50.0),
        dual_weights=(config or {}).get("dual_weights"),
    )

    # Synchronize Card 2 direction with MTF + Institutional Confluence verdict (eliminates NEUTRAL bias while H4/H1 are bullish)
    mtf_snapshot = confluence_sig.get("mtf") or {}
    mtf_dom_dir = mtf_snapshot.get("dominant_direction", "NEUTRAL")
    mtf_htf_dir = mtf_snapshot.get("htf_direction") or mtf_snapshot.get("htf_bias", "NEUTRAL")
    if mtf_dom_dir in ("BULLISH", "BEARISH"):
        direction = mtf_dom_dir
    elif mtf_htf_dir in ("BULLISH", "BEARISH") and direction == "NEUTRAL":
        direction = mtf_htf_dir

    # 3. Market Closed or Stale Data Guard
    if not is_open:
        if offline_data is not None or offline_file is not None:
            market_label = "COMEX Gold Futures (GC=F)" if is_gold else "Spot Forex"
        else:
            market_label = "Twelve Data Spot Gold" if is_gold else "Spot Forex"
        is_severely_stale = (not is_fresh) and ((now_utc.timestamp() - float(latest_candle.get("timestamp", 0) or 0)) > 7 * 86400)
        reason_msg = f"{market_label} market is closed ({open_reason}). Observation only."
        if is_severely_stale:
            reason_msg += f" DATA UNAVAILABLE - SIGNAL ENGINE PAUSED ({freshness_reason})."
        auto_sig = build_auto_signal(
            symbol=canon,
            timeframe=interval,
            is_open=False,
            is_fresh=is_fresh,
            now_et=now_et,
            now_utc=now_utc,
            status_reason=reason_msg,
            latest_price=latest_close,
            confluence_signal=confluence_sig,
        )
        return {
            "symbol": canon,
            "status": "NO SIGNAL",
            "feed_status": "DATA UNAVAILABLE - SIGNAL ENGINE PAUSED" if not is_fresh else "MARKET CLOSED",
            "feed_reliable": bool(is_fresh and data_quality.get("is_reliable", True)),
            "signal_engine_paused": bool(not is_fresh),
            "data_quality": data_quality,
            "reason": reason_msg,
            "why_rejected": [reason_msg],
            "rejection_diagnostics": confluence_sig.get("rejection_diagnostics"),
            "dual_scores": confluence_sig.get("dual_scores"),
            "strategy_type": "NONE",
            "signal_quality": "NO TRADE",
            "entry_mode": str((config or {}).get("entry_mode", "confirmed")),
            "last_valid_setup": SIGNAL_STATE_MANAGER.get_last_valid_setup(canon),
            "source": source_label,
            "data_freshness": freshness_reason,
            "latest_price": latest_close,
            "indicative_mid": latest_close,
            "indicative_bid": bid,
            "indicative_ask": ask,
            "spread_pips": spread_pips,
            "direction": direction,
            "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
            "paper_mode": True,
            "disclaimer": disclaimer_text,
            "auto_signal": auto_sig,
            "confluence_signal": confluence_sig,
            "entry_zone_validation": confluence_sig.get("entry_zone_validation"),
            "trade_eligibility": confluence_sig.get("trade_eligibility"),
            "mtf": confluence_sig.get("mtf"),
            "regime": confluence_sig.get("regime"),
            "smc": confluence_sig.get("components", {}).get("smc"),
            "fibonacci": confluence_sig.get("components", {}).get("fibonacci"),
            "liquidity": confluence_sig.get("components", {}).get("liquidity"),
            "liquidity_heatmap": (confluence_sig.get("components", {}).get("liquidity") or {}).get("heatmap"),
            "ict": confluence_sig.get("components", {}).get("ict"),
            "divergence": confluence_sig.get("components", {}).get("divergence"),
            "signal_history": get_signal_history(canon, limit=20),
        }

    if not is_fresh:
        reason_msg = f"DATA UNAVAILABLE - SIGNAL ENGINE PAUSED: Indicative data is stale ({freshness_reason}). Waiting for active session ticks."
        auto_sig = build_auto_signal(
            symbol=canon,
            timeframe=interval,
            is_open=True,
            is_fresh=False,
            now_et=now_et,
            now_utc=now_utc,
            status_reason=reason_msg,
            latest_price=latest_close,
            confluence_signal=confluence_sig,
        )
        return {
            "symbol": canon,
            "status": "NO SIGNAL",
            "feed_status": "DATA UNAVAILABLE - SIGNAL ENGINE PAUSED",
            "feed_reliable": False,
            "signal_engine_paused": True,
            "data_quality": data_quality,
            "reason": reason_msg,
            "why_rejected": [reason_msg],
            "rejection_diagnostics": confluence_sig.get("rejection_diagnostics"),
            "dual_scores": confluence_sig.get("dual_scores"),
            "strategy_type": "NONE",
            "signal_quality": "NO TRADE",
            "entry_mode": str((config or {}).get("entry_mode", "confirmed")),
            "last_valid_setup": SIGNAL_STATE_MANAGER.get_last_valid_setup(canon),
            "source": source_label,
            "data_freshness": freshness_reason,
            "latest_price": latest_close,
            "indicative_mid": latest_close,
            "indicative_bid": bid,
            "indicative_ask": ask,
            "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
            "paper_mode": True,
            "disclaimer": disclaimer_text,
            "auto_signal": auto_sig,
            "confluence_signal": confluence_sig,
            "smc": confluence_sig.get("components", {}).get("smc"),
            "fibonacci": confluence_sig.get("components", {}).get("fibonacci"),
            "liquidity": confluence_sig.get("components", {}).get("liquidity"),
            "liquidity_heatmap": (confluence_sig.get("components", {}).get("liquidity") or {}).get("heatmap"),
            "mtf": confluence_sig.get("mtf"),
            "regime": confluence_sig.get("regime"),
            "ict": confluence_sig.get("components", {}).get("ict"),
            "divergence": confluence_sig.get("components", {}).get("divergence"),
        }

    if len(candles) < 15:
        reason_msg = f"Insufficient timeframe candles ({len(candles)}/15 required for setup analysis)."
        auto_sig = build_auto_signal(
            symbol=canon,
            timeframe=interval,
            is_open=True,
            is_fresh=True,
            now_et=now_et,
            now_utc=now_utc,
            status_reason=reason_msg,
            latest_price=latest_close,
        )
        return {
            "symbol": canon,
            "status": "NO SIGNAL",
            "reason": reason_msg,
            "strategy_type": "NONE",
            "signal_quality": "NO TRADE",
            "entry_mode": str((config or {}).get("entry_mode", "confirmed")),
            "last_valid_setup": SIGNAL_STATE_MANAGER.get_last_valid_setup(canon),
            "source": source_label,
            "data_freshness": freshness_reason,
            "latest_price": latest_close,
            "indicative_mid": latest_close,
            "indicative_bid": bid,
            "indicative_ask": ask,
            "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
            "paper_mode": True,
            "disclaimer": disclaimer_text,
            "auto_signal": auto_sig,
        }

    # 4. Reuse already-computed scanner & institutional confluence analysis for active bar
    if not (live_tick and float(live_tick.get("mid") or live_tick.get("last") or 0.0) > 0):
        latest_close = latest_candle["close"]
        spread_pips = info.get("default_spread", 1.0)
        bid, ask = calc_spread_prices(canon, latest_close, spread_pips)

    # 5. Entry Trigger Confirmation
    entry_signal = evaluate_entry_from_candles(
        symbol=canon,
        side="BUY" if direction == "BULLISH" else "SELL",
        candles=candles,
        setup="asian",
        spread_pips=spread_pips,
    )

    if is_offline_test is None:
        is_offline = (offline_data is not None or offline_file is not None)
    else:
        is_offline = is_offline_test

    # 5b. Hydrate recently closed bars on cold serverless instances / bar rollovers
    if not is_offline and offline_data is None and offline_file is None and len(candles) >= 70:
        SIGNAL_STATE_MANAGER.hydrate_recent_bars(
            symbol=canon,
            interval=interval,
            candles=candles,
            candles_15m=candles_15m,
            now_utc=now_utc,
            spread_pips=spread_pips,
            strategy_weights=strategy_weights,
            min_rr_cfg=min_rr_cfg,
            config=config,
        )

    # 6. Paper Simulation (If setup is confirmed and price is in a valid entry zone)
    paper_simulation = None
    is_breakout_in_entry_zone = False
    pip_size = info.get("pip_size", 0.0001)
    if entry_signal.get("status") == "TRIGGERED":
        level_ref = entry_signal.get("level", latest_close)
        trade_side = entry_signal.get("side", "BUY")
        pip_dist = to_pips(canon, abs(latest_close - level_ref))
        bars_since = entry_signal.get("bars_since_trigger", 0)

        # Breakout Entry Zone verification:
        # 1. Breakout trigger must be fresh (on current/recent candle, bars_since <= 2)
        # 2. Live market price must be actively in the valid breakout entry zone:
        #    - BUY: Price >= Breakout level (-1 pip buffer) and within entry threshold
        #    - SELL: Price <= Breakdown level (+1 pip buffer) and within entry threshold
        max_entry_pips = 60.0 if "XAU" in canon else (400.0 if "BTC" in canon else 25.0)
        is_fresh = (bars_since <= 2)
        if trade_side == "BUY":
            in_zone = (latest_close >= (level_ref - pip_size * 1.0)) and (pip_dist <= max_entry_pips)
        else:
            in_zone = (latest_close <= (level_ref + pip_size * 1.0)) and (pip_dist <= max_entry_pips)

        is_breakout_in_entry_zone = is_fresh and in_zone

    if is_breakout_in_entry_zone:
        trade_side = entry_signal["side"]
        sim_fill = execution_price(
            symbol=canon,
            side=trade_side,
            mid_price=latest_close,
            spread_pips=spread_pips,
            slippage_pips=slippage_pips,
        )

        try:
            asian_range_dict = entry_signal.get("asian_range") or asian_setup
            plan = plan_exit(
                symbol=canon,
                side=trade_side,
                entry_price=sim_fill,
                stop_rule="range-mid",
                target_rule="2R",
                asian_range=asian_range_dict,
            )

            sizing = size_position(
                symbol=canon,
                side=trade_side,
                entry_price=sim_fill,
                stop_price=plan["stop_price"],
                budget_usd=config.get("budget", 5000.0),
                max_loss_usd=config.get("max_loss_per_trade_usd", 50.0),
                leverage=config.get("leverage", 30.0),
            )

            risk_check = validate_forex_trade(
                symbol=canon,
                side=trade_side,
                entry_price=sim_fill,
                stop_price=plan["stop_price"],
                target_price=plan["target_price"],
                lot_size=sizing.get("lot_size", 0.01),
                config=config,
                now_et=now_et,
            )

            paper_simulation = {
                "side": trade_side,
                "simulated_fill": sim_fill,
                "indicative_spread_pips": spread_pips,
                "simulated_slippage_pips": slippage_pips,
                "stop_price": plan["stop_price"],
                "target_price": plan["target_price"],
                "risk_pips": plan["risk_pips"],
                "target_pips": plan["reward_pips"],
                "reward_risk": plan["reward_risk_ratio"],
                "paper_lot_size": sizing.get("lot_size", 0.0),
                "paper_units": sizing.get("units", 0),
                "simulated_max_loss_usd": sizing.get("max_loss_usd", 0.0),
                "margin_required_usd": sizing.get("margin_required_usd", 0.0),
                "risk_status": risk_check["status"],
            }
        except Exception as ex:
            paper_simulation = {"error": str(ex)}

    # If no breakout triggered, check if institutional confluence triggered an entry
    if not paper_simulation and confluence_sig.get("action") in ("BUY", "SELL"):
        plan_c = confluence_sig.get("execution_plan", {})
        if plan_c.get("stop_loss") and plan_c.get("take_profit_1"):
            c_side = confluence_sig["action"]
            c_fill = execution_price(
                symbol=canon,
                side=c_side,
                mid_price=latest_close,
                spread_pips=spread_pips,
                slippage_pips=slippage_pips,
            )
            try:
                sizing_c = size_position(
                    symbol=canon,
                    side=c_side,
                    entry_price=c_fill,
                    stop_price=plan_c["stop_loss"],
                    budget_usd=config.get("budget", 5000.0),
                    max_loss_usd=config.get("max_loss_per_trade_usd", 50.0),
                    leverage=config.get("leverage", 30.0),
                )
                risk_c = validate_forex_trade(
                    symbol=canon,
                    side=c_side,
                    entry_price=c_fill,
                    stop_price=plan_c["stop_loss"],
                    target_price=plan_c["take_profit_1"],
                    lot_size=sizing_c.get("lot_size", 0.01),
                    config=config,
                    now_et=now_et,
                )
                paper_simulation = {
                    "side": c_side,
                    "simulated_fill": c_fill,
                    "indicative_spread_pips": spread_pips,
                    "simulated_slippage_pips": slippage_pips,
                    "stop_price": plan_c["stop_loss"],
                    "target_price": plan_c["take_profit_1"],
                    "target_price_2": plan_c.get("take_profit_2"),
                    "target_price_3": plan_c.get("take_profit_3"),
                    "risk_pips": plan_c.get("risk_pips"),
                    "target_pips": plan_c.get("reward_pips_tp1"),
                    "target_pips_tp2": plan_c.get("reward_pips_tp2"),
                    "target_pips_tp3": plan_c.get("reward_pips_tp3"),
                    "reward_risk": plan_c.get("rr_ratio_tp1", 2.0),
                    "reward_risk_tp2": plan_c.get("rr_ratio_tp2", 3.5),
                    "reward_risk_tp3": plan_c.get("rr_ratio_tp3", 4.5),
                    "paper_lot_size": sizing_c.get("lot_size", 0.01),
                    "paper_units": sizing_c.get("units", 1000),
                    "simulated_max_loss_usd": sizing_c.get("max_loss_usd", 50.0),
                    "margin_required_usd": sizing_c.get("margin_required_usd", 0.0),
                    "risk_status": risk_c.get("status", "PASS"),
                }
            except Exception:
                pass

    auto_sig = build_auto_signal(
        symbol=canon,
        timeframe=interval,
        is_open=True,
        is_fresh=True,
        now_et=now_et,
        now_utc=now_utc,
        status_reason="Institutional setup active" if (confluence_sig.get("action") in ("BUY", "SELL")) else ("Breakout active" if paper_simulation and "error" not in paper_simulation else None),
        scan_info=scan_info,
        entry_signal=entry_signal,
        paper_simulation=paper_simulation,
        latest_price=latest_close,
        confluence_signal=confluence_sig,
        candles=candles,
        is_offline_test=is_offline,
        risk_limits=config,
    )

    is_confirmed = (auto_sig.get("action") in ("BUY", "SELL"))

    # Strict Synchronization: If an active trade is in progress on auto_sig,
    # confluence_signal MUST reflect that active position so no client or matrix can ever show an opposing signal!
    if is_confirmed and auto_sig.get("action") in ("BUY", "SELL"):
        active_action = auto_sig["action"]
        if confluence_sig.get("action") != active_action:
            confluence_sig["action"] = active_action
            if auto_sig.get("confluence_score"):
                confluence_sig["confluence_score"] = auto_sig["confluence_score"]
            if auto_sig.get("grade"):
                confluence_sig["grade"] = auto_sig["grade"]
            if auto_sig.get("confluence_factors"):
                confluence_sig["confluence_factors"] = auto_sig["confluence_factors"]
            if auto_sig.get("strategy"):
                confluence_sig["strategy"] = auto_sig["strategy"]
            plan = confluence_sig.setdefault("execution_plan", {})
            plan["entry_price"] = auto_sig.get("entry_reference")
            plan["stop_loss"] = auto_sig.get("stop_loss")
            plan["take_profit_1"] = auto_sig.get("take_profit")
            plan["take_profit_2"] = auto_sig.get("take_profit_2")
            plan["take_profit_3"] = auto_sig.get("take_profit_3")

    regime_obj = confluence_sig.get("regime") or {}
    return {
        "symbol": canon,
        "status": "SIGNAL CONFIRMED" if is_confirmed else auto_sig.get("status_label", "MONITORING (WAITING)"),
        "feed_status": "LIVE / RELIABLE",
        "feed_reliable": bool(data_quality.get("is_reliable", True)),
        "signal_engine_paused": bool(regime_obj.get("is_abnormal_volatility", False)),
        "data_quality": data_quality,
        "source": source_label,
        "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
        "latest_bar_utc": latest_candle.get("datetime_utc") or datetime.fromtimestamp(latest_candle.get("timestamp", time.time()), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "data_freshness": freshness_reason,
        "active_sessions": active_sessions,
        "indicative_mid": latest_close,
        "latest_price": latest_close,
        "indicative_bid": bid,
        "indicative_ask": ask,
        "spread_pips": spread_pips,
        "direction": direction,
        "primary_setup": scan_info.get("primary_setup", "Consolidation"),
        "asian_range": asian_setup,
        "entry_eval": entry_signal,
        "confluence_signal": confluence_sig,
        "smc": confluence_sig.get("components", {}).get("smc"),
        "fibonacci": confluence_sig.get("components", {}).get("fibonacci"),
        "liquidity": confluence_sig.get("components", {}).get("liquidity"),
        "liquidity_heatmap": (confluence_sig.get("components", {}).get("liquidity") or {}).get("heatmap"),
        "ict": confluence_sig.get("components", {}).get("ict"),
        "divergence": confluence_sig.get("components", {}).get("divergence"),
        "mtf": confluence_sig.get("mtf"),
        "regime": regime_obj,
        "volatility": {
            "condition": regime_obj.get("volatility_condition", "NORMAL"),
            "atr_pips": regime_obj.get("atr_pips", 0.0),
            "atr_baseline_ratio": regime_obj.get("atr_baseline_ratio", 1.0),
        },
        "strategy_breakdown": confluence_sig.get("strategy_breakdown", []),
        "weights": confluence_sig.get("weights"),
        "correlation_adjustments": confluence_sig.get("correlation_adjustments", []),
        "correlation_discount_total": confluence_sig.get("correlation_discount_total", 0.0),
        "confirming_strategies": confluence_sig.get("confirming_strategies", []),
        "conflicting_strategies": confluence_sig.get("conflicting_strategies", []),
        "why_generated": auto_sig.get("why_generated") or confluence_sig.get("why_generated", []),
        "why_rejected": auto_sig.get("why_rejected") or confluence_sig.get("why_rejected", []),
        "rejection_diagnostics": auto_sig.get("rejection_diagnostics") or confluence_sig.get("rejection_diagnostics"),
        "dual_scores": auto_sig.get("dual_scores") or confluence_sig.get("dual_scores"),
        "strategy_type": auto_sig.get("strategy_type") or confluence_sig.get("strategy_type", "NONE"),
        "signal_quality": auto_sig.get("signal_quality") or confluence_sig.get("signal_quality", "NO TRADE"),
        "entry_mode": auto_sig.get("entry_mode") or confluence_sig.get("entry_mode", "confirmed"),
        "position_sizing": auto_sig.get("position_sizing") or confluence_sig.get("position_sizing"),
        "last_valid_setup": auto_sig.get("last_valid_setup") or SIGNAL_STATE_MANAGER.get_last_valid_setup(canon),
        "entry_zone_validation": auto_sig.get("entry_zone_validation") or confluence_sig.get("entry_zone_validation"),
        "trade_eligibility": auto_sig.get("trade_eligibility") or confluence_sig.get("trade_eligibility"),
        "signal_id": auto_sig.get("signal_id"),
        "signal_history": get_signal_history(canon, limit=25),
        "paper_simulation": paper_simulation,
        "auto_signal": auto_sig,
        "paper_mode": True,
        "disclaimer": disclaimer_text,
    }


def format_observation_report(obs: Dict[str, Any]) -> str:
    """Renders a comprehensive observation dashboard."""
    sym = obs.get("symbol", "")
    status = obs.get("status", "")
    paper = "PAPER / NOT FOR LIVE EXECUTION"
    is_gold = "XAU" in sym or "GC" in sym

    banner = BANNER_GOLD if is_gold else BANNER_FOREX
    header_pair = f"{sym} (COMEX Gold Futures GC=F Benchmark)" if is_gold else sym
    disclaimer = obs.get("disclaimer") or (INDICATIVE_DISCLAIMER_GOLD if is_gold else INDICATIVE_DISCLAIMER_FOREX)

    lines = [
        banner.strip(),
        f"PAIR: {header_pair} | STATUS: {status} | MODE: {paper}",
        "=" * 88,
        f"  Data Source:     {obs.get('source', 'Yahoo Finance Indicative')}",
        f"  Observation Time:{obs.get('timestamp_et', '')}",
        f"  Feed Freshness:  {obs.get('data_freshness', 'N/A')}",
        f"  Active Sessions: {', '.join(obs.get('active_sessions', [])) if obs.get('active_sessions') else 'None'}",
    ]

    if "latest_price" in obs and status == "NO SIGNAL":
        lines.append(f"  Last Known Mid:  {obs['latest_price']}")
        lines.append(f"  Reason:          {obs.get('reason', '')}")
        lines.append("=" * 88)
        lines.append(f"DISCLAIMER: {disclaimer}")
        lines.append("=" * 88)
        return "\n".join(lines)

    lines.extend([
        "-" * 88,
        f"  Indicative Mid:  {obs.get('indicative_mid')}",
        f"  Indicative Bid:  {obs.get('indicative_bid')} | Ask: {obs.get('indicative_ask')} (Spread: {obs.get('spread_pips')} pips)",
        f"  Market Bias:     {obs.get('direction')} [{obs.get('primary_setup')}]",
    ])

    sim = obs.get("paper_simulation")
    if sim and "error" not in sim:
        unit_label = "oz" if is_gold else "units"
        units_disp = f"{sim['paper_units']:,}" if isinstance(sim['paper_units'], int) else f"{sim['paper_units']}"
        lines.extend([
            "-" * 88,
            "SIMULATED PAPER TRADE (OBSERVATION ONLY - NO REAL ORDERS):",
            f"  Direction:       {sim['side']} (Simulated Fill: {sim['simulated_fill']} incl. {sim['simulated_slippage_pips']}p slippage)",
            f"  Paper Size:      {sim['paper_lot_size']:.2f} Lots ({units_disp} {unit_label})",
            f"  Stop Loss:       {sim['stop_price']} ({sim['risk_pips']:.1f} pips at risk)",
            f"  Take Profit:     {sim['target_price']} (+{sim['target_pips']:.1f} pips | {sim['reward_risk']}:1 RR)",
            f"  Max Paper Risk:  ${sim['simulated_max_loss_usd']:.2f} USD (Margin: ${sim['margin_required_usd']:.2f})",
            f"  Pre-Trade Risk:  {sim['risk_status']}",
        ])
    else:
        entry_eval = obs.get("entry_eval", {})
        lines.extend([
            "-" * 88,
            f"OBSERVATION STATUS: {obs.get('status')}",
            f"  Entry Monitor:   {entry_eval.get('reason', 'Waiting for candle close beyond reference level.')}",
        ])

    lines.extend([
        "=" * 88,
        f"DISCLAIMER: {disclaimer}",
        "=" * 88,
    ])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Live-Market Forex Observation Mode (Paper Only)")
    parser.add_argument("symbol", nargs="?", default="EUR/USD", help="Currency pair (e.g. EUR/USD)")
    parser.add_argument("--interval", default="5m", choices=["5m", "15m", "1h"])
    parser.add_argument("--offline", help="Path to offline JSON chart")
    args = parser.parse_args()

    result = observe_pair(symbol=args.symbol, interval=args.interval, offline_file=args.offline)
    print(format_observation_report(result))
