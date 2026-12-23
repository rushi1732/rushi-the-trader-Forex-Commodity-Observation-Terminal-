"""Institutional Confluence & Automated Signal Engine.

Synthesizes:
1. Smart Money Concepts (SMC: BOS, CHoCH, Order Blocks, FVGs)
2. Inner Circle Trader (ICT: Killzones, Silver Bullet, Judas Swings)
3. Fibonacci Retracements & Optimal Trade Entry (OTE 0.618 - 0.786)
4. Session-based Strategies (Asian range accumulation, London/NY expansions)
5. Liquidity Pools & Stop-Loss Hunt Detection (BSL/SSL sweeps / Turtle Soup)

Generates accurate, institutional-grade automated paper trading signals with:
- Action (BUY / SELL / NEUTRAL)
- Entry Price, Invalidation Stop-Loss, TP1 (1:2 R:R), TP2 (1:3+ R:R)
- Confluence Checklist & Confidence Grade (Grade A+, A, B)
- Zero fake signals: Requires multi-factor institutional alignment.

Standard library only, Python 3.8+ compatible.
"""

from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime, timezone
import math

from .pairs import normalize_symbol, get_pair_info, to_pips, from_pips
from .profiles import get_instrument_profile
from .sizer import size_position
from .sessions import utc_to_et, is_market_open_for_symbol
from .fibonacci import analyze_fibonacci
from .smc import analyze_smc
from .ict import analyze_ict
from .liquidity import analyze_liquidity
from .divergence import detect_divergence
from .data import fetch_chart, MAJOR_PAIRS, aggregate_5m_to_15m
from .backtest import calculate_ema
from .mtf import analyze_multi_timeframe
from .regime import detect_market_regime
from .confluence import (
    evaluate_weighted_strategies,
    summarize_strategy_conflicts,
    validate_entry_zones,
    evaluate_trade_eligibility,
    compute_dual_strategy_context,
    score_dual_strategy_models,
    build_signal_rejection_diagnostics,
)


