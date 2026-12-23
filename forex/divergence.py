"""RSI Hidden & Regular Divergence Detection Engine.

Detects:
1. Hidden Bullish Divergence (Trend Continuation in Uptrend):
   - Price makes a Higher Low (HL) while RSI makes a Lower Low (LL).
   - Signals institutional absorption and pullback completion for BUY continuation.
2. Hidden Bearish Divergence (Trend Continuation in Downtrend):
   - Price makes a Lower High (LH) while RSI makes a Higher High (HH).
   - Signals institutional distribution and bounce completion for SELL continuation.
3. Regular Bullish Divergence (Reversal Exhaustion):
   - Price makes a Lower Low (LL) while RSI makes a Higher Low (HL).
4. Regular Bearish Divergence (Reversal Exhaustion):
   - Price makes a Higher High (HH) while RSI makes a Lower High (LH).

Designed for Forex (XAU/USD Gold, BTC/USD, Major FX pairs) and SMC/ICT confluence.
Standard library only, Python 3.8+ compatible.
"""

from typing import Dict, List, Optional, Any, Tuple


def calculate_rsi(closes: List[float], period: int = 14) -> List[Optional[float]]:
    """
    Wilder's Relative Strength Index (RSI).
    Returns list of RSI values aligned with closes.
    """
    if len(closes) <= period:
        return [None] * len(closes)

    gains = []
    losses = []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))

    rsi: List[Optional[float]] = [None] * period
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    if avg_loss == 0:
        rsi.append(100.0)
    else:
        rs = avg_gain / avg_loss
        rsi.append(100.0 - (100.0 / (1.0 + rs)))

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            rsi.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi.append(round(100.0 - (100.0 / (1.0 + rs)), 2))

    return rsi


