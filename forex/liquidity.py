"""Liquidity Pools & Stop-Loss Hunt (Turtle Soup) Engine.

Identifies:
- Buy-Side Liquidity (BSL): Resting stops above Equal Highs (EQH), Session Highs, Swing Highs.
- Sell-Side Liquidity (SSL): Resting stops below Equal Lows (EQL), Session Lows, Swing Lows.
- Liquidity Sweeps / Stop-Loss Hunts (Turtle Soup):
  Price wicks beyond liquidity levels to trigger retail stops, then closes back inside,
  setting up high-probability institutional reversals.

Standard library only, Python 3.8+ compatible.
"""

from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime, timezone
from .pairs import to_pips, from_pips, get_pair_info
from .profiles import get_instrument_profile


def find_equal_highs_and_lows(
    candles: List[Dict[str, Any]],
    symbol: str,
    pip_tolerance: Optional[float] = None,
    lookback: int = 40,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Find Equal Highs (EQH) and Equal Lows (EQL) within pip_tolerance.
    These act as liquidity magnets for stop hunts.
    """
    if pip_tolerance is None:
        prof = get_instrument_profile(symbol)
        pip_tolerance = float(prof.get("eq_tolerance_pips", 3.0))

    if len(candles) < 10:
        return {"eqh": [], "eql": []}

    subset = candles[-lookback:]
    eqh_list = []
    eql_list = []

    # Check pairs of local peaks and troughs
    for i in range(len(subset) - 2):
        for j in range(i + 3, len(subset)):
            # Check high equality
            diff_pips_h = abs(to_pips(symbol, subset[i]["high"] - subset[j]["high"]))
            if diff_pips_h <= pip_tolerance:
                eqh_list.append({
                    "price": round((subset[i]["high"] + subset[j]["high"]) / 2.0, 5),
                    "pips_diff": round(diff_pips_h, 1),
                    "indices": (i, j),
                    "type": "EQH",
                    "description": f"Equal Highs (BSL) within {diff_pips_h:.1f} pips",
                })

            # Check low equality
            diff_pips_l = abs(to_pips(symbol, subset[i]["low"] - subset[j]["low"]))
            if diff_pips_l <= pip_tolerance:
                eql_list.append({
                    "price": round((subset[i]["low"] + subset[j]["low"]) / 2.0, 5),
                    "pips_diff": round(diff_pips_l, 1),
                    "indices": (i, j),
                    "type": "EQL",
                    "description": f"Equal Lows (SSL) within {diff_pips_l:.1f} pips",
                })

    # Deduplicate close clusters
    dedup_eqh = []
    for h in eqh_list:
        if not any(abs(to_pips(symbol, h["price"] - x["price"])) < pip_tolerance for x in dedup_eqh):
            dedup_eqh.append(h)

    dedup_eql = []
    for l in eql_list:
        if not any(abs(to_pips(symbol, l["price"] - x["price"])) < pip_tolerance for x in dedup_eql):
            dedup_eql.append(l)

    return {
        "eqh": dedup_eqh[-3:],
        "eql": dedup_eql[-3:],
    }


def detect_liquidity_sweeps(
    candles: List[Dict[str, Any]],
    symbol: str,
    key_levels: Optional[List[Dict[str, Any]]] = None,
    lookback_bars: int = 30,
) -> Dict[str, Any]:
    """
    Detects Liquidity Sweeps / Stop-Loss Hunts (Turtle Soup pattern):
    - Bullish Liquidity Sweep (SSL Hunt):
      Price wicks below a key low (SSL / Asian Low / Equal Lows), triggering stops,
      but the candle CLOSES back above that key low, followed by bullish momentum.
    - Bearish Liquidity Sweep (BSL Hunt):
      Price wicks above a key high (BSL / Asian High / Equal Highs), triggering breakout buys/stops,
      but the candle CLOSES back below that key high, followed by bearish momentum.
    """
    if len(candles) < 5:
        return {
            "recent_sweeps": [],
            "latest_sweep": None,
            "has_bullish_sweep": False,
            "has_bearish_sweep": False,
        }

    n = len(candles)
    start_idx = max(5, n - lookback_bars)
    sweeps = []

    # Gather swing high/low levels as reference liquidity pools
    levels_to_test = []
    if key_levels:
        levels_to_test.extend(key_levels)

    # Derive local high/low levels (3-bar fractal wings on >= 50-bar history to filter 1-bar micro-noise)
    wing = 3 if (n >= 50 and not key_levels) else 1
    for i in range(max(wing, start_idx - 5), n - wing):
        if wing == 3:
            is_hi = all(candles[i]["high"] > candles[i - w]["high"] and candles[i]["high"] > candles[i + w]["high"] for w in (1, 2, 3))
            is_lo = all(candles[i]["low"] < candles[i - w]["low"] and candles[i]["low"] < candles[i + w]["low"] for w in (1, 2, 3))
        else:
            is_hi = candles[i]["high"] > candles[i - 1]["high"] and candles[i]["high"] > candles[i + 1]["high"]
            is_lo = candles[i]["low"] < candles[i - 1]["low"] and candles[i]["low"] < candles[i + 1]["low"]
        if is_hi:
            levels_to_test.append({"type": "BSL", "price": candles[i]["high"], "index": i})
        if is_lo:
            levels_to_test.append({"type": "SSL", "price": candles[i]["low"], "index": i})

    # Instrument-aware minimum sweep depth when scanning full market structure
    prof_sw = get_instrument_profile(symbol or "XAU/USD")
    if key_levels or n < 50:
        min_sweep_pips = 0.5
    else:
        min_sweep_pips = float(prof_sw.get("min_sweep_pips", 1.5))
    min_sep = 2 if (n >= 50 and not key_levels) else 1

    # Compute trailing ATR for sweep displacement confirmation
    atr_bars = [max(c["high"] - c["low"], 1e-6) for c in candles[-14:]]
    atr_ref = (sum(atr_bars) / max(1, len(atr_bars))) if atr_bars else 1e-5
    if atr_ref <= 0:
        atr_ref = 1e-5

    # Test recent candles (last 10 candles) for sweep patterns & false breakouts
    test_range = range(max(start_idx, n - 10), n)
    false_breakouts: List[Dict[str, Any]] = []

    for i in test_range:
        c = candles[i]
        c_open = c.get("open", c["close"])
        c_close = c["close"]
        c_high = c["high"]
        c_low = c["low"]

        c_rng = max(1e-6, c_high - c_low)
        c_body = abs(c_close - c_open)
        upper_wick_ratio = (c_high - max(c_open, c_close)) / c_rng
        lower_wick_ratio = (min(c_open, c_close) - c_low) / c_rng

        for lvl in levels_to_test:
            if lvl["type"] in ("BSL", "EQH", "HIGH", "PDH") and lvl["index"] < i - min_sep:
                ref_price = lvl["price"]
                # Condition: High broke above reference, and candle RECLAIMED inside BELOW reference
                if c_high > ref_price and c_close < ref_price:
                    sweep_pips = to_pips(symbol, c_high - ref_price)
                    reclaim_confirmed = (upper_wick_ratio >= 0.30) or (c_close < c_open)
                    # Check displacement confirmation on sweep bar or next 1-3 bars
                    sweep_bar_disp = (c_close < c_open) and (c_body >= atr_ref * 0.40)
                    followup_disp = any(
                        (candles[k]["close"] < candles[k]["open"])
                        and (candles[k]["close"] <= c_low or (c_close - candles[k]["close"]) >= atr_ref * 0.45)
                        for k in range(i + 1, min(n, i + 4))
                    )
                    displacement_confirmed = bool(sweep_bar_disp or followup_disp)
                    if sweep_pips >= min_sweep_pips:  # meaningful sweep
                        sweeps.append({
                            "type": "BEARISH_BSL_SWEEP",
                            "sentiment": "BEARISH",
                            "level_price": ref_price,
                            "high_wick": c_high,
                            "close_price": c_close,
                            "sweep_pips": round(sweep_pips, 1),
                            "rejection_wick_ratio": round(upper_wick_ratio, 2),
                            "reclaim_confirmed": reclaim_confirmed,
                            "displacement_confirmed": displacement_confirmed,
                            "requires_structure_confirmation": True,
                            "status": "CONFIRMED_RECLAIM_DISPLACED" if (reclaim_confirmed and displacement_confirmed) else "SWEEP_RECLAIM_PENDING_STRUCTURE",
                            "candle_index": i,
                            "timestamp": c.get("timestamp"),
                            "description": f"Buy-Side Liquidity swept by {sweep_pips:.1f} pips at {ref_price} (Stop Hunt / Reclaim)",
                        })
                        if not displacement_confirmed:
                            false_breakouts.append({
                                "type": "FALSE_BULL_BREAKOUT_BSL_SWEEP",
                                "level": ref_price,
                                "wick_extreme": c_high,
                                "close": c_close,
                                "index": i,
                            })

            # Check SSL Sweeps (Bullish Turtle Soup)
            if lvl["type"] in ("SSL", "EQL", "LOW", "PDL") and lvl["index"] < i - min_sep:
                ref_price = lvl["price"]
                # Condition: Low broke below reference, and candle RECLAIMED inside ABOVE reference
                if c_low < ref_price and c_close > ref_price:
                    sweep_pips = to_pips(symbol, ref_price - c_low)
                    reclaim_confirmed = (lower_wick_ratio >= 0.30) or (c_close > c_open)
                    sweep_bar_disp = (c_close > c_open) and (c_body >= atr_ref * 0.40)
                    followup_disp = any(
                        (candles[k]["close"] > candles[k]["open"])
                        and (candles[k]["close"] >= c_high or (candles[k]["close"] - c_close) >= atr_ref * 0.45)
                        for k in range(i + 1, min(n, i + 4))
                    )
                    displacement_confirmed = bool(sweep_bar_disp or followup_disp)
                    if sweep_pips >= min_sweep_pips:
                        sweeps.append({
                            "type": "BULLISH_SSL_SWEEP",
                            "sentiment": "BULLISH",
                            "level_price": ref_price,
                            "low_wick": c_low,
                            "close_price": c_close,
                            "sweep_pips": round(sweep_pips, 1),
                            "rejection_wick_ratio": round(lower_wick_ratio, 2),
                            "reclaim_confirmed": reclaim_confirmed,
                            "displacement_confirmed": displacement_confirmed,
                            "requires_structure_confirmation": True,
                            "status": "CONFIRMED_RECLAIM_DISPLACED" if (reclaim_confirmed and displacement_confirmed) else "SWEEP_RECLAIM_PENDING_STRUCTURE",
                            "candle_index": i,
                            "timestamp": c.get("timestamp"),
                            "description": f"Sell-Side Liquidity swept by {sweep_pips:.1f} pips at {ref_price} (Stop Hunt / Reclaim)",
                        })
                        if not displacement_confirmed:
                            false_breakouts.append({
                                "type": "FALSE_BEAR_BREAKOUT_SSL_SWEEP",
                                "level": ref_price,
                                "wick_extreme": c_low,
                                "close": c_close,
                                "index": i,
                            })

    latest_sweep = sweeps[-1] if sweeps else None
    has_bullish = any(s["sentiment"] == "BULLISH" for s in sweeps[-3:])
    has_bearish = any(s["sentiment"] == "BEARISH" for s in sweeps[-3:])

    return {
        "recent_sweeps": sweeps[-5:],
        "latest_sweep": latest_sweep,
        "has_bullish_sweep": has_bullish,
        "has_bearish_sweep": has_bearish,
        "false_breakouts": false_breakouts[-5:],
    }


def compute_session_and_daily_levels(candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Derive Previous Day High/Low (PDH/PDL) and Prior Session High/Low from OHLCV history."""
    if not candles:
        return {"pdh": None, "pdl": None, "prev_session_high": None, "prev_session_low": None}

    by_day: Dict[str, List[Dict[str, Any]]] = {}
    for c in candles:
        ts = int(c.get("timestamp") or c.get("time") or 0)
        if ts <= 0:
            continue
        day_key = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        by_day.setdefault(day_key, []).append(c)

    sorted_days = sorted(by_day.keys())
    pdh = None
    pdl = None
    if len(sorted_days) >= 2:
        prev_day = by_day[sorted_days[-2]]
        pdh = max(c["high"] for c in prev_day)
        pdl = min(c["low"] for c in prev_day)

    # Prior session window (~20 to 40 bars prior to current 15-bar window)
    prev_win = candles[-45:-15] if len(candles) >= 35 else candles[: max(1, len(candles) // 2)]
    prev_sess_h = max(c["high"] for c in prev_win) if prev_win else None
    prev_sess_l = min(c["low"] for c in prev_win) if prev_win else None

    return {
        "pdh": round(pdh, 5) if pdh is not None else None,
        "pdl": round(pdl, 5) if pdl is not None else None,
        "prev_session_high": round(prev_sess_h, 5) if prev_sess_h is not None else None,
        "prev_session_low": round(prev_sess_l, 5) if prev_sess_l is not None else None,
    }


def analyze_liquidity(
    candles: List[Dict[str, Any]],
    symbol: str,
    asian_range: Optional[Dict[str, Any]] = None,
    current_price: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Comprehensive liquidity pools, stop hunt, and liquidity heatmap analysis.
    """
    if not candles:
        return {"status": "NO_DATA"}

    live_price = float(current_price if current_price is not None else candles[-1]["close"])
    eq_pools = find_equal_highs_and_lows(candles, symbol)
    daily_levels = compute_session_and_daily_levels(candles)

    # Key external liquidity levels
    key_levels = []
    for eqh in eq_pools["eqh"]:
        key_levels.append({"type": "EQH", "price": eqh["price"], "index": eqh["indices"][1]})
    for eql in eq_pools["eql"]:
        key_levels.append({"type": "EQL", "price": eql["price"], "index": eql["indices"][1]})

    if asian_range:
        if asian_range.get("asian_high"):
            key_levels.append({"type": "BSL", "price": asian_range["asian_high"], "index": 0})
        if asian_range.get("asian_low"):
            key_levels.append({"type": "SSL", "price": asian_range["asian_low"], "index": 0})
    if daily_levels.get("pdh"):
        key_levels.append({"type": "PDH", "price": daily_levels["pdh"], "index": 0})
    if daily_levels.get("pdl"):
        key_levels.append({"type": "PDL", "price": daily_levels["pdl"], "index": 0})

    sweep_analysis = detect_liquidity_sweeps(candles, symbol, key_levels=key_levels)

    # Distances to nearest BSL and SSL pools
    highs = [c["high"] for c in candles[-30:]]
    lows = [c["low"] for c in candles[-30:]]

    bsl_pool = max(highs) if highs else live_price
    ssl_pool = min(lows) if lows else live_price

    dist_bsl_pips = to_pips(symbol, max(0.0, bsl_pool - live_price))
    dist_ssl_pips = to_pips(symbol, max(0.0, live_price - ssl_pool))

    heatmap = compute_liquidity_heatmap(
        candles=candles,
        symbol=symbol,
        current_price=live_price,
        asian_range=asian_range,
        eq_pools=eq_pools,
        daily_levels=daily_levels,
    )

    return {
        "status": "OK",
        "current_price": live_price,
        "bsl_target": round(bsl_pool, 5),
        "ssl_target": round(ssl_pool, 5),
        "dist_bsl_pips": round(dist_bsl_pips, 1),
        "dist_ssl_pips": round(dist_ssl_pips, 1),
        "equal_highs": eq_pools["eqh"],
        "equal_lows": eq_pools["eql"],
        "daily_and_session_levels": daily_levels,
        "sweeps": sweep_analysis,
        "heatmap": heatmap,
    }


def compute_liquidity_heatmap(
    candles: List[Dict[str, Any]],
    symbol: str,
    current_price: Optional[float] = None,
    asian_range: Optional[Dict[str, Any]] = None,
    eq_pools: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    num_bins: int = 24,
    daily_levels: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Computes an institutional Liquidity Heatmap across recent price levels.

    Clusters resting Buy-Side Liquidity (BSL above price) and Sell-Side Liquidity
    (SSL below price) using swing pivots, Equal Highs/Lows, session ranges,
    wick rejections, relative volume weighting, and key psychological levels
    tuned for Gold (XAU/USD), Bitcoin (BTC/USD), and FX pairs.
    """
    if not candles:
        return {
            "status": "NO_DATA",
            "bands": [],
            "hottest_bsl": None,
            "hottest_ssl": None,
            "top_bsl_clusters": [],
            "top_ssl_clusters": [],
            "magnet_bias": "BALANCED",
            "magnet_target": current_price,
            "total_bsl_heat": 0,
            "total_ssl_heat": 0,
            "imbalance_pct": 0.0,
        }

    subset = candles[-80:]
    live_p = float(current_price if current_price is not None else subset[-1]["close"])
    is_btc = "BTC" in symbol
    is_gold = "XAU" in symbol
    decimals = 2 if (is_btc or is_gold or "JPY" in symbol) else 5

    raw_low = min(c["low"] for c in subset)
    raw_high = max(c["high"] for c in subset)
    span = max(raw_high - raw_low, from_pips(symbol, 20.0))
    pad = span * 0.06
    range_low = min(raw_low, live_p) - pad
    range_high = max(raw_high, live_p) + pad
    total_span = max(range_high - range_low, from_pips(symbol, 10.0))
    bins = max(8, min(40, int(num_bins)))
    bin_size = total_span / bins

    avg_vol = sum(max(1.0, float(c.get("volume") or 1.0)) for c in subset) / max(1, len(subset))
    raw_scores = [0.0] * bins
    touch_counts = [0] * bins
    vol_scores = [0.0] * bins

    def _bin_index(price: float) -> int:
        idx = int((price - range_low) / bin_size)
        return max(0, min(bins - 1, idx))

    def _add_heat(price: float, weight: float, vol_w: float = 1.0, is_touch: bool = True) -> None:
        if price < range_low or price > range_high:
            return
        idx = _bin_index(price)
        raw_scores[idx] += weight
        vol_scores[idx] += weight * vol_w
        if is_touch:
            touch_counts[idx] += 1
        if idx - 1 >= 0:
            raw_scores[idx - 1] += weight * 0.25
        if idx + 1 < bins:
            raw_scores[idx + 1] += weight * 0.25

    n = len(subset)
    for i, c in enumerate(subset):
        vol = max(1.0, float(c.get("volume") or avg_vol))
        vol_w = min(2.5, max(0.6, vol / avg_vol)) if avg_vol > 0 else 1.0
        recency_w = 0.75 + 0.5 * (i / max(1, n - 1))

        # High and Low liquidity resting ticks (weighted by volume and recency)
        _add_heat(float(c["high"]), 1.1 * vol_w * recency_w, vol_w=vol_w, is_touch=True)
        _add_heat(float(c["low"]), 1.1 * vol_w * recency_w, vol_w=vol_w, is_touch=True)

        # Swing High / Swing Low pivot stop clusters
        if 1 <= i < n - 1:
            if c["high"] > subset[i - 1]["high"] and c["high"] > subset[i + 1]["high"]:
                _add_heat(float(c["high"]), 3.8 * vol_w * recency_w, vol_w=vol_w, is_touch=False)
            if c["low"] < subset[i - 1]["low"] and c["low"] < subset[i + 1]["low"]:
                _add_heat(float(c["low"]), 3.8 * vol_w * recency_w, vol_w=vol_w, is_touch=False)

    # Equal Highs / Equal Lows high-density pool boost
    if eq_pools is None:
        eq_pools = find_equal_highs_and_lows(subset, symbol)
    for eqh in (eq_pools.get("eqh") or []):
        _add_heat(float(eqh["price"]), 5.5, vol_w=1.5, is_touch=False)
    for eql in (eq_pools.get("eql") or []):
        _add_heat(float(eql["price"]), 5.5, vol_w=1.5, is_touch=False)

    # Asian session high / low liquidity magnet boost
    if asian_range:
        if asian_range.get("asian_high"):
            _add_heat(float(asian_range["asian_high"]), 4.2, vol_w=1.4, is_touch=False)
        if asian_range.get("asian_low"):
            _add_heat(float(asian_range["asian_low"]), 4.2, vol_w=1.4, is_touch=False)

    # Previous Day High / Low (PDH/PDL) & Prior Session Levels Boost
    if daily_levels is None:
        daily_levels = compute_session_and_daily_levels(candles)
    if daily_levels.get("pdh"):
        _add_heat(float(daily_levels["pdh"]), 4.8, vol_w=1.4, is_touch=False)
    if daily_levels.get("pdl"):
        _add_heat(float(daily_levels["pdl"]), 4.8, vol_w=1.4, is_touch=False)
    if daily_levels.get("prev_session_high"):
        _add_heat(float(daily_levels["prev_session_high"]), 3.0, vol_w=1.2, is_touch=False)
    if daily_levels.get("prev_session_low"):
        _add_heat(float(daily_levels["prev_session_low"]), 3.0, vol_w=1.2, is_touch=False)

    # Psychological round levels boost (Gold $10/$25, BTC $500/$1000)
    psych_step = 500.0 if is_btc else (10.0 if is_gold else (0.50 if "JPY" in symbol else 0.0050))
    for b_idx in range(bins):
        b_low = range_low + b_idx * bin_size
        b_high = b_low + bin_size
        first_mult = int(b_low / psych_step)
        for mult in (first_mult, first_mult + 1):
            lvl = mult * psych_step
            if b_low <= lvl <= b_high:
                raw_scores[b_idx] += 2.0
                break

    max_raw = max(raw_scores) if raw_scores else 1.0
    if max_raw <= 0:
        max_raw = 1.0

    bands: List[Dict[str, Any]] = []
    for b_idx in range(bins):
        b_low = range_low + b_idx * bin_size
        b_high = b_low + bin_size
        mid_p = (b_low + b_high) / 2.0
        intensity = int(round((raw_scores[b_idx] / max_raw) * 100.0))
        intensity = max(0, min(100, intensity))
        side = "BSL" if mid_p >= live_p else "SSL"
        if intensity >= 75:
            pool_type = "CRITICAL"
        elif intensity >= 50:
            pool_type = "HIGH"
        elif intensity >= 25:
            pool_type = "MEDIUM"
        else:
            pool_type = "LOW"

        dist_pips = round(to_pips(symbol, abs(mid_p - live_p)), 1)
        bands.append({
            "price_low": round(b_low, decimals),
            "price_high": round(b_high, decimals),
            "mid_price": round(mid_p, decimals),
            "intensity": intensity,
            "side": side,
            "pool_type": pool_type,
            "touches": touch_counts[b_idx],
            "volume_score": round(vol_scores[b_idx], 2),
            "distance_pips": dist_pips,
        })

    bsl_bands = [b for b in bands if b["side"] == "BSL"]
    ssl_bands = [b for b in bands if b["side"] == "SSL"]

    hottest_bsl = max(bsl_bands, key=lambda b: (b["intensity"], -b["distance_pips"])) if bsl_bands else None
    hottest_ssl = max(ssl_bands, key=lambda b: (b["intensity"], -b["distance_pips"])) if ssl_bands else None

    top_bsl_clusters = sorted(
        [b for b in bsl_bands if b["intensity"] >= 20],
        key=lambda b: b["intensity"],
        reverse=True,
    )[:3]
    top_ssl_clusters = sorted(
        [b for b in ssl_bands if b["intensity"] >= 20],
        key=lambda b: b["intensity"],
        reverse=True,
    )[:3]

    total_bsl_heat = int(round(
        sum(b["intensity"] for b in top_bsl_clusters) / max(1, len(top_bsl_clusters))
    )) if top_bsl_clusters else 0
    total_ssl_heat = int(round(
        sum(b["intensity"] for b in top_ssl_clusters) / max(1, len(top_ssl_clusters))
    )) if top_ssl_clusters else 0

    heat_sum = max(1, total_bsl_heat + total_ssl_heat)
    imbalance_pct = round(((total_bsl_heat - total_ssl_heat) / heat_sum) * 100.0, 1)

    if total_bsl_heat >= total_ssl_heat + 10 and hottest_bsl:
        magnet_bias = "BULLISH_MAGNET"
        magnet_target = hottest_bsl["mid_price"]
    elif total_ssl_heat >= total_bsl_heat + 10 and hottest_ssl:
        magnet_bias = "BEARISH_MAGNET"
        magnet_target = hottest_ssl["mid_price"]
    else:
        magnet_bias = "BALANCED"
        if hottest_bsl and hottest_ssl:
            magnet_target = hottest_bsl["mid_price"] if hottest_bsl["intensity"] >= hottest_ssl["intensity"] else hottest_ssl["mid_price"]
        elif hottest_bsl:
            magnet_target = hottest_bsl["mid_price"]
        elif hottest_ssl:
            magnet_target = hottest_ssl["mid_price"]
        else:
            magnet_target = round(live_p, decimals)

    return {
        "status": "OK",
        "symbol": symbol,
        "current_price": round(live_p, decimals),
        "range_low": round(range_low, decimals),
        "range_high": round(range_high, decimals),
        "bin_size": round(bin_size, decimals),
        "bands": bands,
        "hottest_bsl": hottest_bsl,
        "hottest_ssl": hottest_ssl,
        "top_bsl_clusters": top_bsl_clusters,
        "top_ssl_clusters": top_ssl_clusters,
        "total_bsl_heat": total_bsl_heat,
        "total_ssl_heat": total_ssl_heat,
        "imbalance_pct": imbalance_pct,
        "magnet_bias": magnet_bias,
        "magnet_target": magnet_target,
        "pdh": daily_levels.get("pdh") if daily_levels else None,
        "pdl": daily_levels.get("pdl") if daily_levels else None,
        "data_type": "ESTIMATED_OHLCV_LIQUIDITY_PROXY",
        "is_real_orderbook": False,
        "methodology_note": (
            "Estimated OHLCV liquidity cluster proxy (swing pivots, Equal Highs/Lows, "
            "PDH/PDL, session extremes, volume weighting). Not exchange L2 order-book depth."
        ),
    }