def evaluate_confluence_signal(
    symbol: str,
    candles: List[Dict[str, Any]],
    interval: str = "5m",
    now_dt: Optional[datetime] = None,
    asian_range: Optional[Dict[str, Any]] = None,
    candles_15m: Optional[List[Dict[str, Any]]] = None,
    live_spread_pips: float = 1.8,
    offline_data: Optional[Dict[str, Any]] = None,
    live_price: Optional[float] = None,
    htf_candles: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    strategy_weights: Optional[Dict[str, float]] = None,
    min_rr: float = 2.0,
    entry_mode: str = "confirmed",
    account_budget_usd: float = 5000.0,
    max_risk_usd: float = 50.0,
    dual_weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Evaluates multi-factor institutional confluence across Dual Strategy Pathways:
    - Pathway A: Trend Following (EMA 20/50/200, HH/HL or LH/LL, BOS, Pullback/Breakout-Retest)
    - Pathway B: Reversal Detection (Sweep+Reclaim, CHoCH/MSS, RSI/StochRSI Divergence, Rejection)
    """
    canon = normalize_symbol(symbol)
    pair_info = get_pair_info(canon)
    pip_size = pair_info["pip_size"]
    base_decimals = pair_info["decimals"]

    if not candles or len(candles) < 15:
        return {
            "symbol": canon,
            "action": "NO_SIGNAL",
            "grade": "N/A",
            "confluence_score": 0,
            "reason": "Insufficient candlestick data (minimum 15 bars required)",
        }

    wall_utc = datetime.now(timezone.utc)
    if now_dt is None:
        last_ts = candles[-1].get("timestamp") if candles else None
        if isinstance(last_ts, (int, float)) and last_ts > 0 and abs(wall_utc.timestamp() - float(last_ts)) > 7200:
            now_utc = datetime.fromtimestamp(float(last_ts), tz=timezone.utc)
        else:
            now_utc = wall_utc
    else:
        now_utc = now_dt.astimezone(timezone.utc) if now_dt.tzinfo else now_dt.replace(tzinfo=timezone.utc)
    now_et = utc_to_et(now_utc)

    if live_price is not None and float(live_price) > 0:
        raw_cur_p = float(live_price)
    else:
        raw_cur_p = float(candles[-1]["close"])
    latest_candle = candles[-1]

    # Volatility & ATR Buffer Calculation (14-period true range)
    sub_candles = candles[-15:]
    if len(sub_candles) >= 2:
        recent_ranges = []
        for i in range(1, len(sub_candles)):
            c_curr = sub_candles[i]
            c_prev = sub_candles[i - 1]
            h = c_curr["high"]
            l = c_curr["low"]
            pc = c_prev["close"]
            tr = max(h - l, abs(h - pc), abs(l - pc))
            recent_ranges.append(tr)
    else:
        recent_ranges = [max(c["high"] - c["low"], 0.0001) for c in candles]
    avg_bar_range = sum(recent_ranges) / len(recent_ranges) if recent_ranges else (pip_size * 15)

    # Instrument-Specific Optimization Profile (no Gold hardcoding in FX / Crypto)
    profile = get_instrument_profile(canon, current_price=raw_cur_p, atr_price=avg_bar_range)
    decimals = int(profile["signal_decimals"])
    current_price = round(raw_cur_p, decimals)
    min_risk_pips = float(profile["effective_min_sl_pips"])
    max_risk_pips = float(profile["effective_max_sl_pips"])
    min_risk_dist = from_pips(canon, min_risk_pips)
    max_risk_dist = from_pips(canon, max_risk_pips)
    sl_buffer = max(
        avg_bar_range * float(profile.get("sl_atr_buffer_mult", 0.85)),
        live_spread_pips * pip_size * 1.1,
    )

    # Ensure 15m HTF candles are available (synthesizing from 5m if needed)
    if not candles_15m or len(candles_15m) < 10:
        try:
            candles_15m = aggregate_5m_to_15m(candles)
        except Exception:
            candles_15m = []

    # 1. Component Analyses
    smc_data = analyze_smc(candles, current_price=current_price)
    fib_data = analyze_fibonacci(candles, current_price=current_price)
    liq_data = analyze_liquidity(candles, symbol=canon, asian_range=asian_range, current_price=current_price)
    ict_data = analyze_ict(candles, symbol=canon, now_et=now_et, asian_range=asian_range)
    regime_data = detect_market_regime(candles, symbol=canon, smc_data=smc_data)
    mtf_data = analyze_multi_timeframe(
        candles=candles,
        symbol=canon,
        live_price=current_price,
        base_interval=interval,
        candles_15m=candles_15m,
        htf_candles=htf_candles,
    )

    # 2. Bullish vs Bearish Confluence Scoring
    bullish_score = 0
    bearish_score = 0
    bullish_factors = []
    bearish_factors = []

    # Factor 0A: Higher Timeframe (15m HTF) Macro Trend & Structure
    htf_trend = "NEUTRAL"
    htf_bearish = False
    htf_bullish = False
    if candles_15m and len(candles_15m) >= 10:
        closes_15m = [c["close"] for c in candles_15m]
        ema9_15m_s = calculate_ema(closes_15m, 9) if len(closes_15m) >= 9 else []
        ema21_15m_s = calculate_ema(closes_15m, 21) if len(closes_15m) >= 21 else []
        ema50_15m_s = calculate_ema(closes_15m, 50) if len(closes_15m) >= 50 else []
        ema9_15m = ema9_15m_s[-1] if ema9_15m_s and ema9_15m_s[-1] is not None else None
        ema21_15m = ema21_15m_s[-1] if ema21_15m_s and ema21_15m_s[-1] is not None else None
        ema50_15m = ema50_15m_s[-1] if ema50_15m_s and ema50_15m_s[-1] is not None else None

        smc_15m = analyze_smc(candles_15m, current_price=current_price)
        trend_15m = smc_15m.get("trend", "NEUTRAL")

        if ema50_15m and current_price < ema50_15m:
            if (ema21_15m and current_price < ema21_15m < ema50_15m) or trend_15m == "BEARISH":
                htf_bearish = True
                htf_trend = "BEARISH"
                bearish_score += 25
                bearish_factors.append(f"15m HTF Macro Trend is BEARISH (Price {current_price:.2f} < 15m EMA-50 {ema50_15m:.2f})")
        elif ema50_15m and current_price > ema50_15m:
            if (ema21_15m and current_price > ema21_15m > ema50_15m) or trend_15m == "BULLISH":
                htf_bullish = True
                htf_trend = "BULLISH"
                bullish_score += 25
                bullish_factors.append(f"15m HTF Macro Trend is BULLISH (Price {current_price:.2f} > 15m EMA-50 {ema50_15m:.2f})")
        elif ema21_15m and current_price < ema21_15m:
            htf_bearish = True
            htf_trend = "BEARISH"
            bearish_score += 20
            bearish_factors.append(f"15m HTF Macro Trend is BEARISH (Price {current_price:.2f} < 15m EMA-21 {ema21_15m:.2f})")
        elif ema21_15m and current_price > ema21_15m:
            htf_bullish = True
            htf_trend = "BULLISH"
            bullish_score += 20
            bullish_factors.append(f"15m HTF Macro Trend is BULLISH (Price {current_price:.2f} > 15m EMA-21 {ema21_15m:.2f})")
        elif ema9_15m and current_price < ema9_15m:
            htf_bearish = True
            htf_trend = "BEARISH"
            bearish_score += 15
            bearish_factors.append(f"15m HTF Macro Bias is BEARISH (Price {current_price:.2f} < 15m EMA-9 {ema9_15m:.2f})")
        elif ema9_15m and current_price > ema9_15m:
            htf_bullish = True
            htf_trend = "BULLISH"
            bullish_score += 15
            bullish_factors.append(f"15m HTF Macro Bias is BULLISH (Price {current_price:.2f} > 15m EMA-9 {ema9_15m:.2f})")
        elif trend_15m == "BEARISH":
            htf_bearish = True
            htf_trend = "BEARISH"
            bearish_score += 15
            bearish_factors.append("15m HTF Market Structure is BEARISH (Lower Highs & Lower Lows)")
        elif trend_15m == "BULLISH":
            htf_bullish = True
            htf_trend = "BULLISH"
            bullish_score += 15
            bullish_factors.append("15m HTF Market Structure is BULLISH (Higher Highs & Higher Lows)")
    elif candles_15m and len(candles_15m) >= 3:
        closes_15m = [c["close"] for c in candles_15m]
        ema_len = min(len(closes_15m), 9)
        ema_short = calculate_ema(closes_15m, ema_len)
        if ema_short and ema_short[-1] is not None:
            if current_price < ema_short[-1]:
                htf_bearish = True
                htf_trend = "BEARISH"
                bearish_score += 15
                bearish_factors.append(f"15m HTF Macro Bias is BEARISH (Price {current_price:.2f} < 15m EMA-{ema_len} {ema_short[-1]:.2f})")
            elif current_price > ema_short[-1]:
                htf_bullish = True
                htf_trend = "BULLISH"
                bullish_score += 15
                bullish_factors.append(f"15m HTF Macro Bias is BULLISH (Price {current_price:.2f} > 15m EMA-{ema_len} {ema_short[-1]:.2f})")
    elif len(candles) >= 20:
        closes_5m = [c["close"] for c in candles]
        ema_gate = calculate_ema(closes_5m, 50) if len(closes_5m) >= 50 else calculate_ema(closes_5m, 21)
        if ema_gate and ema_gate[-1] is not None:
            if current_price < ema_gate[-1]:
                htf_bearish = True
                htf_trend = "BEARISH"
                bearish_score += 15
                bearish_factors.append(f"Macro Trend Bias is BEARISH (Price {current_price:.2f} < EMA {ema_gate[-1]:.2f})")
            elif current_price > ema_gate[-1]:
                htf_bullish = True
                htf_trend = "BULLISH"
                bullish_score += 15
                bullish_factors.append(f"Macro Trend Bias is BULLISH (Price {current_price:.2f} > EMA {ema_gate[-1]:.2f})")

    # Factor 0B: Trend & Exponential Moving Average (EMA) Momentum (9, 21, 50)
    closes = [c["close"] for c in candles]
    ema9_series = calculate_ema(closes, 9)
    ema21_series = calculate_ema(closes, 21)
    ema50_series = calculate_ema(closes, 50) if len(closes) >= 50 else []
    ema9 = ema9_series[-1] if ema9_series and ema9_series[-1] is not None else None
    ema21 = ema21_series[-1] if ema21_series and ema21_series[-1] is not None else None
    ema50 = ema50_series[-1] if ema50_series and ema50_series[-1] is not None else None

    is_bearish_momentum = False
    is_bullish_momentum = False
    if ema9 and ema21:
        if current_price < ema9 < ema21:
            is_bearish_momentum = True
            bearish_score += 20
            bearish_factors.append(f"Bearish Trend & Momentum: Price ({current_price:.2f}) < EMA-9 ({ema9:.2f}) < EMA-21 ({ema21:.2f})")
        elif current_price > ema9 > ema21:
            is_bullish_momentum = True
            bullish_score += 20
            bullish_factors.append(f"Bullish Trend & Momentum: Price ({current_price:.2f}) > EMA-9 ({ema9:.2f}) > EMA-21 ({ema21:.2f})")

    # EMA-50 Macro Trend Gate
    if ema50:
        if current_price < ema50:
            is_bearish_momentum = True
            bearish_score += 10
            bearish_factors.append(f"Below 50 EMA ({ema50:.2f}) - Bearish Bias")
        elif current_price > ema50:
            is_bullish_momentum = True
            bullish_score += 10
            bullish_factors.append(f"Above 50 EMA ({ema50:.2f}) - Bullish Bias")

    # Factor A: Market Structure (BOS / CHoCH)
    structure = smc_data.get("structure", {})
    trend = smc_data.get("trend", "NEUTRAL")
    latest_bos = structure.get("latest_bos")
    latest_choch = structure.get("latest_choch")

    if trend == "BULLISH":
        bullish_score += 15
        bullish_factors.append("Market Structure is Bullish (Higher Highs & Higher Lows)")
    elif trend == "BEARISH":
        bearish_score += 15
        bearish_factors.append("Market Structure is Bearish (Lower Highs & Lower Lows)")

    if latest_choch:
        if latest_choch["direction"] == "BULLISH":
            bullish_score += 15
            bullish_factors.append(f"Bullish Change of Character (CHoCH) at {latest_choch['price']}")
        elif latest_choch["direction"] == "BEARISH":
            bearish_score += 15
            bearish_factors.append(f"Bearish Change of Character (CHoCH) at {latest_choch['price']}")
    elif latest_bos:
        if latest_bos["direction"] == "BULLISH":
            bullish_score += 10
            bullish_factors.append(f"Bullish Break of Structure (BOS) at {latest_bos['price']}")
        elif latest_bos["direction"] == "BEARISH":
            bearish_score += 10
            bearish_factors.append(f"Bearish Break of Structure (BOS) at {latest_bos['price']}")

    # Factor B: Order Block (Demand / Supply)
    ob_data = smc_data.get("order_blocks", {})
    inside_ob = ob_data.get("inside_order_block")
    nearest_demand = ob_data.get("nearest_demand")
    nearest_supply = ob_data.get("nearest_supply")

    if inside_ob:
        if inside_ob["type"] == "BULLISH_OB":
            bullish_score += 20
            bullish_factors.append(f"Price currently mitigating Bullish Order Block ({inside_ob['bottom']} - {inside_ob['top']})")
        elif inside_ob["type"] == "BEARISH_OB":
            bearish_score += 20
            bearish_factors.append(f"Price currently mitigating Bearish Order Block ({inside_ob['bottom']} - {inside_ob['top']})")
    else:
        # Check proximity to nearest demand/supply (within scaled institutional buffer)
        ob_prox_pips = min(150.0, max(80.0, current_price * 0.0012)) if "BTC" in canon else 5.0
        if nearest_demand and to_pips(canon, abs(current_price - nearest_demand["top"])) <= ob_prox_pips:
            bullish_score += 12
            bullish_factors.append(f"Price near active Bullish Demand OB at {nearest_demand['top']}")
        if nearest_supply and to_pips(canon, abs(current_price - nearest_supply["bottom"])) <= ob_prox_pips:
            bearish_score += 12
            bearish_factors.append(f"Price near active Bearish Supply OB at {nearest_supply['bottom']}")

    # Factor C: Fair Value Gap (FVG)
    fvg_data = smc_data.get("fvgs", {})
    inside_fvg = fvg_data.get("inside_fvg")
    if inside_fvg:
        if inside_fvg["type"] == "BULLISH_FVG":
            bullish_score += 15
            bullish_factors.append(f"Price filling Bullish FVG ({inside_fvg['bottom']} - {inside_fvg['top']})")
        elif inside_fvg["type"] == "BEARISH_FVG":
            bearish_score += 15
            bearish_factors.append(f"Price filling Bearish FVG ({inside_fvg['bottom']} - {inside_fvg['top']})")

    # Factor D: Fibonacci OTE & Dealing Range (Premium vs Discount)
    zone = fib_data.get("zone", "EQUILIBRIUM")
    in_ote = fib_data.get("in_ote_zone", False)
    sweet_spot = fib_data.get("ote_sweet_spot")

    if zone == "DISCOUNT":
        if not htf_bearish and (not is_bearish_momentum or (latest_choch and latest_choch.get("direction") == "BULLISH")):
            bullish_score += 10
            bullish_factors.append(f"Price in Discount Zone (< Equilibrium {fib_data.get('equilibrium')}) - Favorable for Longs")
    elif zone == "PREMIUM":
        if not htf_bullish and (not is_bullish_momentum or (latest_choch and latest_choch.get("direction") == "BEARISH")):
            bearish_score += 10
            bearish_factors.append(f"Price in Premium Zone (> Equilibrium {fib_data.get('equilibrium')}) - Favorable for Shorts")

    if in_ote:
        if zone == "DISCOUNT" and not htf_bearish and not is_bearish_momentum:
            bullish_score += 15
            bullish_factors.append(f"In ICT Optimal Trade Entry (OTE) 61.8% - 78.6% Golden Pocket (Sweet spot: {sweet_spot})")
        elif zone == "PREMIUM" and not htf_bullish and not is_bullish_momentum:
            bearish_score += 15
            bearish_factors.append(f"In ICT Optimal Trade Entry (OTE) 61.8% - 78.6% Golden Pocket (Sweet spot: {sweet_spot})")

    # Factor E: Liquidity Sweeps & Stop-Loss Hunt (Turtle Soup)
    sweeps = liq_data.get("sweeps", {})
    if sweeps.get("has_bullish_sweep"):
        latest_sw = sweeps.get("latest_sweep", {})
        sw_idx = latest_sw.get("candle_index", 0)
        c_last = candles[-1]
        # In a real institutional SSL sweep, price must wick below and close firmly back ABOVE the level
        if sw_idx >= len(candles) - 3 and c_last["close"] > latest_sw.get("level_price", 0):
            bullish_score += 25
            desc = latest_sw.get("description", "Sell-Side Liquidity Swept (Stop Hunt)")
            bullish_factors.append(f"[LIQUIDITY HUNT] {desc}")

    if sweeps.get("has_bearish_sweep"):
        latest_sw = sweeps.get("latest_sweep", {})
        sw_idx = latest_sw.get("candle_index", 0)
        c_last = candles[-1]
        # In a real institutional BSL sweep, price must wick above and close firmly back BELOW the level
        if sw_idx >= len(candles) - 3 and c_last["close"] < latest_sw.get("level_price", 0):
            bearish_score += 25
            desc = latest_sw.get("description", "Buy-Side Liquidity Swept (Stop Hunt)")
            bearish_factors.append(f"[LIQUIDITY HUNT] {desc}")

    # Factor E2: Liquidity Heatmap (BSL/SSL Stop Cluster Magnets - Informational Context)
    heatmap = liq_data.get("heatmap", {})
    if heatmap.get("status") == "OK":
        magnet_bias = heatmap.get("magnet_bias", "BALANCED")
        hottest_bsl = heatmap.get("hottest_bsl")
        hottest_ssl = heatmap.get("hottest_ssl")
        if magnet_bias == "BULLISH_MAGNET" and hottest_bsl:
            bullish_factors.append(
                f"[LIQUIDITY HEATMAP] Strong BSL Magnet Cluster at {hottest_bsl['mid_price']} (Heat: {hottest_bsl['intensity']}%)"
            )
        elif magnet_bias == "BEARISH_MAGNET" and hottest_ssl:
            bearish_factors.append(
                f"[LIQUIDITY HEATMAP] Strong SSL Magnet Cluster at {hottest_ssl['mid_price']} (Heat: {hottest_ssl['intensity']}%)"
            )

    # Factor F: ICT Session & Killzones
    kz_data = ict_data.get("killzones", {})
    if kz_data.get("is_killzone_active"):
        active_names = ", ".join(k["name"] for k in kz_data.get("active_killzones", []))
        bullish_score += 10
        bearish_score += 10
        kz_note = f"[KILLZONE ACTIVE] {active_names}"
        bullish_factors.append(kz_note)
        bearish_factors.append(kz_note)

    if kz_data.get("is_silver_bullet_active"):
        sb_names = ", ".join(k["name"] for k in kz_data.get("active_silver_bullets", []))
        bullish_score += 10
        bearish_score += 10
        sb_note = f"[SILVER BULLET] {sb_names}"
        bullish_factors.append(sb_note)
        bearish_factors.append(sb_note)

    judas = ict_data.get("judas_swing", {})
    if judas.get("detected"):
        if judas["bias"] == "LONG":
            bullish_score += 20
            bullish_factors.append(f"[JUDAS SWING] {judas['description']}")
        elif judas["bias"] == "SHORT":
            bearish_score += 20
            bearish_factors.append(f"[JUDAS SWING] {judas['description']}")

    # Factor G: RSI Hidden & Regular Divergence (Trend Continuation & Exhaustion)
    div_data = detect_divergence(candles)
    if div_data.get("detected"):
        div_bias = div_data.get("bias", "NEUTRAL")
        div_desc = div_data.get("description", "")
        div_boost = div_data.get("grade_boost", 0)

        if div_bias == "BUY":
            bullish_score += div_boost
            bullish_factors.append(f"[RSI DIVERGENCE] {div_desc}")
        elif div_bias == "SELL":
            bearish_score += div_boost
            bearish_factors.append(f"[RSI DIVERGENCE] {div_desc}")

    # 2.5 Entry Zone Verification
    # Identify valid institutional entry zones from SMC, ICT, Fibonacci, and Liquidity
    bullish_entry_zones = []
    bearish_entry_zones = []

    # A. Order Block Entry Zones (Demand / Supply)
    if inside_ob:
        if inside_ob.get("type") == "BULLISH_OB":
            bullish_entry_zones.append(f"Bullish Order Block ({inside_ob['bottom']} - {inside_ob['top']})")
        elif inside_ob.get("type") == "BEARISH_OB":
            bearish_entry_zones.append(f"Bearish Order Block ({inside_ob['bottom']} - {inside_ob['top']})")
    else:
        # Inside Demand / Supply zone boundary (Strict Entry Zone without fuzzy external jitter)
        if nearest_demand and nearest_demand["bottom"] <= current_price <= nearest_demand["top"]:
            bullish_entry_zones.append(f"Bullish Demand Zone ({nearest_demand['bottom']} - {nearest_demand['top']})")
        if nearest_supply and nearest_supply["bottom"] <= current_price <= nearest_supply["top"]:
            bearish_entry_zones.append(f"Bearish Supply Zone ({nearest_supply['bottom']} - {nearest_supply['top']})")

    # Proximity & Mitigation to Active Order Block (Tapping outer boundary within institutional buffer)
    ob_mitigation_buf = max(80.0, current_price * 0.0012) if "BTC" in canon else max(pip_size * 5, from_pips(canon, 6.0))
    if nearest_demand and abs(current_price - nearest_demand["top"]) <= ob_mitigation_buf:
        bullish_entry_zones.append(f"Bullish Demand Mitigation Zone ({nearest_demand['bottom']:.{decimals}f} - {nearest_demand['top']:.{decimals}f})")
    if nearest_supply and abs(current_price - nearest_supply["bottom"]) <= ob_mitigation_buf:
        bearish_entry_zones.append(f"Bearish Supply Mitigation Zone ({nearest_supply['bottom']:.{decimals}f} - {nearest_supply['top']:.{decimals}f})")

    # B. Fair Value Gap (FVG) Entry Zones
    if inside_fvg:
        if inside_fvg.get("type") == "BULLISH_FVG":
            bullish_entry_zones.append(f"Bullish FVG Zone ({inside_fvg['bottom']} - {inside_fvg['top']})")
        elif inside_fvg.get("type") == "BEARISH_FVG":
            bearish_entry_zones.append(f"Bearish FVG Zone ({inside_fvg['bottom']} - {inside_fvg['top']})")

    # C. Fibonacci Optimal Trade Entry (OTE 61.8% - 78.6% Golden Pocket)
    if in_ote:
        ote_top = fib_data.get("ote_zone", {}).get("top", 0)
        ote_bot = fib_data.get("ote_zone", {}).get("bottom", 0)
        ote_range_str = f"({min(ote_top, ote_bot):.{decimals}f} - {max(ote_top, ote_bot):.{decimals}f})"
        if zone == "DISCOUNT":
            bullish_entry_zones.append(f"Fibonacci Discount OTE Zone {ote_range_str}")
        elif zone == "PREMIUM":
            bearish_entry_zones.append(f"Fibonacci Premium OTE Zone {ote_range_str}")

    # D. Liquidity Sweep & Stop-Loss Hunt (Turtle Soup Reversal Zone on latest/recent candle)
    recent_sweeps = liq_data.get("sweeps", {}).get("recent_sweeps", [])
    sweep_entry_buffer = max(120.0, current_price * 0.0018) if "BTC" in canon else max(pip_size * 12, from_pips(canon, 15.0))
    recent_ssl = [s for s in recent_sweeps if s.get("sentiment") == "BULLISH" and s.get("candle_index", 0) >= len(candles) - 3]
    if recent_ssl and abs(current_price - recent_ssl[-1]["level_price"]) <= sweep_entry_buffer:
        bullish_entry_zones.append(f"Turtle Soup SSL Sweep Zone at {recent_ssl[-1]['level_price']:.{decimals}f}")

    recent_bsl = [s for s in recent_sweeps if s.get("sentiment") == "BEARISH" and s.get("candle_index", 0) >= len(candles) - 3]
    if recent_bsl and abs(current_price - recent_bsl[-1]["level_price"]) <= sweep_entry_buffer:
        bearish_entry_zones.append(f"Turtle Soup BSL Sweep Zone at {recent_bsl[-1]['level_price']:.{decimals}f}")

    # E. Market Structure Breakout Retest (BOS / CHoCH) & Trend Continuation Zone
    # Require pullback after BOS (min 2 bars on real history to stop Bar-0 spike chasing)
    choch_bars_ago = (len(candles) - 1 - latest_choch.get("broken_at_index", 0)) if latest_choch else 999
    bos_bars_ago = (len(candles) - 1 - latest_bos.get("broken_at_index", 0)) if latest_bos else 999
    bos_retest_buf = max(100.0, current_price * 0.0015) if "BTC" in canon else max(pip_size * 10, from_pips(canon, 12.0))
    min_bos_age = 2 if len(candles) >= 50 else 0

    if latest_bos and min_bos_age <= bos_bars_ago <= 8:
        if latest_bos.get("direction") == "BULLISH" and abs(current_price - latest_bos["price"]) <= bos_retest_buf:
            bullish_entry_zones.append(f"Bullish BOS Retest & Continuation Zone at {latest_bos['price']:.{decimals}f}")
        elif latest_bos.get("direction") == "BEARISH" and abs(current_price - latest_bos["price"]) <= bos_retest_buf:
            bearish_entry_zones.append(f"Bearish BOS Retest & Continuation Zone at {latest_bos['price']:.{decimals}f}")
    elif latest_choch and min_bos_age <= choch_bars_ago <= 8:
        if latest_choch.get("direction") == "BULLISH" and abs(current_price - latest_choch["price"]) <= bos_retest_buf:
            bullish_entry_zones.append(f"Bullish CHoCH Retest & Reversal Zone at {latest_choch['price']:.{decimals}f}")
        elif latest_choch.get("direction") == "BEARISH" and abs(current_price - latest_choch["price"]) <= bos_retest_buf:
            bearish_entry_zones.append(f"Bearish CHoCH Retest & Reversal Zone at {latest_choch['price']:.{decimals}f}")

    # F. Dynamic Institutional Trend Support / EMA-9/21 Value Area (Must not buy in Premium or sell in Discount)
    ema_val_buf = max(50.0, current_price * 0.0008) if "BTC" in canon else max(pip_size * 6, from_pips(canon, 8.0))
    if is_bullish_momentum and ema9 and ema21 and zone != "PREMIUM":
        if current_price >= ema21 and abs(current_price - ema9) <= ema_val_buf:
            bullish_entry_zones.append(f"Dynamic Institutional EMA-9/21 Support Zone ({ema9:.{decimals}f})")
    elif is_bearish_momentum and ema9 and ema21 and zone != "DISCOUNT":
        if current_price <= ema21 and abs(current_price - ema9) <= ema_val_buf:
            bearish_entry_zones.append(f"Dynamic Institutional EMA-9/21 Resistance Zone ({ema9:.{decimals}f})")

    # Preserve physical candidate zones for centralized snapshot validation before vetoes filter actionable entries
    raw_bullish_zones = list(bullish_entry_zones)
    raw_bearish_zones = list(bearish_entry_zones)
    bull_blockers: List[str] = []
    bear_blockers: List[str] = []
    shared_blockers: List[str] = []

    # Hard Trend Filter & Veto check:
    # 1. HARD HTF MACRO TREND VETO:
    # Prohibit blind counter-trend entries when 15m HTF Trend is opposing, UNLESS a verified
    # Institutional Displacement Reversal forms (displacement CHoCH or displaced liquidity sweep + reclaim).
    c_last = candles[-1] if candles else {}
    c_rng = max(0.0001, c_last.get("high", 0) - c_last.get("low", 0))
    u_wick = c_last.get("high", 0) - max(c_last.get("open", 0), c_last.get("close", 0))
    l_wick = min(c_last.get("open", 0), c_last.get("close", 0)) - c_last.get("low", 0)

    has_bullish_reversal = bool(
        (latest_choch and latest_choch.get("direction") == "BULLISH" and choch_bars_ago <= 6 and (u_wick / c_rng) < 0.35 and latest_choch.get("has_displacement", True)) or
        (recent_ssl and recent_ssl[-1].get("displacement_confirmed", True) and (l_wick / c_rng) >= 0.40 and c_last.get("close", 0) > c_last.get("open", 0))
    )

    if htf_bearish and not has_bullish_reversal:
        bullish_entry_zones = []
        bullish_score = min(bullish_score, 25)
        msg = "[HTF TREND VETO] BUY prohibited: 15m HTF Macro Trend is BEARISH (15m EMA-21 < EMA-50). Never buy into macro selloffs."
        bullish_factors.append(msg)
        bull_blockers.append(msg)

    has_bearish_reversal = bool(
        (latest_choch and latest_choch.get("direction") == "BEARISH" and choch_bars_ago <= 6 and (l_wick / c_rng) < 0.35 and latest_choch.get("has_displacement", True)) or
        (recent_bsl and recent_bsl[-1].get("displacement_confirmed", True) and (u_wick / c_rng) >= 0.40 and c_last.get("close", 0) < c_last.get("open", 0))
    )

    if htf_bullish and not has_bearish_reversal:
        bearish_entry_zones = []
        bearish_score = min(bearish_score, 25)
        msg = "[HTF TREND VETO] SELL prohibited: 15m HTF Macro Trend is BULLISH (15m EMA-21 > EMA-50). Never short into macro rallies."
        bearish_factors.append(msg)
        bear_blockers.append(msg)

    # 2. Local 5m Trend & Momentum Veto:
    has_bullish_choch = bool(
        latest_choch and latest_choch.get("direction") == "BULLISH" and choch_bars_ago <= 8 and (u_wick / c_rng) < 0.40
    )
    if (is_bearish_momentum or trend == "BEARISH") and not has_bullish_choch:
        bullish_entry_zones = []
        bullish_score = min(bullish_score, 30)
        msg = "[TREND VETO] Counter-trend BUY prohibited: Bearish momentum/structure active without confirmed displacement Bullish CHoCH"
        bullish_factors.append(msg)
        bull_blockers.append(msg)

    has_bearish_choch = bool(
        latest_choch and latest_choch.get("direction") == "BEARISH" and choch_bars_ago <= 8 and (l_wick / c_rng) < 0.40
    )
    if (is_bullish_momentum or trend == "BULLISH") and not has_bearish_choch:
        bearish_entry_zones = []
        bearish_score = min(bearish_score, 30)
        msg = "[TREND VETO] Counter-trend SELL prohibited: Bullish momentum/structure active without confirmed displacement Bearish CHoCH"
        bearish_factors.append(msg)
        bear_blockers.append(msg)

    # 3. Liquidity Trap & Judas Swing Guard:
    has_bsl_dump = bool(recent_bsl and (c_last.get("close", 0) < c_last.get("open", 0) or (u_wick / c_rng) >= 0.35))
    if has_bsl_dump or (c_last.get("close", 0) > c_last.get("open", 0) and (u_wick / c_rng) >= 0.40):
        bullish_entry_zones = []
        bullish_score = min(bullish_score, 30)
        msg = "[LIQUIDITY TRAP GUARD] BUY blocked: Buy-Side Liquidity swept / Heavy upper rejection wick. Risk of institutional dump."
        bullish_factors.append(msg)
        bull_blockers.append(msg)

    has_ssl_pump = bool(recent_ssl and (c_last.get("close", 0) > c_last.get("open", 0) or (l_wick / c_rng) >= 0.35))
    if has_ssl_pump or (c_last.get("close", 0) < c_last.get("open", 0) and (l_wick / c_rng) >= 0.40):
        bearish_entry_zones = []
        bearish_score = min(bearish_score, 30)
        msg = "[LIQUIDITY TRAP GUARD] SELL blocked: Sell-Side Liquidity swept / Heavy lower rejection wick. Risk of institutional rally."
        bearish_factors.append(msg)
        bear_blockers.append(msg)

    # 3b. Sweep-Alone Guard: Liquidity Sweep alone must never auto-generate BUY or SELL without structure/displacement
    if bullish_entry_zones and all("Sweep Zone" in z for z in bullish_entry_zones):
        sw_bull_ok = bool(
            (latest_choch and latest_choch.get("direction") == "BULLISH")
            or (latest_bos and latest_bos.get("direction") == "BULLISH")
            or (recent_ssl and recent_ssl[-1].get("displacement_confirmed", False) and is_bullish_momentum)
        )
        if not sw_bull_ok:
            bullish_entry_zones = []
            msg = "[SWEEP GUARD] Liquidity sweep alone cannot generate BUY without market structure or displacement confirmation."
            bullish_factors.append(msg)
            bull_blockers.append(msg)
    if bearish_entry_zones and all("Sweep Zone" in z for z in bearish_entry_zones):
        sw_bear_ok = bool(
            (latest_choch and latest_choch.get("direction") == "BEARISH")
            or (latest_bos and latest_bos.get("direction") == "BEARISH")
            or (recent_bsl and recent_bsl[-1].get("displacement_confirmed", False) and is_bearish_momentum)
        )
        if not sw_bear_ok:
            bearish_entry_zones = []
            msg = "[SWEEP GUARD] Liquidity sweep alone cannot generate SELL without market structure or displacement confirmation."
            bearish_factors.append(msg)
            bear_blockers.append(msg)

    # Opposing Order Block Clearance (Room-to-Run Protection):
    ob_collision_buffer = max(pip_size * 4, min_risk_dist * 0.25)
    if nearest_supply and nearest_supply["bottom"] > current_price:
        dist_to_supply = nearest_supply["bottom"] - current_price
        if dist_to_supply < ob_collision_buffer:
            bullish_entry_zones = []
            bullish_score = min(bullish_score, 40)
            msg = f"[OB OBSTACLE] BUY blocked: Supply OB at {nearest_supply['bottom']} blocks immediate path"
            bullish_factors.append(msg)
            bull_blockers.append(msg)

    if nearest_demand and nearest_demand["top"] < current_price:
        dist_to_demand = current_price - nearest_demand["top"]
        if dist_to_demand < ob_collision_buffer:
            bearish_entry_zones = []
            bearish_score = min(bearish_score, 40)
            msg = f"[OB OBSTACLE] SELL blocked: Demand OB at {nearest_demand['top']} blocks immediate path"
            bearish_factors.append(msg)
            bear_blockers.append(msg)

    # Candlestick Rejection & Quality Verification:
    c_open = c_last.get("open", 0.0)
    c_close = c_last.get("close", 0.0)
    if avg_bar_range > 0 and c_rng > (avg_bar_range * 2.2):
        if c_close < c_open and (c_open - c_close) > (c_rng * 0.90):
            bullish_entry_zones = []
            msg = "[SPIKE GUARD] Waiting for high-velocity downward spike candle to exhaust"
            bullish_factors.append(msg)
            bull_blockers.append(msg)
        if c_close > c_open and (c_close - c_open) > (c_rng * 0.90):
            bearish_entry_zones = []
            msg = "[SPIKE GUARD] Waiting for high-velocity upward spike candle to exhaust"
            bearish_factors.append(msg)
            bear_blockers.append(msg)

    bullish_candle_closed_ok = not (c_close < c_open and (c_open - c_close) >= (c_rng * 0.45) and (l_wick / c_rng) < 0.35)
    bearish_candle_closed_ok = not (c_close > c_open and (c_close - c_open) >= (c_rng * 0.45) and (u_wick / c_rng) < 0.35)
    if not bullish_candle_closed_ok:
        bullish_entry_zones = []
        bullish_score = min(bullish_score, 35)
        msg = "[CANDLE GUARD] BUY blocked: Current candle printed a heavy bearish body. Waiting for bullish price rejection."
        bullish_factors.append(msg)
        bull_blockers.append(msg)

    if not bearish_candle_closed_ok:
        bearish_entry_zones = []
        bearish_score = min(bearish_score, 35)
        msg = "[CANDLE GUARD] SELL blocked: Current candle printed a heavy bullish body. Waiting for bearish price rejection."
        bearish_factors.append(msg)
        bear_blockers.append(msg)

    # Spread Guardrail calibrated cleanly by instrument optimization profile
    is_gold = "XAU" in canon
    is_btc = "BTC" in canon
    max_spread_pips = float(profile.get("max_spread_pips", 4.5))
    if live_spread_pips > max_spread_pips:
        bullish_entry_zones = []
        bearish_entry_zones = []
        bullish_score = min(bullish_score, 40)
        bearish_score = min(bearish_score, 40)
        spread_block_msg = (
            f"[SPREAD GUARD] Signal generation blocked: Live spread ({live_spread_pips:.1f} pips) "
            f"exceeds {profile['profile_name']} threshold ({max_spread_pips:.1f} pips)"
        )
        bullish_factors.append(spread_block_msg)
        bearish_factors.append(spread_block_msg)
        shared_blockers.append(spread_block_msg)

    # Abnormal Extreme Volatility Guard
    if regime_data.get("is_abnormal_volatility"):
        bullish_entry_zones = []
        bearish_entry_zones = []
        bullish_score = min(bullish_score, 35)
        bearish_score = min(bearish_score, 35)
        vol_msg = (
            f"[VOLATILITY GUARD] Signal engine paused: Extreme abnormal volatility detected "
            f"(ATR {regime_data.get('atr_baseline_ratio')}x baseline)."
        )
        bullish_factors.append(vol_msg)
        bearish_factors.append(vol_msg)
        shared_blockers.append(vol_msg)

    # Multi-Timeframe Higher Timeframe (D1/H4) Conflict Guard when long history exists
    if len(candles) >= 60:
        mtf_htf = mtf_data.get("htf_bias", "NEUTRAL")
        if mtf_htf == "BEARISH" and not has_bullish_reversal and bullish_entry_zones:
            bullish_entry_zones = []
            bullish_score = min(bullish_score, 35)
            msg = "[MTF HTF GUARD] BUY blocked: Higher Timeframe (D1/H4) structure is BEARISH."
            bullish_factors.append(msg)
            bull_blockers.append(msg)
        elif mtf_htf == "BULLISH" and not has_bearish_reversal and bearish_entry_zones:
            bearish_entry_zones = []
            bearish_score = min(bearish_score, 35)
            msg = "[MTF HTF GUARD] SELL blocked: Higher Timeframe (D1/H4) structure is BULLISH."
            bearish_factors.append(msg)
            bear_blockers.append(msg)

    # Dual Strategy Engine & Early Entry Context (available across all bar lengths >= 15)
    entry_mode_clean = (entry_mode or "confirmed").strip().lower()
    dual_ctx = compute_dual_strategy_context(
        symbol=canon,
        candles=candles,
        current_price=current_price,
        atr=avg_bar_range,
        div_data=div_data,
        profile=profile,
    )

    # Multi-scale 15m/5m signal evaluation (n >= 50 uses Dual Strategy Pathways + Instrument Profiles)
    use_precision_engine = len(candles) >= 50
    selected_zone_anchor = None
    spread_or_vol_blocked = bool(
        regime_data.get("is_abnormal_volatility")
        or (live_spread_pips > max_spread_pips)
    )

    liq_for_weighted = liq_data
    precision_signal_side = "NEUTRAL"
    precision_zone = None
    precision_score = 0
    precision_factors: List[str] = []
    precision_rej_reasons: List[str] = []
    selected_strategy_type = "NONE"

    if use_precision_engine:
        from .smc import find_swings
        from .liquidity import compute_session_and_daily_levels, compute_liquidity_heatmap

        n_c = len(candles)
        atr_pips = to_pips(canon, avg_bar_range)
        r_win60 = candles[-min(n_c, 60):]
        r_high60 = max(c["high"] for c in r_win60)
        r_low60 = min(c["low"] for c in r_win60)
        span60 = r_high60 - r_low60
        range_pos60 = (current_price - r_low60) / max(1e-6, span60)
        prime_s, prime_e = profile.get("prime_hours_utc", [7, 21])
        asian_s, asian_e = profile.get("asian_active_hours_utc", [3, 7])
        deadzone_hrs = set(profile.get("deadzone_hours_utc", []))
        in_deadzone_hr = now_utc.hour in deadzone_hrs
        in_prime_hours = (prime_s <= now_utc.hour < prime_e) if prime_s < prime_e else (now_utc.hour >= prime_s or now_utc.hour < prime_e)
        in_asian_active = (asian_s <= now_utc.hour < asian_e) if asian_s < asian_e else (now_utc.hour >= asian_s or now_utc.hour < asian_e)
        reg_cat_early = str(regime_data.get("regime_category") or "TRENDING")
        sess_active_ok = bool(
            ("24_7" in str(profile.get("session_mode", "")) or profile["profile_name"] in ("BTCUSD", "CRYPTO_OTHER"))
            or (
                not in_deadzone_hr
                and (
                    in_prime_hours
                    or (in_asian_active and atr_pips >= float(profile.get("asian_active_min_atr_pips", 2.0)))
                    or (reg_cat_early in ("TRENDING", "BREAKOUT") and atr_pips >= float(profile.get("min_atr_pips", 1.5)) * 1.35)
                )
            )
            or (atr_pips >= float(profile.get("deadzone_expansion_atr_pips", 20.0)))
        )

        market_quality_ok = True
        if spread_or_vol_blocked:
            market_quality_ok = False
        if atr_pips < float(profile.get("min_atr_pips", 1.5)):
            market_quality_ok = False
            precision_rej_reasons.append(
                f"[VOLATILITY GUARD] {profile['profile_name']} ATR ({atr_pips:.1f}p) below minimum ({profile['min_atr_pips']:.1f}p)."
            )
        comp_floor = min(
            avg_bar_range * float(profile.get("range_compression_atr_mult", 2.4)),
            min_risk_dist * 0.85,
        )
        if span60 < comp_floor:
            market_quality_ok = False
            precision_rej_reasons.append("[RANGE COMPRESSION GUARD] Trailing dealing range compressed below ATR expansion floor.")
        if not sess_active_ok:
            market_quality_ok = False
            precision_rej_reasons.append("[SESSION GUARD] Outside active liquidity window without expansion momentum.")
        if regime_data.get("atr_baseline_ratio", 1.0) <= 0.32:
            market_quality_ok = False
            precision_rej_reasons.append(f"[VOLATILITY GUARD] Liquidity compressed ({regime_data.get('atr_baseline_ratio')}x baseline ATR).")

        # Hybrid Fractal Sweeps (3-bar swings + >=6-bar 2-bar wings + PDH/PDL + Prior Session pools)
        swings3 = find_swings(candles, lookback=3)
        swings2 = find_swings(candles, lookback=2)
        daily_lvls = compute_session_and_daily_levels(candles)
        sig_bsl_lvls = [s["price"] for s in swings3 if s["type"] == "HIGH" and s["index"] < n_c - 3]
        sig_ssl_lvls = [s["price"] for s in swings3 if s["type"] == "LOW" and s["index"] < n_c - 3]
        for s in swings2:
            if s["index"] <= n_c - 6:
                if s["type"] == "HIGH":
                    sig_bsl_lvls.append(s["price"])
                elif s["type"] == "LOW":
                    sig_ssl_lvls.append(s["price"])
        for kh in ("pdh", "prev_session_high"):
            if daily_lvls.get(kh):
                sig_bsl_lvls.append(daily_lvls[kh])
        for kl in ("pdl", "prev_session_low"):
            if daily_lvls.get(kl):
                sig_ssl_lvls.append(daily_lvls[kl])

        min_sw_pips = float(profile.get("min_sweep_pips", 1.5))
        sig_ssl_sweep = None
        sig_bsl_sweep = None
        c_prev_p = candles[-2]
        for idx_off, bar_check in ((n_c - 1, c_last), (n_c - 2, c_prev_p)):
            bh, bl, bo, bc = bar_check["high"], bar_check["low"], bar_check["open"], bar_check["close"]
            brng = max(1e-6, bh - bl)
            for lvl in sig_ssl_lvls:
                if bl < lvl and current_price > lvl and to_pips(canon, lvl - bl) >= min_sw_pips:
                    if ((min(bo, bc) - bl) / brng >= 0.25) or (bc > bo and current_price > bo):
                        if sig_ssl_sweep is None or bl < sig_ssl_sweep["low_wick"]:
                            sig_ssl_sweep = {"level_price": lvl, "low_wick": bl, "candle_index": idx_off, "reclaim_confirmed": True, "type": "BULLISH_SSL_SWEEP"}
            for lvl in sig_bsl_lvls:
                if bh > lvl and current_price < lvl and to_pips(canon, bh - lvl) >= min_sw_pips:
                    if ((bh - max(bo, bc)) / brng >= 0.25) or (bc < bo and current_price < bo):
                        if sig_bsl_sweep is None or bh > sig_bsl_sweep["high_wick"]:
                            sig_bsl_sweep = {"level_price": lvl, "high_wick": bh, "candle_index": idx_off, "reclaim_confirmed": True, "type": "BEARISH_BSL_SWEEP"}

        bsl_pool = max(c["high"] for c in candles[-30:])
        ssl_pool = min(c["low"] for c in candles[-30:])
        hm_sig = (liq_data.get("heatmap") or compute_liquidity_heatmap(candles, canon, current_price=current_price, daily_levels=daily_lvls))
        liq_for_weighted = {
            "status": "OK",
            "current_price": current_price,
            "bsl_target": round(bsl_pool, 5),
            "ssl_target": round(ssl_pool, 5),
            "daily_and_session_levels": daily_lvls,
            "sweeps": {
                "has_bullish_sweep": bool(sig_ssl_sweep and not sig_bsl_sweep),
                "has_bearish_sweep": bool(sig_bsl_sweep and not sig_ssl_sweep),
                "latest_sweep": sig_ssl_sweep or sig_bsl_sweep,
                "recent_sweeps": [x for x in (sig_ssl_sweep, sig_bsl_sweep) if x],
            },
            "heatmap": hm_sig,
        }

        weighted_eval = evaluate_weighted_strategies(
            symbol=canon,
            current_price=current_price,
            atr=avg_bar_range,
            decimals=decimals,
            timestamp_utc=now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
            smc_data=smc_data,
            fib_data=fib_data,
            liq_data=liq_for_weighted,
            ict_data=ict_data,
            div_data=div_data,
            mtf_data=mtf_data,
            regime_data=regime_data,
            weights=strategy_weights,
        )

        # 15m + 5m Fast Momentum Hierarchy (with fallback if 15m history < 50 bars)
        strong_15m_up = strong_15m_down = False
        mod_15m_up = mod_15m_down = False
        fast_15m_up = fast_15m_down = False
        has_htf_ema_depth = False
        if candles_15m and len(candles_15m) >= 21:
            c15 = [c["close"] for c in candles_15m]
            e9_15_s = calculate_ema(c15, 9)
            e21_15_s = calculate_ema(c15, 21)
            e9_15 = e9_15_s[-1]
            e21_15 = e21_15_s[-1]
            e50_15 = calculate_ema(c15, 50)[-1] if len(c15) >= 50 else None
            if e9_15 is not None and e21_15 is not None:
                fast_15m_up = e9_15 > e21_15
                fast_15m_down = e9_15 < e21_15
                if e50_15 is not None:
                    has_htf_ema_depth = True
                    sep15 = e21_15 - e50_15
                    if sep15 >= avg_bar_range * 1.25 and current_price > e50_15:
                        strong_15m_up = True
                    elif -sep15 >= avg_bar_range * 1.25 and current_price < e50_15:
                        strong_15m_down = True
                    early_shift_up = bool(fast_15m_up and ema9 and ema21 and ema50 and (ema9 > ema21 > ema50) and current_price > e21_15 and sep15 >= -avg_bar_range * 0.45)
                    early_shift_down = bool(fast_15m_down and ema9 and ema21 and ema50 and (ema9 < ema21 < ema50) and current_price < e21_15 and -sep15 >= -avg_bar_range * 0.45)
                    if ((sep15 >= avg_bar_range * 0.40 or (fast_15m_up and e9_15 > e50_15 and (e9_15 - e21_15) >= avg_bar_range * 0.35)) and current_price > e50_15) or early_shift_up:
                        mod_15m_up = True
                    elif ((-sep15 >= avg_bar_range * 0.40 or (fast_15m_down and e9_15 < e50_15 and (e21_15 - e9_15) >= avg_bar_range * 0.35)) and current_price < e50_15) or early_shift_down:
                        mod_15m_down = True
                elif ema50 is not None:
                    has_htf_ema_depth = True
                    sep921 = e9_15 - e21_15
                    if sep921 >= avg_bar_range * 0.65 and current_price > e21_15 and current_price > ema50:
                        strong_15m_up = True
                        mod_15m_up = True
                    elif -sep921 >= avg_bar_range * 0.65 and current_price < e21_15 and current_price < ema50:
                        strong_15m_down = True
                        mod_15m_down = True
                    elif sep921 > 0 and current_price > e21_15:
                        mod_15m_up = True
                    elif sep921 < 0 and current_price < e21_15:
                        mod_15m_down = True

        macro_5m_not_rolled_bull = (ema9 is not None and ema50 is not None and ema9 >= ema50 - avg_bar_range * 0.15)
        macro_5m_not_rolled_bear = (ema9 is not None and ema50 is not None and ema9 <= ema50 + avg_bar_range * 0.15)
        full_5m_up = bool(ema9 and ema21 and ema50 and ema9 > ema21 > ema50 and current_price > ema9)
        full_5m_down = bool(ema9 and ema21 and ema50 and ema9 < ema21 < ema50 and current_price < ema9)

        # Candle conviction confirmation (prevents micro-Doji fakeouts)
        body = c_close - c_open
        has_bull_pin = (l_wick / c_rng) >= 0.42 and c_rng >= avg_bar_range * 0.65 and c_close >= c_last.get("low", c_close) + 0.56 * c_rng and (u_wick / c_rng) < 0.25
        has_bear_pin = (u_wick / c_rng) >= 0.42 and c_rng >= avg_bar_range * 0.65 and c_close <= c_last.get("high", c_close) - 0.56 * c_rng and (l_wick / c_rng) < 0.25
        bull_candle_ok = (body >= avg_bar_range * 0.20 and c_close > c_prev_p["close"] and (u_wick / c_rng) < 0.36) or has_bull_pin
        bear_candle_ok = ((-body) >= avg_bar_range * 0.20 and c_close < c_prev_p["close"] and (l_wick / c_rng) < 0.36) or has_bear_pin
        if not bull_candle_ok and body > 0 and sig_ssl_sweep and (u_wick / c_rng) < 0.32 and c_close > c_prev_p["close"]:
            bull_candle_ok = True
        if not bear_candle_ok and body < 0 and sig_bsl_sweep and (l_wick / c_rng) < 0.32 and c_close < c_prev_p["close"]:
            bear_candle_ok = True

        # Entry zone matching across current/prev tap with displacement check
        act_bull_obs = ob_data.get("active_bullish_ob") or []
        act_bear_obs = ob_data.get("active_bearish_ob") or []
        all_fvgs = fvg_data.get("active_fvgs") or []
        zone_touch_low = min(c_last.get("low", current_price), c_prev_p.get("low", current_price))
        zone_touch_high = max(c_last.get("high", current_price), c_prev_p.get("high", current_price))
        ob_prox = max(60.0, current_price * 0.0008) if is_btc else avg_bar_range * 0.45
        bounce_clear = max(120.0, current_price * 0.0018) if is_btc else avg_bar_range * 1.15

        def _ob_disp(ob: Dict[str, Any]) -> bool:
            if "has_displacement" in ob:
                return bool(ob["has_displacement"])
            idx_ob = ob.get("index", 0)
            if idx_ob + 2 >= n_c:
                return False
            return abs(candles[idx_ob + 2]["close"] - candles[idx_ob]["close"]) >= avg_bar_range * 0.90

        p_bull_zones = []
        p_bear_zones = []
        for fvg in reversed(all_fvgs):
            if fvg.get("type") == "BULLISH_FVG" and fvg.get("has_displacement"):
                if zone_touch_low <= fvg["top"] + ob_prox * 0.25 and c_close >= fvg["bottom"] and (c_close - fvg["top"]) <= bounce_clear:
                    p_bull_zones.append(("FVG", f"Bullish FVG ({fvg['bottom']} - {fvg['top']})", fvg["bottom"]))
                    break
        for fvg in reversed(all_fvgs):
            if fvg.get("type") == "BEARISH_FVG" and fvg.get("has_displacement"):
                if zone_touch_high >= fvg["bottom"] - ob_prox * 0.25 and c_close <= fvg["top"] and (fvg["bottom"] - c_close) <= bounce_clear:
                    p_bear_zones.append(("FVG", f"Bearish FVG ({fvg['bottom']} - {fvg['top']})", fvg["top"]))
                    break
        for ob in reversed(act_bull_obs):
            if _ob_disp(ob) and zone_touch_low <= ob["top"] + ob_prox * 0.5 and c_close >= ob["bottom"] and (c_close - ob["top"]) <= bounce_clear:
                p_bull_zones.append(("OB", f"Bullish Demand OB ({ob['bottom']} - {ob['top']})", ob["bottom"]))
                break
        for ob in reversed(act_bear_obs):
            if _ob_disp(ob) and zone_touch_high >= ob["bottom"] - ob_prox * 0.5 and c_close <= ob["top"] and (ob["bottom"] - c_close) <= bounce_clear:
                p_bear_zones.append(("OB", f"Bearish Supply OB ({ob['bottom']} - {ob['top']})", ob["top"]))
                break

        if sig_ssl_sweep:
            p_bull_zones.append(("SWEEP", f"Fractal SSL Sweep {sig_ssl_sweep['level_price']}", sig_ssl_sweep["low_wick"]))
        if sig_bsl_sweep:
            p_bear_zones.append(("SWEEP", f"Fractal BSL Sweep {sig_bsl_sweep['level_price']}", sig_bsl_sweep["high_wick"]))

        if in_ote and fib_data.get("levels"):
            sh_p = fib_data["swing_high"]["price"]
            sl_p = fib_data["swing_low"]["price"]
            if (sh_p - sl_p) >= avg_bar_range * 4.5:
                if zone == "DISCOUNT":
                    p_bull_zones.append(("OTE", f"Fibonacci Discount OTE Zone ({sl_p})", sl_p))
                elif zone == "PREMIUM":
                    p_bear_zones.append(("OTE", f"Fibonacci Premium OTE Zone ({sh_p})", sh_p))

        touch_tol = avg_bar_range * float(profile.get("bos_retest_atr_mult", 0.75))
        min_bos_bars = 1 if entry_mode_clean == "confirmed" else 0
        if latest_bos and min_bos_bars <= bos_bars_ago <= 10:
            lvl_b = latest_bos["price"]
            if latest_bos.get("direction") == "BULLISH" and c_close > lvl_b and zone_touch_low <= lvl_b + touch_tol:
                p_bull_zones.append(("BOS", f"Bullish BOS Retest & Continuation Zone at {lvl_b:.{decimals}f}", min(zone_touch_low, lvl_b)))
            elif latest_bos.get("direction") == "BEARISH" and c_close < lvl_b and zone_touch_high >= lvl_b - touch_tol:
                p_bear_zones.append(("BOS", f"Bearish BOS Retest & Continuation Zone at {lvl_b:.{decimals}f}", max(zone_touch_high, lvl_b)))
        elif latest_choch and min_bos_bars <= choch_bars_ago <= 10:
            lvl_c = latest_choch["price"]
            if latest_choch.get("direction") == "BULLISH" and c_close > lvl_c and zone_touch_low <= lvl_c + touch_tol:
                p_bull_zones.append(("CHOCH", f"Bullish CHoCH Retest & Reversal Zone at {lvl_c:.{decimals}f}", min(zone_touch_low, lvl_c)))
            elif latest_choch.get("direction") == "BEARISH" and c_close < lvl_c and zone_touch_high >= lvl_c - touch_tol:
                p_bear_zones.append(("CHOCH", f"Bearish CHoCH Retest & Reversal Zone at {lvl_c:.{decimals}f}", max(zone_touch_high, lvl_c)))

        # Breakout & Retest of recent 15-bar swing level + EMA-20 value zone
        if n_c >= 20:
            swing15_hi = max(c["high"] for c in candles[-18:-2])
            swing15_lo = min(c["low"] for c in candles[-18:-2])
            if c_close > swing15_hi and zone_touch_low <= swing15_hi + touch_tol and (c_close - swing15_hi) <= avg_bar_range * 1.4:
                p_bull_zones.append(("BREAKOUT", f"Bullish Breakout Retest above {swing15_hi:.{decimals}f}", swing15_hi - avg_bar_range * 0.5))
            elif c_close < swing15_lo and zone_touch_high >= swing15_lo - touch_tol and (swing15_lo - c_close) <= avg_bar_range * 1.4:
                p_bear_zones.append(("BREAKOUT", f"Bearish Breakdown Retest below {swing15_lo:.{decimals}f}", swing15_lo + avg_bar_range * 0.5))

        ema20_val = dual_ctx.get("ema20")
        if ema20_val and (dual_ctx["trend_ema_bull"] or mod_15m_up or fast_15m_up) and not dual_ctx["is_overextended_bull"]:
            if zone_touch_low <= ema20_val + avg_bar_range * 0.65 and c_close >= ema20_val - avg_bar_range * 0.45:
                p_bull_zones.append(("EMA20", f"Trend Pullback EMA-20 Value Zone ({ema20_val:.{decimals}f})", min(zone_touch_low, ema20_val)))
        if ema20_val and (dual_ctx["trend_ema_bear"] or mod_15m_down or fast_15m_down) and not dual_ctx["is_overextended_bear"]:
            if zone_touch_high >= ema20_val - avg_bar_range * 0.65 and c_close <= ema20_val + avg_bar_range * 0.45:
                p_bear_zones.append(("EMA20", f"Trend Pullback EMA-20 Resistance Zone ({ema20_val:.{decimals}f})", max(zone_touch_high, ema20_val)))

        # Opposing zone obstruction (only block when momentum is weak and not an active breakout/trend impulse)
        opp_clear = min_risk_dist * 0.25
        bull_blocked_ob = (
            not strong_15m_up
            and not dual_ctx["momentum_accel_bull"]
            and body < avg_bar_range * 0.45
        ) and any(
            _ob_disp(ob) and ob["bottom"] >= c_close - avg_bar_range * 0.15 and (ob["bottom"] - c_close) <= opp_clear
            for ob in reversed(act_bear_obs)
        )
        bear_blocked_ob = (
            not strong_15m_down
            and not dual_ctx["momentum_accel_bear"]
            and (-body) < avg_bar_range * 0.45
        ) and any(
            _ob_disp(ob) and ob["top"] <= c_close + avg_bar_range * 0.15 and (c_close - ob["top"]) <= opp_clear
            for ob in reversed(act_bull_obs)
        )

        # Room to recent range boundaries
        r_win30 = candles[-min(n_c, 30):]
        r_high30 = max(c["high"] for c in r_win30[:-1]) if len(r_win30) > 1 else c_last.get("high", current_price)
        r_low30 = min(c["low"] for c in r_win30[:-1]) if len(r_win30) > 1 else c_last.get("low", current_price)
        room_up_30 = r_high30 - current_price
        room_down_30 = current_price - r_low30
        room_up_60 = r_high60 - current_price
        room_down_60 = current_price - r_low60

        wb = weighted_eval["weighted_bullish_score"]
        ws = weighted_eval["weighted_bearish_score"]
        mtf_htf_dir = mtf_data.get("htf_bias", "NEUTRAL")
        mtf_itf_dir = mtf_data.get("itf_bias", "NEUTRAL")
        part_b = summarize_strategy_conflicts(weighted_eval["strategies"], "BULLISH")
        part_s = summarize_strategy_conflicts(weighted_eval["strategies"], "BEARISH")

        # Trend EMA-9/21 continuation value pullback zone when strong higher-timeframe trend aligns
        if (
            not any(z[0] != "SWEEP" for z in p_bull_zones)
            and strong_15m_up
            and mtf_htf_dir == "BULLISH"
            and mtf_itf_dir != "BEARISH"
            and ema9 and ema21 and ema9 > ema21
        ):
            if zone_touch_low <= ema9 + avg_bar_range * 0.30 and c_close >= ema21 - avg_bar_range * 0.25 and (c_close - ema21) <= avg_bar_range * 1.55:
                p_bull_zones.append(("EMA", f"Institutional EMA-9/21 Trend Pullback ({ema9:.{decimals}f})", min(zone_touch_low, ema21)))
        if (
            not any(z[0] != "SWEEP" for z in p_bear_zones)
            and strong_15m_down
            and mtf_htf_dir == "BEARISH"
            and mtf_itf_dir != "BULLISH"
            and ema9 and ema21 and ema9 < ema21
        ):
            if zone_touch_high >= ema9 - avg_bar_range * 0.30 and c_close <= ema21 + avg_bar_range * 0.25 and (ema21 - c_close) <= avg_bar_range * 1.55:
                p_bear_zones.append(("EMA", f"Institutional EMA-9/21 Resistance Pullback ({ema9:.{decimals}f})", max(zone_touch_high, ema21)))

        non_sweep_bull = [z for z in p_bull_zones if z[0] != "SWEEP"]
        non_sweep_bear = [z for z in p_bear_zones if z[0] != "SWEEP"]

        # Structural room clearance against expected Stop Loss risk (never enter directly into near S/R floor/ceiling)
        struct_lo7 = min(c["low"] for c in candles[-min(n_c, 7):])
        struct_hi7 = max(c["high"] for c in candles[-min(n_c, 7):])
        est_bull_anc = min(struct_lo7, non_sweep_bull[0][2]) if non_sweep_bull else (sig_ssl_sweep["low_wick"] if sig_ssl_sweep else struct_lo7)
        est_bear_anc = max(struct_hi7, non_sweep_bear[0][2]) if non_sweep_bear else (sig_bsl_sweep["high_wick"] if sig_bsl_sweep else struct_hi7)
        est_bull_risk = max(min_risk_dist, min(max_risk_dist, current_price - est_bull_anc + sl_buffer))
        est_bear_risk = max(min_risk_dist, min(max_risk_dist, est_bear_anc - current_price + sl_buffer))

        bull_room_ok = (
            range_pos60 <= 0.88
            and room_up_30 >= est_bull_risk * 0.72
        ) if strong_15m_up else (
            range_pos60 <= 0.68
            and room_up_30 >= est_bull_risk * 0.85
        )
        bear_room_ok = (
            range_pos60 >= 0.30
            and (room_down_30 >= est_bear_risk * 0.72 or (c_close <= r_low30 and room_down_60 >= est_bear_risk * 0.85))
        ) if strong_15m_down else (
            range_pos60 >= 0.35
            and room_down_30 >= est_bear_risk * 0.85
        )
        if not bear_room_ok and strong_15m_down and range_pos60 >= 0.22 and room_down_30 >= est_bear_risk * 1.25:
            bear_room_ok = True

        bull_score_ok = (wb >= 36.0 or (wb >= 28.0 and ws == 0.0)) and (wb >= ws + 10.0)
        bear_score_ok = (ws >= 36.0 or (ws >= 28.0 and wb == 0.0)) and (ws >= wb + 10.0)

        reg_name = str(regime_data.get("regime", ""))
        reg_cat = str(regime_data.get("regime_category") or "TRENDING")
        range_bull_ok = True if reg_cat != "RANGE / CONSOLIDATION" else (range_pos60 <= 0.58 and room_up_60 >= est_bull_risk * 1.0)
        range_bear_ok = True if reg_cat != "RANGE / CONSOLIDATION" else (range_pos60 >= 0.42 and room_down_60 >= est_bear_risk * 1.0)
        low_vol_ok_b = (reg_name != "Low Volatility") or (mtf_data.get("alignment_score", 0) >= 65 and room_up_30 >= avg_bar_range * 1.5)
        low_vol_ok_s = (reg_name != "Low Volatility") or (mtf_data.get("alignment_score", 0) >= 65 and room_down_30 >= avg_bar_range * 1.5)

        is_bull_pullback = bool(
            market_quality_ok
            and low_vol_ok_b
            and range_bull_ok
            and len(non_sweep_bull) >= 1
            and has_htf_ema_depth
            and (strong_15m_up or mod_15m_up)
            and fast_15m_up
            and macro_5m_not_rolled_bull
            and bull_candle_ok
            and not bull_blocked_ob
            and reg_name != "Potential Reversal"
            and mtf_htf_dir == "BULLISH"
            and mtf_itf_dir != "BEARISH"
            and bull_room_ok
            and (not ema21 or (current_price - ema21) <= avg_bar_range * 1.9)
            and bull_score_ok
            and len(part_b["confirming"]) >= 3
        )
        is_bear_pullback = bool(
            market_quality_ok
            and low_vol_ok_s
            and range_bear_ok
            and len(non_sweep_bear) >= 1
            and has_htf_ema_depth
            and (strong_15m_down or mod_15m_down)
            and fast_15m_down
            and macro_5m_not_rolled_bear
            and bear_candle_ok
            and not bear_blocked_ob
            and not (reg_name == "Potential Reversal" and range_pos60 < 0.35)
            and mtf_htf_dir == "BEARISH"
            and mtf_itf_dir != "BULLISH"
            and bear_room_ok
            and (not ema21 or (ema21 - current_price) <= avg_bar_range * 1.9)
            and bear_score_ok
            and len(part_s["confirming"]) >= 3
        )

        # Trend Continuation Liquidity Sweep Pullback (e.g. SSL sweep of higher low in BULLISH trend)
        is_bull_sweep_cont = bool(
            market_quality_ok
            and sess_active_ok
            and low_vol_ok_b
            and range_bull_ok
            and sig_ssl_sweep is not None
            and has_htf_ema_depth
            and (strong_15m_up or mod_15m_up)
            and fast_15m_up
            and bull_candle_ok
            and not bull_blocked_ob
            and reg_name != "Potential Reversal"
            and mtf_htf_dir == "BULLISH"
            and mtf_itf_dir != "BEARISH"
            and bull_room_ok
            and bull_score_ok
            and len(part_b["confirming"]) >= 3
        )
        is_bear_sweep_cont = bool(
            market_quality_ok
            and sess_active_ok
            and low_vol_ok_s
            and range_bear_ok
            and sig_bsl_sweep is not None
            and has_htf_ema_depth
            and (strong_15m_down or mod_15m_down)
            and fast_15m_down
            and bear_candle_ok
            and not bear_blocked_ob
            and reg_name != "Potential Reversal"
            and mtf_htf_dir == "BEARISH"
            and mtf_itf_dir != "BULLISH"
            and bear_room_ok
            and bear_score_ok
            and len(part_s["confirming"]) >= 3
        )

        strong_rev_disp_bull = body >= avg_bar_range * 0.75 and c_close > c_prev_p["high"]
        strong_rev_disp_bear = (-body) >= avg_bar_range * 0.75 and c_close < c_prev_p["low"]
        bull_struct_confirm = bool(
            (latest_choch and latest_choch.get("direction") == "BULLISH")
            or (latest_bos and latest_bos.get("direction") == "BULLISH")
            or strong_rev_disp_bull
        )
        bear_struct_confirm = bool(
            (latest_choch and latest_choch.get("direction") == "BEARISH")
            or (latest_bos and latest_bos.get("direction") == "BEARISH")
            or strong_rev_disp_bear
        )

        # Market-regime-aware entry gating

        # Prevent counter-trend reversal catchers from buying into weak alignment or falling-knife macro selloffs
        is_bull_sweep_rev = bool(
            market_quality_ok
            and sess_active_ok
            and sig_ssl_sweep is not None
            and bull_struct_confirm
            and has_htf_ema_depth
            and bull_candle_ok
            and range_pos60 <= 0.25
            and zone == "DISCOUNT"
            and not bull_blocked_ob
            and not (mtf_htf_dir == "BEARISH" and mtf_itf_dir == "BEARISH")
            and not (htf_bearish and not (latest_choch and latest_choch.get("direction") == "BULLISH" and div_data.get("detected") and div_data.get("bias") == "BUY"))
            and wb > ws
            and room_up_30 >= min_risk_dist * 0.85
            and room_up_60 >= min_risk_dist * 1.25
            and ((wb >= 30.0 and ws < 48.0) or (wb >= 26.0 and range_pos60 <= 0.18 and strong_rev_disp_bull and ws <= wb + 6.0))
            and (not full_5m_down or strong_rev_disp_bull)
            and (not strong_15m_down or (range_pos60 <= 0.16 and strong_rev_disp_bull))
        )
        is_bear_sweep_rev = bool(
            market_quality_ok
            and sess_active_ok
            and sig_bsl_sweep is not None
            and bear_struct_confirm
            and has_htf_ema_depth
            and bear_candle_ok
            and range_pos60 >= 0.75
            and zone == "PREMIUM"
            and not bear_blocked_ob
            and not (mtf_htf_dir == "BULLISH" and mtf_itf_dir == "BULLISH")
            and not (htf_bullish and not (latest_choch and latest_choch.get("direction") == "BEARISH" and div_data.get("detected") and div_data.get("bias") == "SELL"))
            and ws > wb
            and room_down_30 >= min_risk_dist * 0.85
            and room_down_60 >= min_risk_dist * 1.25
            and ((ws >= 30.0 and wb < 48.0) or (ws >= 26.0 and range_pos60 >= 0.82 and strong_rev_disp_bear and wb <= ws + 6.0))
            and (not full_5m_up or strong_rev_disp_bear)
            and (not strong_15m_up or (range_pos60 >= 0.82 and strong_rev_disp_bear))
        )

        # In RANGING / BREAKOUT regimes, enforce regime-specific confirmation discipline
        if reg_cat == "RANGE / CONSOLIDATION":
            if is_bull_pullback and (len(non_sweep_bull) == 0 or range_pos60 > 0.65 or room_up_60 < est_bull_risk * 1.15):
                is_bull_pullback = False
            if is_bear_pullback and (len(non_sweep_bear) == 0 or range_pos60 < 0.35 or room_down_60 < est_bear_risk * 1.15):
                is_bear_pullback = False
        elif reg_cat == "BREAKOUT":
            if is_bull_pullback and abs(body) < avg_bar_range * 0.35:
                is_bull_pullback = False
                precision_rej_reasons.append("[REGIME FILTER] Breakout requires strong displacement close above structure.")
            if is_bear_pullback and abs(body) < avg_bar_range * 0.35:
                is_bear_pullback = False
                precision_rej_reasons.append("[REGIME FILTER] Breakdown requires strong displacement close below structure.")

        # Pathway A (Independent Trend Following): Early + Confirmed Continuation / Pullback / Breakout-Retest
        # Allows valid trends even before slow D1/H4 catches up, while respecting direct HTF/15m opposition and extension limits.
        intra_dir = mtf_data.get("intraday_direction", "NEUTRAL")
        etf_dir = mtf_data.get("etf_direction") or mtf_data.get("etf_bias", "NEUTRAL")
        not_micro_doji = abs(body) >= avg_bar_range * 0.18
        early_bull_ok = bool(entry_mode_clean == "early" and dual_ctx["momentum_accel_bull"] and body > 0 and not_micro_doji)
        early_bear_ok = bool(entry_mode_clean == "early" and dual_ctx["momentum_accel_bear"] and body < 0 and not_micro_doji)
        bull_confirm_trig = (bull_candle_ok and not_micro_doji) or early_bull_ok
        bear_confirm_trig = (bear_candle_ok and not_micro_doji) or early_bear_ok

        bull_trend_align = bool(
            (dual_ctx["trend_ema_bull"] or strong_15m_up or (mod_15m_up and fast_15m_up))
            and (not htf_bearish or (mtf_htf_dir == "BULLISH" and ema21_15m is not None and current_price > ema21_15m))
            and mtf_htf_dir != "BEARISH"
            and (
                mtf_htf_dir == "BULLISH"
                or strong_15m_up
                or (intra_dir == "BULLISH" and ((latest_bos and latest_bos.get("direction") == "BULLISH") or (latest_choch and latest_choch.get("direction") == "BULLISH")))
            )
        )
        bear_trend_align = bool(
            (dual_ctx["trend_ema_bear"] or strong_15m_down or (mod_15m_down and fast_15m_down))
            and (not htf_bullish or (mtf_htf_dir == "BEARISH" and ema21_15m is not None and current_price < ema21_15m))
            and mtf_htf_dir != "BULLISH"
            and (
                mtf_htf_dir == "BEARISH"
                or strong_15m_down
                or (intra_dir == "BEARISH" and ((latest_bos and latest_bos.get("direction") == "BEARISH") or (latest_choch and latest_choch.get("direction") == "BEARISH")))
            )
        )
        bull_bos_momentum_ok = bool(
            reg_cat in ("TRENDING", "BREAKOUT", "HIGH VOLATILITY")
            and ((latest_bos and latest_bos.get("direction") == "BULLISH" and bos_bars_ago <= 8) or trend == "BULLISH")
            and (dual_ctx["momentum_accel_bull"] or body >= avg_bar_range * 0.45)
        )
        bear_bos_momentum_ok = bool(
            reg_cat in ("TRENDING", "BREAKOUT", "HIGH VOLATILITY")
            and ((latest_bos and latest_bos.get("direction") == "BEARISH" and bos_bars_ago <= 8) or trend == "BEARISH")
            and (dual_ctx["momentum_accel_bear"] or (-body) >= avg_bar_range * 0.45)
        )
        has_bull_trend_zone = bool(non_sweep_bull or dual_ctx["pullback_exhaustion_bull"] or bull_bos_momentum_ok)
        has_bear_trend_zone = bool(non_sweep_bear or dual_ctx["pullback_exhaustion_bear"] or bear_bos_momentum_ok)

        range_bull_ok = True if reg_cat != "RANGE / CONSOLIDATION" else (range_pos60 <= 0.58 and room_up_60 >= est_bull_risk * 1.05)
        range_bear_ok = True if reg_cat != "RANGE / CONSOLIDATION" else (range_pos60 >= 0.42 and room_down_60 >= est_bear_risk * 1.05)

        dual_trend_buy = bool(
            market_quality_ok
            and sess_active_ok
            and low_vol_ok_b
            and bull_trend_align
            and bull_confirm_trig
            and has_bull_trend_zone
            and range_bull_ok
            and not (reg_name == "Potential Reversal" and range_pos60 > 0.68)
            and not bull_blocked_ob
            and not dual_ctx["is_overextended_bull"]
            and (trend == "BULLISH" or (latest_bos and latest_bos.get("direction") == "BULLISH") or dual_ctx["momentum_accel_bull"] or dual_ctx["pullback_exhaustion_bull"])
            and room_up_30 >= avg_bar_range * 1.2
            and (wb >= ws - 8.0 or mtf_htf_dir == "BULLISH")
            and (wb >= 26.0 or bullish_score >= 45)
        )
        dual_trend_sell = bool(
            market_quality_ok
            and sess_active_ok
            and low_vol_ok_s
            and bear_trend_align
            and bear_confirm_trig
            and has_bear_trend_zone
            and range_bear_ok
            and not (reg_name == "Potential Reversal" and range_pos60 < 0.32)
            and not bear_blocked_ob
            and not dual_ctx["is_overextended_bear"]
            and (trend == "BEARISH" or (latest_bos and latest_bos.get("direction") == "BEARISH") or dual_ctx["momentum_accel_bear"] or dual_ctx["pullback_exhaustion_bear"])
            and room_down_30 >= avg_bar_range * 1.2
            and (ws >= wb - 8.0 or mtf_htf_dir == "BEARISH")
            and (ws >= 26.0 or bearish_score >= 45)
        )

        # Pathway B (Independent Reversal Detection): Non-sweep reversals allowed when CHoCH/MSS + Divergence + Rejection Zone align
        bull_rev_proofs = sum([
            1 if sig_ssl_sweep is not None else 0,
            1 if (latest_choch and latest_choch.get("direction") == "BULLISH") or strong_rev_disp_bull else 0,
            1 if (div_data.get("detected") and div_data.get("bias") == "BUY") else 0,
            1 if (len(non_sweep_bull) >= 1 and zone == "DISCOUNT" and has_bull_pin) else 0,
        ])
        bear_rev_proofs = sum([
            1 if sig_bsl_sweep is not None else 0,
            1 if (latest_choch and latest_choch.get("direction") == "BEARISH") or strong_rev_disp_bear else 0,
            1 if (div_data.get("detected") and div_data.get("bias") == "SELL") else 0,
            1 if (len(non_sweep_bear) >= 1 and zone == "PREMIUM" and has_bear_pin) else 0,
        ])
        strong_runaway_bear = bool(
            reg_name == "Strong Bearish Trend"
            or (strong_15m_down and full_5m_down)
            or (mtf_htf_dir == "BEARISH" and mtf_itf_dir == "BEARISH" and etf_dir == "BEARISH")
        )
        strong_runaway_bull = bool(
            reg_name == "Strong Bullish Trend"
            or (strong_15m_up and full_5m_up)
            or (mtf_htf_dir == "BULLISH" and mtf_itf_dir == "BULLISH" and etf_dir == "BULLISH")
        )

        dual_rev_buy = bool(
            market_quality_ok
            and sess_active_ok
            and bull_confirm_trig
            and not bull_blocked_ob
            and not dual_ctx["is_overextended_bull"]
            and zone == "DISCOUNT"
            and range_pos60 <= 0.30
            and not (mtf_htf_dir == "BEARISH" and mtf_itf_dir == "BEARISH")
            and not (htf_bearish and not (bull_struct_confirm or (div_data.get("detected") and div_data.get("bias") == "BUY")))
            and (bull_rev_proofs >= (3 if strong_runaway_bear else 2))
            and (not strong_runaway_bear or (sig_ssl_sweep is not None and latest_choch and latest_choch.get("direction") == "BULLISH" and div_data.get("bias") == "BUY"))
            and room_up_30 >= avg_bar_range * 1.6
        )
        dual_rev_sell = bool(
            market_quality_ok
            and sess_active_ok
            and bear_confirm_trig
            and not bear_blocked_ob
            and not dual_ctx["is_overextended_bear"]
            and zone == "PREMIUM"
            and range_pos60 >= 0.70
            and not (mtf_htf_dir == "BULLISH" and mtf_itf_dir == "BULLISH")
            and not (htf_bullish and not (bear_struct_confirm or (div_data.get("detected") and div_data.get("bias") == "SELL")))
            and (bear_rev_proofs >= (3 if strong_runaway_bull else 2))
            and (not strong_runaway_bull or (sig_bsl_sweep is not None and latest_choch and latest_choch.get("direction") == "BEARISH" and div_data.get("bias") == "SELL"))
            and room_down_30 >= avg_bar_range * 1.6
        )

        # Prevent dual opposite firing simultaneously: stronger confluence score wins if rare tie
        if (is_bull_pullback or is_bull_sweep_cont or is_bull_sweep_rev or dual_trend_buy or dual_rev_buy) and (
            is_bear_pullback or is_bear_sweep_cont or is_bear_sweep_rev or dual_trend_sell or dual_rev_sell
        ):
            if ws > wb + 5.0 or bear_score_ok and not bull_score_ok:
                is_bull_pullback = is_bull_sweep_cont = is_bull_sweep_rev = dual_trend_buy = dual_rev_buy = False
            else:
                is_bear_pullback = is_bear_sweep_cont = is_bear_sweep_rev = dual_trend_sell = dual_rev_sell = False

        mtf_align_val = float(mtf_data.get("alignment_score", 0.0) or 0.0)
        # Synchronize legacy entry zone arrays & confluence factors with verified dual pathways
        if is_bull_pullback or is_bull_sweep_cont or is_bull_sweep_rev or dual_trend_buy or dual_rev_buy:
            precision_signal_side = "BUY"
            if is_bull_pullback or dual_trend_buy:
                selected_strategy_type = "TREND"
                if non_sweep_bull:
                    picked_b = non_sweep_bull[0]
                elif bull_bos_momentum_ok:
                    picked_b = ("BOS_CONT", f"Bullish BOS Breakout Continuation near {current_price:.{decimals}f}", struct_lo7)
                else:
                    picked_b = ("PULLBACK", f"Pullback Exhaustion Reclaim near {current_price:.{decimals}f}", struct_lo7)
                arch_b = "[Trend Following Pullback]" if not is_bull_pullback else "[Trend Pullback]"
            elif is_bull_sweep_cont:
                selected_strategy_type = "TREND"
                picked_b = ("SWEEP", f"Turtle Soup SSL Sweep Zone at {sig_ssl_sweep['level_price']:.{decimals}f}", sig_ssl_sweep["low_wick"])
                arch_b = "[Trend Continuation Sweep]"
            else:
                selected_strategy_type = "REVERSAL"
                picked_b = (
                    p_bull_zones[0]
                    if p_bull_zones
                    else ("REVERSAL", f"Structure Shift & Divergence Reversal at {current_price:.{decimals}f}", struct_lo7)
                )
                arch_b = "[Extreme Sweep Reversal]" if sig_ssl_sweep else "[Structure & Divergence Reversal]"
            precision_zone = picked_b[1]
            selected_zone_anchor = picked_b[2] if not sig_ssl_sweep else min(picked_b[2], sig_ssl_sweep["low_wick"])
            n_cb = len(part_b["confirming"])
            n_xb = len(part_b["conflicting"])
            t_bonus_b = (8 if (strong_15m_up and full_5m_up) else (4 if (mod_15m_up or fast_15m_up) else 0)) + (6 if body >= avg_bar_range * 0.55 else 0)
            calc_b = int(round(wb * 0.72 + n_cb * 6.5 + mtf_align_val * 0.22 - n_xb * 4.0 + t_bonus_b))
            precision_score = min(100, max(65 if (dual_trend_buy or dual_rev_buy or is_bull_pullback or is_bull_sweep_cont) else 66, calc_b))
            precision_factors = [f"[ENTRY ZONE REACHED] {precision_zone} {arch_b}"] + bullish_factors
            bullish_entry_zones = [precision_zone]
        elif is_bear_pullback or is_bear_sweep_cont or is_bear_sweep_rev or dual_trend_sell or dual_rev_sell:
            precision_signal_side = "SELL"
            if is_bear_pullback or dual_trend_sell:
                selected_strategy_type = "TREND"
                if non_sweep_bear:
                    picked_s = non_sweep_bear[0]
                elif bear_bos_momentum_ok:
                    picked_s = ("BOS_CONT", f"Bearish BOS Breakdown Continuation near {current_price:.{decimals}f}", struct_hi7)
                else:
                    picked_s = ("PULLBACK", f"Pullback Exhaustion Rejection near {current_price:.{decimals}f}", struct_hi7)
                arch_s = "[Trend Following Pullback]" if not is_bear_pullback else "[Trend Pullback]"
            elif is_bear_sweep_cont:
                selected_strategy_type = "TREND"
                picked_s = ("SWEEP", f"Turtle Soup BSL Sweep Zone at {sig_bsl_sweep['level_price']:.{decimals}f}", sig_bsl_sweep["high_wick"])
                arch_s = "[Trend Continuation Sweep]"
            else:
                selected_strategy_type = "REVERSAL"
                picked_s = (
                    p_bear_zones[0]
                    if p_bear_zones
                    else ("REVERSAL", f"Structure Shift & Divergence Reversal at {current_price:.{decimals}f}", struct_hi7)
                )
                arch_s = "[Extreme Sweep Reversal]" if sig_bsl_sweep else "[Structure & Divergence Reversal]"
            precision_zone = picked_s[1]
            selected_zone_anchor = picked_s[2] if not sig_bsl_sweep else max(picked_s[2], sig_bsl_sweep["high_wick"])
            n_cs = len(part_s["confirming"])
            n_xs = len(part_s["conflicting"])
            t_bonus_s = (8 if (strong_15m_down and full_5m_down) else (4 if (mod_15m_down or fast_15m_down) else 0)) + (6 if (-body) >= avg_bar_range * 0.55 else 0)
            calc_s = int(round(ws * 0.72 + n_cs * 6.5 + mtf_align_val * 0.22 - n_xs * 4.0 + t_bonus_s))
            precision_score = min(100, max(65 if (dual_trend_sell or dual_rev_sell or is_bear_pullback or is_bear_sweep_cont) else 66, calc_s))
            precision_factors = [f"[ENTRY ZONE REACHED] {precision_zone} {arch_s}"] + bearish_factors
            bearish_entry_zones = [precision_zone]
        else:
            if dual_ctx["is_overextended_bull"]:
                precision_rej_reasons.append(f"[EXHAUSTED MOVE GUARD] BUY extended +{dual_ctx['extension_ema20_atr']}x ATR above EMA-20; awaiting pullback.")
            if dual_ctx["is_overextended_bear"]:
                precision_rej_reasons.append(f"[EXHAUSTED MOVE GUARD] SELL extended {dual_ctx['extension_ema20_atr']}x ATR below EMA-20; awaiting pullback.")
            if market_quality_ok and (p_bull_zones or p_bear_zones) and not precision_rej_reasons:
                precision_rej_reasons.append("[CONFLUENCE GUARD] Setup lacked Trend/Reversal confirmation or candle-close conviction.")
    else:
        # Evaluate centralized weighted 8-strategy score + correlation deduplication for shorter synthetic inputs
        weighted_eval = evaluate_weighted_strategies(
            symbol=canon,
            current_price=current_price,
            atr=avg_bar_range,
            decimals=decimals,
            timestamp_utc=now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
            smc_data=smc_data,
            fib_data=fib_data,
            liq_data=liq_data,
            ict_data=ict_data,
            div_data=div_data,
            mtf_data=mtf_data,
            regime_data=regime_data,
            weights=strategy_weights,
        )

    # Regime-adaptive confluence floor: raise requirement in sideways / consolidation regimes
    score_floor = int(regime_data.get("recommended_min_confluence") or (72 if regime_data.get("is_ranging") else 50))
    if not use_precision_engine and not regime_data.get("is_ranging"):
        score_floor = min(score_floor, 50)

    # Centralized Entry Zone Validation Engine on exact snapshot price (prevents INSIDE vs OUTSIDE contradictions)
    extra_p_bull = [z[1] for z in p_bull_zones] if use_precision_engine else raw_bullish_zones
    extra_p_bear = [z[1] for z in p_bear_zones] if use_precision_engine else raw_bearish_zones
    candle_bull_conf = bool(bull_confirm_trig) if use_precision_engine else bullish_candle_closed_ok
    candle_bear_conf = bool(bear_confirm_trig) if use_precision_engine else bearish_candle_closed_ok

    entry_zone_validation = validate_entry_zones(
        symbol=canon,
        current_price=current_price,
        atr=avg_bar_range,
        decimals=decimals,
        pip_size=pip_size,
        smc_data=smc_data,
        fib_data=fib_data,
        liq_data=liq_for_weighted,
        candles_count=len(candles),
        ema9=ema9,
        ema21=ema21,
        is_bullish_momentum=is_bullish_momentum,
        is_bearish_momentum=is_bearish_momentum,
        bullish_candle_confirmed=candle_bull_conf,
        bearish_candle_confirmed=candle_bear_conf,
        extra_bullish_zones=extra_p_bull,
        extra_bearish_zones=extra_p_bear,
    )

    in_bullish_entry_zone = len(bullish_entry_zones) > 0
    in_bearish_entry_zone = len(bearish_entry_zones) > 0

    # 3. Determine Overall Signal Verdict
    # STRICT INVARIANT: Generate BUY or SELL ONLY when price reaches a valid entry zone!
    # If the price is NOT in a valid entry zone, verdict is strictly NEUTRAL / NO SIGNAL!
    signal_side = "NEUTRAL"
    confluence_score = 0
    grade = "NONE"
    active_factors = []
    active_entry_zone = None

    if use_precision_engine:
        if precision_signal_side in ("BUY", "SELL"):
            signal_side = precision_signal_side
            confluence_score = precision_score
            active_entry_zone = precision_zone
            active_factors = precision_factors
        else:
            signal_side = "NEUTRAL"
            dom_w = wb if wb >= ws else ws
            dom_part = part_b if wb >= ws else part_s
            dom_raw = bullish_score if wb >= ws else bearish_score
            dom_bias = "BULLISH" if wb >= ws else "BEARISH"
            if not market_quality_ok or len(dom_part["confirming"]) < 2:
                confluence_score = min(48, max(20, int(round(dom_w))))
            elif mtf_htf_dir == dom_bias and mtf_itf_dir != ("BEARISH" if dom_bias == "BULLISH" else "BULLISH") and len(dom_part["confirming"]) >= 3:
                confluence_score = min(92, max(50, int(round(dom_w * 0.72 + len(dom_part["confirming"]) * 6.0 + mtf_align_val * 0.20))))
            else:
                confluence_score = min(68, max(30, int(round(dom_w * 0.80 + len(dom_part["confirming"]) * 4.5))))
            base_factors = bearish_factors if (htf_bearish and not htf_bullish) else (bullish_factors if (htf_bullish and not htf_bearish) else (bullish_factors if bullish_score >= bearish_score else bearish_factors))
            if confluence_score >= 50 and market_quality_ok:
                active_factors = ["[OUTSIDE ENTRY ZONE] High-confluence trend forming; waiting for pullback Entry Zone & 5m candle close."] + precision_rej_reasons + base_factors
            else:
                active_factors = precision_rej_reasons + base_factors
    else:
        if bullish_score >= score_floor and bullish_score > bearish_score + 15 and in_bullish_entry_zone:
            signal_side = "BUY"
            confluence_score = min(100, bullish_score)
            active_entry_zone = bullish_entry_zones[0]
            active_factors = [f"[ENTRY ZONE REACHED] {active_entry_zone}"] + bullish_factors
        elif bearish_score >= score_floor and bearish_score > bullish_score + 15 and in_bearish_entry_zone:
            signal_side = "SELL"
            confluence_score = min(100, bearish_score)
            active_entry_zone = bearish_entry_zones[0]
            active_factors = [f"[ENTRY ZONE REACHED] {active_entry_zone}"] + bearish_factors
        else:
            signal_side = "NEUTRAL"
            confluence_score = max(bullish_score, bearish_score)
            if htf_bearish and not htf_bullish:
                base_factors = bearish_factors
            elif htf_bullish and not htf_bearish:
                base_factors = bullish_factors
            else:
                base_factors = bullish_factors if bullish_score >= bearish_score else bearish_factors
            if bullish_score >= score_floor or bearish_score >= score_floor:
                active_factors = ["[OUTSIDE ENTRY ZONE] Price is outside valid entry zones (OB/FVG/OTE/Sweep). Waiting for entry zone."] + base_factors
            else:
                active_factors = base_factors

    # HARD FAIL-SAFE INTEGRITY SHIELD:
    # Double-check that signal_side strictly meets every institutional requirement.
    # If any invariant is violated, immediately force signal_side to NEUTRAL.
    if signal_side in ("BUY", "SELL"):
        is_vetoed = False
        veto_reason = ""

        # 1. Physical zone check: active_entry_zone must be an actual price zone
        if not active_entry_zone:
            is_vetoed = True
            veto_reason = "No active entry zone"
        elif any(forbidden in active_entry_zone for forbidden in ["Killzone", "RSI Divergence"]):
            is_vetoed = True
            veto_reason = f"Forbidden non-physical entry zone: {active_entry_zone}"

        # 2. HTF Macro Trend check (for full histories, Extreme Sweep Reversal already requires DISCOUNT/PREMIUM + sweep)
        if not use_precision_engine:
            if signal_side == "BUY" and htf_bearish and not has_bullish_reversal:
                is_vetoed = True
                veto_reason = "Counter-trend BUY against 15m HTF Bearish trend without confirmed displacement CHoCH or sweep"
            elif signal_side == "SELL" and htf_bullish and not has_bearish_reversal:
                is_vetoed = True
                veto_reason = "Counter-trend SELL against 15m HTF Bullish trend without confirmed displacement CHoCH or sweep"

        # 3. Candlestick pressure check
        if signal_side == "BUY" and c_close < c_open and (c_open - c_close) >= (c_rng * 0.45) and (l_wick / c_rng) < 0.35:
            is_vetoed = True
            veto_reason = "BUY rejected on strong bearish dump candle"
        elif signal_side == "SELL" and c_close > c_open and (c_close - c_open) >= (c_rng * 0.45) and (u_wick / c_rng) < 0.35:
            is_vetoed = True
            veto_reason = "SELL rejected on strong bullish pump candle"

        # 4. Dealing Range sanity check (allow Trend Pullback & Continuation Sweep when aligned with 15m+HTF trend!)
        first_fac = active_factors[0] if active_factors else ""
        if not (
            use_precision_engine
            and any(t in first_fac for t in ("[Trend Pullback]", "[Trend Following Pullback]", "[Trend Continuation Sweep]"))
        ):
            if signal_side == "BUY" and zone == "PREMIUM" and not (latest_bos and latest_bos.get("direction") == "BULLISH"):
                is_vetoed = True
                veto_reason = "BUY prohibited in Premium Dealing Range without confirmed breakout expansion"
            elif signal_side == "SELL" and zone == "DISCOUNT" and not (latest_bos and latest_bos.get("direction") == "BEARISH"):
                is_vetoed = True
                veto_reason = "SELL prohibited in Discount Dealing Range without confirmed breakdown expansion"

        if is_vetoed:
            signal_side = "NEUTRAL"
            confluence_score = min(confluence_score, 45)
            active_factors = [f"[FAIL-SAFE VETO] Signal blocked: {veto_reason}"] + active_factors

    # Structural Lookback: 7 bars + active zone anchor on full histories;
    # evaluate BUY and SELL structural invalidation cleanly WITHOUT tightening SL inside invalidation.
    extreme_sl_mult = float(profile.get("extreme_sl_reject_mult", 1.35))
    max_spread_cfg = float(profile.get("max_spread_pips", 4.5))
    spread_ok = float(live_spread_pips or 0.0) <= max_spread_cfg

    structural_lookback = min(len(candles), 8 if use_precision_engine else 18)
    structural_low = min([c["low"] for c in candles[-structural_lookback:]])
    structural_high = max([c["high"] for c in candles[-structural_lookback:]])
    atr_sl_floor = max(min_risk_dist, avg_bar_range * 1.85) if use_precision_engine else min_risk_dist
    effective_min_risk = min(max_risk_dist, atr_sl_floor)

    buy_demand_anchor = (
        selected_zone_anchor
        if (use_precision_engine and signal_side == "BUY" and selected_zone_anchor is not None)
        else (nearest_demand["bottom"] if (nearest_demand and nearest_demand["bottom"] < current_price) else structural_low)
    )
    buy_raw_invalidation = min(structural_low, buy_demand_anchor) - sl_buffer
    buy_raw_risk = max(0.0, current_price - buy_raw_invalidation)
    buy_sl_cap = max_risk_dist * extreme_sl_mult
    buy_sl_ok = buy_raw_risk <= buy_sl_cap
    buy_sl_status = (
        f"Valid (structural {to_pips(canon, buy_raw_risk):.1f}p, cap {to_pips(canon, buy_sl_cap):.1f}p)"
        if buy_sl_ok
        else f"Too wide (structural {to_pips(canon, buy_raw_risk):.1f}p > {to_pips(canon, buy_sl_cap):.1f}p cap)"
    )

    sell_supply_anchor = (
        selected_zone_anchor
        if (use_precision_engine and signal_side == "SELL" and selected_zone_anchor is not None)
        else (nearest_supply["top"] if (nearest_supply and nearest_supply["top"] > current_price) else structural_high)
    )
    sell_raw_invalidation = max(structural_high, sell_supply_anchor) + sl_buffer
    sell_raw_risk = max(0.0, sell_raw_invalidation - current_price)
    sell_sl_cap = max_risk_dist * extreme_sl_mult
    sell_sl_ok = sell_raw_risk <= sell_sl_cap
    sell_sl_status = (
        f"Valid (structural {to_pips(canon, sell_raw_risk):.1f}p, cap {to_pips(canon, sell_sl_cap):.1f}p)"
        if sell_sl_ok
        else f"Too wide (structural {to_pips(canon, sell_raw_risk):.1f}p > {to_pips(canon, sell_sl_cap):.1f}p cap)"
    )

    if signal_side == "BUY" and not buy_sl_ok:
        signal_side = "NEUTRAL"
        selected_strategy_type = "NONE"
        confluence_score = min(confluence_score, 45)
        active_factors = [
            f"[SL RISK GUARD] BUY rejected: {buy_sl_status}. SL never tightened inside structure."
        ] + active_factors
    elif signal_side == "SELL" and not sell_sl_ok:
        signal_side = "NEUTRAL"
        selected_strategy_type = "NONE"
        confluence_score = min(confluence_score, 45)
        active_factors = [
            f"[SL RISK GUARD] SELL rejected: {sell_sl_status}. SL never tightened inside structure."
        ] + active_factors

    bull_entry_ready = bool(candle_bull_conf and (in_bullish_entry_zone or entry_zone_validation.get("inside_bullish_zone")))
    bear_entry_ready = bool(candle_bear_conf and (in_bearish_entry_zone or entry_zone_validation.get("inside_bearish_zone")))
    if signal_side == "BUY":
        bull_entry_ready = True
    elif signal_side == "SELL":
        bear_entry_ready = True

    dual_scores = score_dual_strategy_models(
        symbol=canon,
        candles=candles,
        current_price=current_price,
        atr=avg_bar_range,
        smc_data=smc_data,
        mtf_data=mtf_data,
        liq_data=liq_for_weighted,
        fib_data=fib_data,
        ict_data=ict_data,
        div_data=div_data,
        regime_data=regime_data,
        dual_ctx=dual_ctx,
        entry_zone_val=entry_zone_validation,
        spread_ok=spread_ok,
        bull_entry_ready=bull_entry_ready,
        bear_entry_ready=bear_entry_ready,
        profile=profile,
        custom_weights=dual_weights or profile.get("dual_weights"),
    )

    # Set clean Strategy Type & Signal Quality classification without fabricated probability claims
    if signal_side in ("BUY", "SELL"):
        if selected_strategy_type == "NONE":
            selected_strategy_type = dual_scores["buy" if signal_side == "BUY" else "sell"]["strategy_type"]
            if selected_strategy_type == "NONE":
                selected_strategy_type = "REVERSAL" if (latest_choch and latest_choch.get("direction") == ("BULLISH" if signal_side == "BUY" else "BEARISH")) else "TREND"
        hq_thr = float(profile.get("high_quality_threshold", 74.0))
        side_dual_sc = dual_scores["buy" if signal_side == "BUY" else "sell"]["score"]
        signal_quality = "HIGH QUALITY" if max(confluence_score, side_dual_sc) >= hq_thr else "VALID SETUP"
    else:
        selected_strategy_type = "NONE"
        signal_quality = "NO TRADE"

    # Initial tier classification before Trade Eligibility decouples score from execution validity
    if signal_side in ("BUY", "SELL"):
        if confluence_score >= 80:
            grade = "A+ (Elite Institutional)"
        elif confluence_score >= 65:
            grade = "A (High Probability)"
        else:
            grade = "B (Valid Confluence)"
    elif confluence_score >= 65 and entry_zone_validation.get("is_inside_any_zone"):
        grade = "WAIT (High Confluence - Setup Not Eligible)"
    elif confluence_score >= 50:
        grade = "WAIT (Awaiting Valid Entry & Confirmation)"
    else:
        grade = "C (Consolidation / Wait)"

    # 4. Construct Execution Plan (Entry, Structural Stop Loss, TP1=2R, TP2=3.5R, TP3=4.5R, Position Sizing)
    entry_price = round(current_price, decimals)
    stop_loss = 0.0
    take_profit_1 = 0.0
    take_profit_2 = 0.0
    take_profit_3 = 0.0
    setup_invalidation_level = None
    risk_dist = None
    risk_pips = 0.0
    reward_pips_tp1 = 0.0
    reward_pips_tp2 = 0.0
    reward_pips_tp3 = 0.0
    rr_tp1 = 0.0
    rr_tp2 = 0.0
    rr_tp3 = 0.0
    position_sizing: Optional[Dict[str, Any]] = None

    target_rr1 = max(2.0, float(min_rr or 2.0)) if (min_rr is None or float(min_rr) >= 2.0) else float(min_rr)
    if min_rr is None:
        target_rr1 = 2.0

    if signal_side == "BUY":
        # Maintain full structural invalidation SL; enforce ATR-aware noise floor so minor wicks don't trigger SL,
        # while never compressing a valid structural invalidation inside structure.
        risk_dist = max(effective_min_risk, buy_raw_risk)
        stop_loss = round(current_price - risk_dist, decimals)
        setup_invalidation_level = round(buy_raw_invalidation, decimals)
        risk_pips = round(to_pips(canon, risk_dist), 1)

        tp1_dist = risk_dist * target_rr1
        take_profit_1 = round(current_price + tp1_dist, decimals)
        reward_pips_tp1 = round(to_pips(canon, tp1_dist), 1)
        rr_tp1 = round(target_rr1, 2)

        tp2_dist = risk_dist * float(profile.get("tp2_rr", 3.5))
        take_profit_2 = round(current_price + tp2_dist, decimals)
        reward_pips_tp2 = round(to_pips(canon, tp2_dist), 1)
        rr_tp2 = float(profile.get("tp2_rr", 3.5))

        tp3_dist = risk_dist * float(profile.get("tp3_rr", 4.5))
        take_profit_3 = round(current_price + tp3_dist, decimals)
        reward_pips_tp3 = round(to_pips(canon, tp3_dist), 1)
        rr_tp3 = float(profile.get("tp3_rr", 4.5))

        position_sizing = size_position(
            symbol=canon,
            side="BUY",
            entry_price=entry_price,
            stop_price=stop_loss,
            budget_usd=float(account_budget_usd or 5000.0),
            max_loss_usd=float(max_risk_usd or 50.0),
        )

    elif signal_side == "SELL":
        risk_dist = max(effective_min_risk, sell_raw_risk)
        stop_loss = round(current_price + risk_dist, decimals)
        setup_invalidation_level = round(sell_raw_invalidation, decimals)
        risk_pips = round(to_pips(canon, risk_dist), 1)

        tp1_dist = risk_dist * target_rr1
        take_profit_1 = round(current_price - tp1_dist, decimals)
        reward_pips_tp1 = round(to_pips(canon, tp1_dist), 1)
        rr_tp1 = round(target_rr1, 2)

        tp2_dist = risk_dist * float(profile.get("tp2_rr", 3.5))
        take_profit_2 = round(current_price - tp2_dist, decimals)
        reward_pips_tp2 = round(to_pips(canon, tp2_dist), 1)
        rr_tp2 = float(profile.get("tp2_rr", 3.5))

        tp3_dist = risk_dist * float(profile.get("tp3_rr", 4.5))
        take_profit_3 = round(current_price - tp3_dist, decimals)
        reward_pips_tp3 = round(to_pips(canon, tp3_dist), 1)
        rr_tp3 = float(profile.get("tp3_rr", 4.5))

        position_sizing = size_position(
            symbol=canon,
            side="SELL",
            entry_price=entry_price,
            stop_price=stop_loss,
            budget_usd=float(account_budget_usd or 5000.0),
            max_loss_usd=float(max_risk_usd or 50.0),
        )

    else:
        entry_price = None
        stop_loss = None
        take_profit_1 = None
        take_profit_2 = None
        take_profit_3 = None
        setup_invalidation_level = None
        risk_dist = None
        risk_pips = None
        reward_pips_tp1 = None
        reward_pips_tp2 = None
        reward_pips_tp3 = None
        rr_tp1 = None
        rr_tp2 = None
        rr_tp3 = None

    # Validate tick-size / spread geometry on generated signal
    risk_plan_valid = bool(
        signal_side in ("BUY", "SELL")
        and entry_price is not None
        and stop_loss is not None
        and take_profit_1 is not None
        and risk_pips is not None
        and risk_pips > max(live_spread_pips * 1.5, 1.0)
        and abs(entry_price - stop_loss) >= pip_size
    )

    # Pick ONE coherent bias context for why_rejected & eligibility (NEVER mix contradictory BUY & SELL blocks)
    mtf_dom = mtf_data.get("htf_direction") or mtf_data.get("htf_bias", "NEUTRAL")
    eval_side_ctx = (
        signal_side
        if signal_side in ("BUY", "SELL")
        else ("BUY" if (mtf_dom == "BULLISH" or (mtf_dom == "NEUTRAL" and bullish_score > bearish_score + 10)) else ("SELL" if (mtf_dom == "BEARISH" or (mtf_dom == "NEUTRAL" and bearish_score > bullish_score + 10)) else "NEUTRAL"))
    )
    candle_conf_eval = (
        candle_bull_conf if eval_side_ctx == "BUY"
        else (candle_bear_conf if eval_side_ctx == "SELL" else (candle_bull_conf or candle_bear_conf))
    )

    extra_rej_blockers = list(shared_blockers)
    if signal_side == "NEUTRAL":
        if use_precision_engine:
            extra_rej_blockers.extend(precision_rej_reasons)
        if eval_side_ctx == "BUY":
            extra_rej_blockers.extend(bull_blockers)
        elif eval_side_ctx == "SELL":
            extra_rej_blockers.extend(bear_blockers)
        else:
            extra_rej_blockers.append("[MARKET DIRECTION] Bullish and Bearish MTF cues conflict or market is consolidating.")

    trade_eligibility = evaluate_trade_eligibility(
        candidate_side=signal_side,
        confluence_score=confluence_score,
        required_confluence=score_floor,
        mtf_data=mtf_data,
        smc_data=smc_data,
        liq_data=liq_for_weighted,
        entry_zone_validation=entry_zone_validation,
        regime_data=regime_data,
        candle_confirmed=candle_conf_eval,
        risk_plan_valid=risk_plan_valid,
        spread_ok=spread_ok,
        extra_blockers=extra_rej_blockers,
    )

    # Build structured confirming/conflicting partition & Why Generated / Why Rejected rationale
    target_dir = "BULLISH" if signal_side == "BUY" else ("BEARISH" if signal_side == "SELL" else "NEUTRAL")
    strat_partition = summarize_strategy_conflicts(weighted_eval["strategies"], target_dir)

    why_generated: List[str] = []
    why_rejected: List[str] = []
    if signal_side in ("BUY", "SELL"):
        why_generated = list(active_factors)
        if mtf_data.get("summary"):
            why_generated.append(f"[MTF HIERARCHY] {mtf_data['summary']}")
        if regime_data.get("regime"):
            why_generated.append(f"[MARKET REGIME] {regime_data['regime']} (Volatility: {regime_data.get('volatility_condition')})")
        if weighted_eval.get("correlation_adjustments"):
            why_generated.append(f"[CORRELATION GUARD] {'; '.join(weighted_eval['correlation_adjustments'])}")
    else:
        seen_r = set()
        for r in trade_eligibility.get("rejection_reasons") or []:
            if r and r not in seen_r:
                seen_r.add(r)
                why_rejected.append(r)
        for f in active_factors:
            if any(tag in f for tag in ("VETO", "GUARD", "OBSTACLE", "CONFLICT")) and f not in seen_r:
                # Filter out opposite-side noise relative to eval_side_ctx
                if eval_side_ctx == "BUY" and "SELL blocked" in f or eval_side_ctx == "BUY" and "SELL prohibited" in f:
                    continue
                if eval_side_ctx == "SELL" and "BUY blocked" in f or eval_side_ctx == "SELL" and "BUY prohibited" in f:
                    continue
                seen_r.add(f)
                why_rejected.append(f)
        if regime_data.get("is_ranging"):
            reg_msg = f"[REGIME FILTER] {regime_data['regime']} active: raised confluence floor to {score_floor}% to avoid sideways whipsaws."
            if reg_msg not in seen_r:
                seen_r.add(reg_msg)
                why_rejected.append(reg_msg)
        for conf_msg in (mtf_data.get("conflicts") or []):
            cm = f"[MTF CONFLICT] {conf_msg}"
            if cm not in seen_r:
                seen_r.add(cm)
                why_rejected.append(cm)
        # Ensure ENTRY VALIDATION message strictly agrees with centralized entry_zone_validation!
        ez_stat = entry_zone_validation["status"]
        if ez_stat == "OUTSIDE ENTRY ZONE":
            ez_msg = "[ENTRY VALIDATION] Price is OUTSIDE ENTRY ZONE (between valid Demand/Supply/OB/FVG/OTE levels)."
        else:
            ez_msg = (
                f"[ENTRY VALIDATION] Price is {ez_stat} ({entry_zone_validation.get('primary_zone')}), "
                f"status={trade_eligibility['status']} (eligibility {trade_eligibility['eligibility_score']}%)."
            )
        if ez_msg not in seen_r:
            why_rejected.append(ez_msg)

    # Synchronize top-level is_in_entry_zone strictly with entry_zone_validation snapshot
    if signal_side == "BUY":
        final_in_zone = bool(in_bullish_entry_zone or entry_zone_validation.get("inside_bullish_zone"))
    elif signal_side == "SELL":
        final_in_zone = bool(in_bearish_entry_zone or entry_zone_validation.get("inside_bearish_zone"))
    else:
        final_in_zone = bool(entry_zone_validation.get("is_inside_any_zone"))

    buy_diag_reasons = list(shared_blockers) + list(bull_blockers)
    sell_diag_reasons = list(shared_blockers) + list(bear_blockers)
    if signal_side == "NEUTRAL":
        if use_precision_engine:
            for pr in precision_rej_reasons:
                if "SELL" in pr and "BUY" not in pr:
                    sell_diag_reasons.append(pr)
                elif "BUY" in pr and "SELL" not in pr:
                    buy_diag_reasons.append(pr)
                else:
                    buy_diag_reasons.append(pr)
                    sell_diag_reasons.append(pr)
        if not bull_entry_ready:
            if dual_ctx.get("is_overextended_bull"):
                buy_diag_reasons.append(f"Move overextended (+{dual_ctx['extension_ema20_atr']}x ATR above EMA-20)")
            elif not candle_bull_conf:
                buy_diag_reasons.append("Bullish entry confirmation missing")
            elif not (in_bullish_entry_zone or entry_zone_validation.get("inside_bullish_zone")):
                buy_diag_reasons.append("Price outside valid bullish entry zone")
        if not bear_entry_ready:
            if dual_ctx.get("is_overextended_bear"):
                sell_diag_reasons.append(f"Move overextended ({dual_ctx['extension_ema20_atr']}x ATR below EMA-20)")
            elif not candle_bear_conf:
                sell_diag_reasons.append("Bearish entry confirmation missing")
            elif not (in_bearish_entry_zone or entry_zone_validation.get("inside_bearish_zone")):
                sell_diag_reasons.append("Price outside valid bearish entry zone")
        if not buy_sl_ok:
            buy_diag_reasons.insert(0, f"SL rejected: {buy_sl_status}")
        if not sell_sl_ok:
            sell_diag_reasons.insert(0, f"SL rejected: {sell_sl_status}")

    buy_entry_diag = (
        "Confirmed"
        if bull_entry_ready
        else ("Zone active, awaiting close" if (in_bullish_entry_zone or entry_zone_validation.get("inside_bullish_zone")) else "Missing / Outside Zone")
    )
    sell_entry_diag = (
        "Confirmed"
        if bear_entry_ready
        else ("Zone active, awaiting close" if (in_bearish_entry_zone or entry_zone_validation.get("inside_bearish_zone")) else "Missing / Outside Zone")
    )

    rejection_diagnostics = build_signal_rejection_diagnostics(
        signal_side=signal_side,
        market_direction=htf_trend,
        regime_data=regime_data,
        mtf_data=mtf_data,
        smc_data=smc_data,
        liq_data=liq_for_weighted,
        dual_ctx=dual_ctx,
        dual_scores=dual_scores,
        buy_reasons=buy_diag_reasons,
        sell_reasons=sell_diag_reasons,
        buy_sl_valid=buy_sl_status,
        sell_sl_valid=sell_sl_status,
        buy_entry_status=buy_entry_diag,
        sell_entry_status=sell_entry_diag,
    )

    return {
        "symbol": canon,
        "action": signal_side,
        "strategy_type": selected_strategy_type,
        "signal_quality": signal_quality,
        "entry_mode": entry_mode_clean,
        "grade": grade,
        "confluence_score": confluence_score,
        "dual_scores": dual_scores,
        "dual_context": dual_ctx,
        "profile_used": profile["profile_name"],
        "rejection_diagnostics": rejection_diagnostics,
        "trade_eligibility": trade_eligibility,
        "entry_zone_validation": entry_zone_validation,
        "bullish_score": bullish_score,
        "bearish_score": bearish_score,
        "weighted_bullish_score": weighted_eval["weighted_bullish_score"],
        "weighted_bearish_score": weighted_eval["weighted_bearish_score"],
        "weights": weighted_eval["weights"],
        "correlation_adjustments": weighted_eval["correlation_adjustments"],
        "correlation_discount_total": weighted_eval["correlation_discount_total"],
        "timeframe": interval,
        "htf_trend": htf_trend,
        "mtf": mtf_data,
        "regime": regime_data,
        "strategy_breakdown": weighted_eval["strategies"],
        "confirming_strategies": strat_partition["confirming"],
        "conflicting_strategies": strat_partition["conflicting"],
        "neutral_strategies": strat_partition["neutral"],
        "why_generated": why_generated,
        "why_rejected": why_rejected,
        "invalidation_level": setup_invalidation_level if signal_side in ("BUY", "SELL") else None,
        "signal_expiration_minutes": 90,
        "current_price": current_price,
        "is_in_entry_zone": final_in_zone,
        "active_entry_zone": active_entry_zone,
        "bullish_entry_zones": bullish_entry_zones,
        "bearish_entry_zones": bearish_entry_zones,
        "position_sizing": position_sizing,
        "execution_plan": {
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "setup_invalidation_level": setup_invalidation_level if signal_side in ("BUY", "SELL") else None,
            "take_profit_1": take_profit_1,
            "take_profit_2": take_profit_2,
            "take_profit_3": take_profit_3,
            "risk_dist": risk_dist if signal_side in ("BUY", "SELL") else None,
            "risk_pips": risk_pips,
            "reward_pips_tp1": reward_pips_tp1,
            "reward_pips_tp2": reward_pips_tp2,
            "reward_pips_tp3": reward_pips_tp3,
            "rr_ratio_tp1": rr_tp1,
            "rr_ratio_tp2": rr_tp2,
            "rr_ratio_tp3": rr_tp3,
            "lot_size": (position_sizing or {}).get("lot_size") if position_sizing else None,
            "max_loss_usd": (position_sizing or {}).get("max_loss_usd") if position_sizing else None,
            "priority_target": "TP1 (2.0R Baseline)",
            "liquidity_target_bsl": liq_for_weighted.get("bsl_target"),
            "liquidity_target_ssl": liq_for_weighted.get("ssl_target"),
        },
        "confluence_factors": active_factors,
        "components": {
            "smc": smc_data,
            "fibonacci": fib_data,
            "liquidity": liq_for_weighted,
            "ict": ict_data,
            "divergence": div_data,
            "mtf": mtf_data,
            "regime": regime_data,
        },
        "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
        "timestamp_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
    }


def scan_all_pairs_confluence(
    interval: str = "5m",
    pairs: Optional[List[str]] = None,
    offline_data: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Scans all major Forex pairs and Gold (XAU/USD) for institutional confluence setups.
    Returns list sorted by highest confluence score.
    """
    if pairs is None:
        pairs = MAJOR_PAIRS

    results = []
    for sym in pairs:
        try:
            chart = fetch_chart(symbol=sym, interval=interval, range_period="2d", offline_data=offline_data)
            candles = chart.get("candles", [])
            if candles:
                sig = evaluate_confluence_signal(symbol=sym, candles=candles, interval=interval, offline_data=offline_data)
                comps = sig.get("components", {})
                smc_c = comps.get("smc", {})
                fib_c = comps.get("fibonacci", {})
                liq_c = comps.get("liquidity", {})
                ict_c = comps.get("ict", {})
                kz_info = (ict_c.get("killzones") or {})

                # Enrich with direct summary attributes for dashboard scanner table
                sig["price"] = sig.get("current_price") or (candles[-1]["close"] if candles else None)
                sig["trend"] = smc_c.get("trend", "NEUTRAL")
                bos_obj = (smc_c.get("structure") or {}).get("latest_bos")
                choch_obj = (smc_c.get("structure") or {}).get("latest_choch")
                sig["bos_choch"] = (
                    f"BOS: {bos_obj['price']}" if bos_obj else (
                        f"CHoCH: {choch_obj['price']}" if choch_obj else "Normal Range"
                    )
                )
                sweeps = (liq_c.get("sweeps") or {})
                if sweeps.get("has_bullish_sweep"):
                    sig["liquidity_state"] = "SSL SWEPT (SOUP)"
                elif sweeps.get("has_bearish_sweep"):
                    sig["liquidity_state"] = "BSL SWEPT (SOUP)"
                else:
                    sig["liquidity_state"] = "POOLS MAPPED"

                sig["zone"] = fib_c.get("zone", "EQUILIBRIUM")
                sig["in_ote"] = fib_c.get("in_ote_zone", False)

                akz = kz_info.get("active_killzones", [])
                sig["killzone"] = akz[0]["name"] if akz else "Off-Peak"
                sig["is_killzone"] = kz_info.get("is_killzone_active", False)
                sig["is_silver_bullet"] = kz_info.get("is_silver_bullet_active", False)

                results.append(sig)
        except Exception as e:
            results.append({
                "symbol": sym,
                "action": "NO SIGNAL",
                "grade": "N/A",
                "confluence_score": 0,
                "reason": str(e),
                "trend": "NEUTRAL",
                "zone": "EQUILIBRIUM",
                "liquidity_state": "POOLS MAPPED",
                "killzone": "Off-Peak",
                "is_killzone": False,
                "is_silver_bullet": False,
            })

    results.sort(key=lambda x: x.get("confluence_score", 0), reverse=True)
    return results