def calculate_stoch_rsi(
    closes: List[float],
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    """Compute smoothed Stochastic RSI (%K and %D) aligned with closes (non-repainting)."""
    rsis = calculate_rsi(closes, period=rsi_period)
    raw_k: List[Optional[float]] = [None] * len(closes)

    for i in range(len(rsis)):
        if i + 1 < stoch_period:
            continue
        win = [r for r in rsis[i + 1 - stoch_period : i + 1] if r is not None]
        if len(win) < max(4, stoch_period // 2) or rsis[i] is None:
            continue
        lo_r = min(win)
        hi_r = max(win)
        if hi_r - lo_r <= 1e-6:
            raw_k[i] = 50.0
        else:
            raw_k[i] = round(((rsis[i] - lo_r) / (hi_r - lo_r)) * 100.0, 2)

    k_vals: List[Optional[float]] = [None] * len(closes)
    for i in range(len(raw_k)):
        win_k = [v for v in raw_k[max(0, i + 1 - k_smooth) : i + 1] if v is not None]
        if win_k and raw_k[i] is not None:
            k_vals[i] = round(sum(win_k) / len(win_k), 2)

    d_vals: List[Optional[float]] = [None] * len(closes)
    for i in range(len(k_vals)):
        win_d = [v for v in k_vals[max(0, i + 1 - d_smooth) : i + 1] if v is not None]
        if win_d and k_vals[i] is not None:
            d_vals[i] = round(sum(win_d) / len(win_d), 2)

    return k_vals, d_vals


def find_divergence_swings(
    candles: List[Dict[str, Any]],
    rsis: List[Optional[float]],
    lookback: int = 2,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Identify local fractal swing highs and swing lows paired with RSI values.
    Returns (swing_highs, swing_lows).
    """
    swing_highs = []
    swing_lows = []
    n = len(candles)
    if n < lookback * 2 + 1:
        return swing_highs, swing_lows

    for i in range(lookback, n - lookback):
        c = candles[i]
        h = c.get("high", c.get("close", 0.0))
        l = c.get("low", c.get("close", 0.0))
        r = rsis[i] if i < len(rsis) else None

        if r is None:
            continue

        # Check Swing High
        is_sh = True
        has_strictly_lower = False
        for j in range(i - lookback, i + lookback + 1):
            if j != i:
                val = candles[j].get("high", candles[j].get("close", 0.0))
                if val > h:
                    is_sh = False
                    break
                if val < h:
                    has_strictly_lower = True
        if is_sh and has_strictly_lower:
            swing_highs.append({
                "index": i,
                "price": h,
                "rsi": r,
                "timestamp": c.get("timestamp"),
            })

        # Check Swing Low
        is_sl = True
        has_strictly_higher = False
        for j in range(i - lookback, i + lookback + 1):
            if j != i:
                val = candles[j].get("low", candles[j].get("close", 0.0))
                if val < l:
                    is_sl = False
                    break
                if val > l:
                    has_strictly_higher = True
        if is_sl and has_strictly_higher:
            swing_lows.append({
                "index": i,
                "price": l,
                "rsi": r,
                "timestamp": c.get("timestamp"),
            })

    return swing_highs, swing_lows


def detect_divergence(
    candles: List[Dict[str, Any]],
    rsis: Optional[List[Optional[float]]] = None,
    lookback: int = 2,
    min_bar_distance: int = 4,
    max_bar_distance: int = 35,
    max_recent_bars: int = 8,
) -> Dict[str, Any]:
    """
    Scans candles and RSI for Hidden & Regular Divergences.

    Returns structured analysis:
    - detected: bool
    - type: 'HIDDEN_BULLISH' | 'HIDDEN_BEARISH' | 'REGULAR_BULLISH' | 'REGULAR_BEARISH' | 'NONE'
    - bias: 'BUY' | 'SELL' | 'NEUTRAL'
    - description: Human readable summary
    - grade_boost: Confluence bonus points (+15 to +25)
    - details: Swing points and RSI values
    """
    if not candles or len(candles) < 20:
        return {
            "detected": False,
            "type": "NONE",
            "bias": "NEUTRAL",
            "role": "SUPPORTING_CONFIRMATION",
            "is_independent_trigger": False,
            "pivot_confirmed": False,
            "pivot_confirm_bars": lookback,
            "description": "Insufficient candle history for divergence analysis",
            "grade_boost": 0,
            "details": {},
        }

    closes = [c.get("close", 0.0) for c in candles]
    if rsis is None or len(rsis) != len(closes):
        rsis = calculate_rsi(closes, period=14)
    stoch_k, stoch_d = calculate_stoch_rsi(closes, rsi_period=14, stoch_period=14)
    curr_rsi = rsis[-1] if rsis and rsis[-1] is not None else 50.0
    curr_stoch_k = stoch_k[-1] if stoch_k and stoch_k[-1] is not None else None
    curr_stoch_d = stoch_d[-1] if stoch_d and stoch_d[-1] is not None else None

    stoch_cross_bull = bool(
        curr_stoch_k is not None and curr_stoch_d is not None and len(stoch_k) >= 2 and stoch_k[-2] is not None and stoch_d[-2] is not None
        and curr_stoch_k > curr_stoch_d and stoch_k[-2] <= stoch_d[-2] and curr_stoch_k < 55.0
    )
    stoch_cross_bear = bool(
        curr_stoch_k is not None and curr_stoch_d is not None and len(stoch_k) >= 2 and stoch_k[-2] is not None and stoch_d[-2] is not None
        and curr_stoch_k < curr_stoch_d and stoch_k[-2] >= stoch_d[-2] and curr_stoch_k > 45.0
    )

    swing_highs, swing_lows = find_divergence_swings(candles, rsis, lookback=lookback)
    n = len(candles)
    latest_index = n - 1

    def _enrich_div(res: Dict[str, Any]) -> Dict[str, Any]:
        res["rsi_current"] = round(float(curr_rsi), 2) if curr_rsi is not None else 50.0
        res["stoch_rsi_k"] = curr_stoch_k
        res["stoch_rsi_d"] = curr_stoch_d
        res["stoch_bullish_cross"] = stoch_cross_bull
        res["stoch_bearish_cross"] = stoch_cross_bear
        return res

    # 1. Check Hidden Bullish Divergence (Uptrend Continuation)
    # Price makes Higher Low (HL) while RSI makes Lower Low (LL)
    if len(swing_lows) >= 2:
        for i in range(len(swing_lows) - 1, 0, -1):
            curr_l = swing_lows[i]
            prev_l = swing_lows[i - 1]

            bars_ago = latest_index - curr_l["index"]
            distance = curr_l["index"] - prev_l["index"]

            if bars_ago <= max_recent_bars and min_bar_distance <= distance <= max_bar_distance:
                # Price Higher Low & RSI Lower Low
                if curr_l["price"] > prev_l["price"] and curr_l["rsi"] < prev_l["rsi"]:
                    return _enrich_div({
                        "detected": True,
                        "type": "HIDDEN_BULLISH",
                        "bias": "BUY",
                        "is_continuation": True,
                        "role": "SUPPORTING_CONFIRMATION",
                        "is_independent_trigger": False,
                        "pivot_confirmed": True,
                        "pivot_confirm_bars": lookback,
                        "description": (
                            f"Hidden Bullish Divergence (Price HL {curr_l['price']:.2f} > {prev_l['price']:.2f} "
                            f"vs RSI LL {curr_l['rsi']:.1f} < {prev_l['rsi']:.1f})  -  Trend Continuation"
                        ),
                        "grade_boost": 25,
                        "details": {
                            "category": "HIDDEN_BULLISH",
                            "price_prev": prev_l["price"],
                            "price_curr": curr_l["price"],
                            "rsi_prev": prev_l["rsi"],
                            "rsi_curr": curr_l["rsi"],
                            "bars_between": distance,
                            "bars_ago": bars_ago,
                        },
                    })

    # 2. Check Hidden Bearish Divergence (Downtrend Continuation)
    # Price makes Lower High (LH) while RSI makes Higher High (HH)
    if len(swing_highs) >= 2:
        for i in range(len(swing_highs) - 1, 0, -1):
            curr_h = swing_highs[i]
            prev_h = swing_highs[i - 1]

            bars_ago = latest_index - curr_h["index"]
            distance = curr_h["index"] - prev_h["index"]

            if bars_ago <= max_recent_bars and min_bar_distance <= distance <= max_bar_distance:
                # Price Lower High & RSI Higher High
                if curr_h["price"] < prev_h["price"] and curr_h["rsi"] > prev_h["rsi"]:
                    return _enrich_div({
                        "detected": True,
                        "type": "HIDDEN_BEARISH",
                        "bias": "SELL",
                        "is_continuation": True,
                        "role": "SUPPORTING_CONFIRMATION",
                        "is_independent_trigger": False,
                        "pivot_confirmed": True,
                        "pivot_confirm_bars": lookback,
                        "description": (
                            f"Hidden Bearish Divergence (Price LH {curr_h['price']:.2f} < {prev_h['price']:.2f} "
                            f"vs RSI HH {curr_h['rsi']:.1f} > {prev_h['rsi']:.1f})  -  Trend Continuation"
                        ),
                        "grade_boost": 25,
                        "details": {
                            "category": "HIDDEN_BEARISH",
                            "price_prev": prev_h["price"],
                            "price_curr": curr_h["price"],
                            "rsi_prev": prev_h["rsi"],
                            "rsi_curr": curr_h["rsi"],
                            "bars_between": distance,
                            "bars_ago": bars_ago,
                        },
                    })

    # 3. Check Regular Bullish Divergence (Reversal)
    # Price makes Lower Low (LL) while RSI makes Higher Low (HL)
    if len(swing_lows) >= 2:
        for i in range(len(swing_lows) - 1, 0, -1):
            curr_l = swing_lows[i]
            prev_l = swing_lows[i - 1]

            bars_ago = latest_index - curr_l["index"]
            distance = curr_l["index"] - prev_l["index"]

            if bars_ago <= max_recent_bars and min_bar_distance <= distance <= max_bar_distance:
                if curr_l["price"] < prev_l["price"] and curr_l["rsi"] > prev_l["rsi"]:
                    return _enrich_div({
                        "detected": True,
                        "type": "REGULAR_BULLISH",
                        "bias": "BUY",
                        "is_continuation": False,
                        "role": "SUPPORTING_CONFIRMATION",
                        "is_independent_trigger": False,
                        "pivot_confirmed": True,
                        "pivot_confirm_bars": lookback,
                        "description": (
                            f"Regular Bullish Divergence (Price LL {curr_l['price']:.2f} < {prev_l['price']:.2f} "
                            f"vs RSI HL {curr_l['rsi']:.1f} > {prev_l['rsi']:.1f})  -  Potential Reversal"
                        ),
                        "grade_boost": 15,
                        "details": {
                            "category": "REGULAR_BULLISH",
                            "price_prev": prev_l["price"],
                            "price_curr": curr_l["price"],
                            "rsi_prev": prev_l["rsi"],
                            "rsi_curr": curr_l["rsi"],
                            "bars_between": distance,
                            "bars_ago": bars_ago,
                        },
                    })

    # 4. Check Regular Bearish Divergence (Reversal)
    # Price makes Higher High (HH) while RSI makes Lower High (LH)
    if len(swing_highs) >= 2:
        for i in range(len(swing_highs) - 1, 0, -1):
            curr_h = swing_highs[i]
            prev_h = swing_highs[i - 1]

            bars_ago = latest_index - curr_h["index"]
            distance = curr_h["index"] - prev_h["index"]

            if bars_ago <= max_recent_bars and min_bar_distance <= distance <= max_bar_distance:
                if curr_h["price"] > prev_h["price"] and curr_h["rsi"] < prev_h["rsi"]:
                    return _enrich_div({
                        "detected": True,
                        "type": "REGULAR_BEARISH",
                        "bias": "SELL",
                        "is_continuation": False,
                        "role": "SUPPORTING_CONFIRMATION",
                        "is_independent_trigger": False,
                        "pivot_confirmed": True,
                        "pivot_confirm_bars": lookback,
                        "description": (
                            f"Regular Bearish Divergence (Price HH {curr_h['price']:.2f} > {prev_h['price']:.2f} "
                            f"vs RSI LH {curr_h['rsi']:.1f} < {prev_h['rsi']:.1f})  -  Potential Reversal"
                        ),
                        "grade_boost": 15,
                        "details": {
                            "category": "REGULAR_BEARISH",
                            "price_prev": prev_h["price"],
                            "price_curr": curr_h["price"],
                            "rsi_prev": prev_h["rsi"],
                            "rsi_curr": curr_h["rsi"],
                            "bars_between": distance,
                            "bars_ago": bars_ago,
                        },
                    })

    # 5. Stochastic RSI Reversal / Exhaustion Shift check when Stoch RSI swings diverge or turn from extremes
    if stoch_cross_bull and curr_stoch_k is not None and curr_stoch_k <= 35.0:
        return _enrich_div({
            "detected": True,
            "type": "STOCH_RSI_BULLISH_SHIFT",
            "bias": "BUY",
            "is_continuation": False,
            "role": "SUPPORTING_CONFIRMATION",
            "is_independent_trigger": False,
            "pivot_confirmed": True,
            "pivot_confirm_bars": lookback,
            "description": f"Stochastic RSI Oversold Bullish Cross (%K={curr_stoch_k:.1f} > %D={curr_stoch_d:.1f})",
            "grade_boost": 12,
            "details": {"category": "STOCH_RSI_BULLISH_SHIFT", "rsi_curr": curr_rsi, "stoch_k": curr_stoch_k, "stoch_d": curr_stoch_d},
        })
    if stoch_cross_bear and curr_stoch_k is not None and curr_stoch_k >= 65.0:
        return _enrich_div({
            "detected": True,
            "type": "STOCH_RSI_BEARISH_SHIFT",
            "bias": "SELL",
            "is_continuation": False,
            "role": "SUPPORTING_CONFIRMATION",
            "is_independent_trigger": False,
            "pivot_confirmed": True,
            "pivot_confirm_bars": lookback,
            "description": f"Stochastic RSI Overbought Bearish Cross (%K={curr_stoch_k:.1f} < %D={curr_stoch_d:.1f})",
            "grade_boost": 12,
            "details": {"category": "STOCH_RSI_BEARISH_SHIFT", "rsi_curr": curr_rsi, "stoch_k": curr_stoch_k, "stoch_d": curr_stoch_d},
        })

    return _enrich_div({
        "detected": False,
        "type": "NONE",
        "bias": "NEUTRAL",
        "role": "SUPPORTING_CONFIRMATION",
        "is_independent_trigger": False,
        "pivot_confirmed": False,
        "pivot_confirm_bars": lookback,
        "description": "No significant divergence detected",
        "grade_boost": 0,
        "details": {},
    })
