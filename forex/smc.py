"""Smart Money Concepts (SMC) Engine.

Analyzes:
- Swing Highs and Swing Lows (Fractal Structure)
- Break of Structure (BOS) and Change of Character (CHoCH)
- Institutional Order Blocks (Bullish Demand / Bearish Supply)
- Fair Value Gaps (FVG) / Imbalances (Bullish & Bearish)
- Premium vs. Discount Dealing Ranges

Standard library only, Python 3.8+ compatible.
"""

from typing import Dict, List, Optional, Any, Tuple


def find_swings(candles: List[Dict[str, Any]], lookback: int = 4) -> List[Dict[str, Any]]:
    """
    Find fractal swing highs and swing lows.
    Returns chronologically sorted list of swing points.
    """
    swings = []
    n = len(candles)
    if n < lookback * 2 + 1:
        return swings

    for i in range(lookback, n - lookback):
        c = candles[i]
        h = c["high"]
        l = c["low"]

        # Check Swing High
        is_sh = True
        for j in range(i - lookback, i + lookback + 1):
            if j != i and candles[j]["high"] >= h:
                is_sh = False
                break
        if is_sh:
            swings.append({
                "type": "HIGH",
                "price": h,
                "index": i,
                "timestamp": c.get("timestamp"),
                "candle": c,
            })

        # Check Swing Low
        is_sl = True
        for j in range(i - lookback, i + lookback + 1):
            if j != i and candles[j]["low"] <= l:
                is_sl = False
                break
        if is_sl:
            swings.append({
                "type": "LOW",
                "price": l,
                "index": i,
                "timestamp": c.get("timestamp"),
                "candle": c,
            })

    swings.sort(key=lambda x: x["index"])
    return swings


def detect_market_structure(
    candles: List[Dict[str, Any]],
    swings: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Detects Trend, Break of Structure (BOS), and Change of Character (CHoCH).
    Strict rule: Candle must CLOSE beyond the structural level (wick touches don't count).
    """
    highs = [s for s in swings if s["type"] == "HIGH"]
    lows = [s for s in swings if s["type"] == "LOW"]
    if len(swings) < 2 or not highs or not lows:
        return {
            "trend": "NEUTRAL",
            "bos": None,
            "choch": None,
            "mss": None,
            "latest_bos": None,
            "latest_choch": None,
            "latest_mss": None,
            "displacement_detected": False,
            "wick_only_breaks": [],
            "structure_points": [],
            "recent_events": [],
            "swing_labels": [],
        }

    events = []
    current_trend = "NEUTRAL"
    swing_labels = []

    # Analyze swing transitions
    if len(highs) >= 2 and len(lows) >= 2:
        prev_h = highs[-2]["price"]
        curr_h = highs[-1]["price"]
        prev_l = lows[-2]["price"]
        curr_l = lows[-1]["price"]

        h_tag = "HH" if curr_h > prev_h else ("LH" if curr_h < prev_h else "EQH")
        l_tag = "HL" if curr_l > prev_l else ("LL" if curr_l < prev_l else "EQL")
        swing_labels = [h_tag, l_tag]

        if curr_h > prev_h and curr_l > prev_l:
            current_trend = "BULLISH"  # Higher Highs & Higher Lows
        elif curr_h < prev_h and curr_l < prev_l:
            current_trend = "BEARISH"  # Lower Highs & Lower Lows
        else:
            current_trend = "RANGING"

    # Look for BOS / CHoCH / MSS in recent candles using candle-close + displacement discipline
    atr_samples = [max(c["high"] - c["low"], 1e-6) for c in candles[-14:]] if candles else []
    atr_ref = (sum(atr_samples) / len(atr_samples)) if atr_samples else 1e-5
    if atr_ref <= 0:
        atr_ref = 1e-5

    last_bos = None
    last_choch = None
    last_mss = None
    wick_only_breaks: List[Dict[str, Any]] = []
    running_trend = current_trend

    # Check the latest swing levels against subsequent candle closes
    if highs and lows:
        latest_sh = highs[-1]
        latest_sl = lows[-1]
        scan_start = max(latest_sh["index"], latest_sl["index"]) + 1
        active_sh = latest_sh["price"]
        active_sl = latest_sl["price"]

        # Scan candles after the swing points
        for i in range(scan_start, len(candles)):
            c = candles[i]
            close = c["close"]
            open_p = c.get("open", close)
            high = c["high"]
            low = c["low"]
            body = abs(close - open_p)
            c_rng = max(1e-6, high - low)
            body_ratio = body / c_rng
            has_displacement = (body >= atr_ref * 0.30) or (len(candles) < 20 and body_ratio >= 0.40)

            # Track wick-only false breakouts above resistance
            if high > active_sh and close <= active_sh:
                wick_only_breaks.append({
                    "type": "WICK_ONLY_BULL_BREAK_REJECTED",
                    "direction": "BEARISH",
                    "level": round(active_sh, 5),
                    "wick_high": round(high, 5),
                    "close": round(close, 5),
                    "index": i,
                    "timestamp": c.get("timestamp"),
                })

            # Track wick-only false breakdowns below support
            if low < active_sl and close >= active_sl:
                wick_only_breaks.append({
                    "type": "WICK_ONLY_BEAR_BREAK_REJECTED",
                    "direction": "BULLISH",
                    "level": round(active_sl, 5),
                    "wick_low": round(low, 5),
                    "close": round(close, 5),
                    "index": i,
                    "timestamp": c.get("timestamp"),
                })

            # Bullish Close Break (wick touch alone never counts)
            if close > active_sh and close >= open_p:
                if running_trend == "BULLISH":
                    if body_ratio >= 0.20 or (close - active_sh) >= atr_ref * 0.05:
                        evt = {
                            "type": "BOS_BULLISH",
                            "price": active_sh,
                            "broken_at_index": i,
                            "candle_close": close,
                            "timestamp": c.get("timestamp"),
                            "direction": "BULLISH",
                            "has_displacement": has_displacement,
                            "displacement_atr_ratio": round(body / atr_ref, 2),
                            "candle_closed_beyond": True,
                        }
                        events.append(evt)
                        last_bos = evt
                        active_sh = high
                else:
                    # CHoCH / MSS reversal requires real body displacement when transitioning out of BEARISH/RANGING
                    if has_displacement or (close - active_sh) >= atr_ref * 0.15 or len(candles) < 20:
                        evt = {
                            "type": "CHOCH_BULLISH",
                            "price": active_sh,
                            "broken_at_index": i,
                            "candle_close": close,
                            "timestamp": c.get("timestamp"),
                            "direction": "BULLISH",
                            "has_displacement": has_displacement,
                            "displacement_atr_ratio": round(body / atr_ref, 2),
                            "candle_closed_beyond": True,
                            "is_mss": True,
                        }
                        events.append(evt)
                        last_choch = evt
                        last_mss = evt
                        running_trend = "BULLISH"
                        active_sh = high

            # Bearish Close Break
            elif close < active_sl and close <= open_p:
                if running_trend == "BEARISH":
                    if body_ratio >= 0.20 or (active_sl - close) >= atr_ref * 0.05:
                        evt = {
                            "type": "BOS_BEARISH",
                            "price": active_sl,
                            "broken_at_index": i,
                            "candle_close": close,
                            "timestamp": c.get("timestamp"),
                            "direction": "BEARISH",
                            "has_displacement": has_displacement,
                            "displacement_atr_ratio": round(body / atr_ref, 2),
                            "candle_closed_beyond": True,
                        }
                        events.append(evt)
                        last_bos = evt
                        active_sl = low
                else:
                    if has_displacement or (active_sl - close) >= atr_ref * 0.15 or len(candles) < 20:
                        evt = {
                            "type": "CHOCH_BEARISH",
                            "price": active_sl,
                            "broken_at_index": i,
                            "candle_close": close,
                            "timestamp": c.get("timestamp"),
                            "direction": "BEARISH",
                            "has_displacement": has_displacement,
                            "displacement_atr_ratio": round(body / atr_ref, 2),
                            "candle_closed_beyond": True,
                            "is_mss": True,
                        }
                        events.append(evt)
                        last_choch = evt
                        last_mss = evt
                        running_trend = "BEARISH"
                        active_sl = low

        current_trend = running_trend

    return {
        "trend": current_trend,
        "bos": last_bos,
        "choch": last_choch,
        "mss": last_mss,
        "latest_bos": last_bos,
        "latest_choch": last_choch,
        "latest_mss": last_mss,
        "displacement_detected": bool(
            (last_bos and last_bos.get("has_displacement"))
            or (last_choch and last_choch.get("has_displacement"))
        ),
        "wick_only_breaks": wick_only_breaks[-5:],
        "recent_events": events[-5:],
        "recent_highs": [h["price"] for h in highs[-3:]],
        "recent_lows": [l["price"] for l in lows[-3:]],
        "swing_labels": swing_labels,
    }


def detect_order_blocks(
    candles: List[Dict[str, Any]],
    swings: List[Dict[str, Any]],
    lookback_bars: int = 60,
    current_price: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Identifies institutional Order Blocks (OB):
    - Bullish OB: Last down-close candle before a rapid upward impulsive displacement.
    - Bearish OB: Last up-close candle before a rapid downward impulsive displacement.
    Tracks whether the Order Block is unmitigated (fresh) or mitigated and displaced.
    """
    n = len(candles)
    start_idx = max(0, n - lookback_bars)
    if current_price is None:
        current_price = candles[-1]["close"] if candles else 0.0
    else:
        current_price = float(current_price)

    # Baseline 14-bar ATR reference for institutional displacement validation
    recent_ranges = [abs(c["high"] - c["low"]) for c in candles[-14:]] if candles else []
    atr_ref = (sum(recent_ranges) / len(recent_ranges)) if recent_ranges else 1e-4
    if atr_ref <= 0:
        atr_ref = 1e-4

    order_blocks = []

    for i in range(start_idx, n - 3):
        c0 = candles[i]
        c1 = candles[i + 1]
        c2 = candles[i + 2]

        body0 = abs(c0["close"] - c0["open"])
        disp_up = c2["close"] - c0["close"]
        disp_down = c0["close"] - c2["close"]

        # Bullish Order Block candidate:
        # c0 is red (close < open), followed by strong green expansion
        if c0["close"] < c0["open"]:
            # Check for strong upward displacement (at least 2 consecutive strong green bars or large move)
            if c1["close"] > c1["open"] and c2["close"] > c2["open"] and (c2["close"] > c0["high"]):
                ob_top = c0["high"]
                ob_bottom = c0["low"]
                # Check mitigation from i+3 to n
                mitigated = False
                tapped = False
                for k in range(i + 3, n):
                    bar = candles[k]
                    # If price dips into OB zone
                    if bar["low"] <= ob_top:
                        tapped = True
                        # If price closes below OB bottom, it is fully invalidated/broken
                        if bar["close"] < ob_bottom:
                            mitigated = True
                            break

                has_disp = disp_up >= atr_ref * 0.90
                valid_body = body0 >= atr_ref * 0.12
                is_valid = bool((not mitigated) and has_disp and valid_body)
                inv_reason = (
                    "MITIGATED_CLOSE_THROUGH"
                    if mitigated
                    else ("INSUFFICIENT_DISPLACEMENT" if not has_disp else ("DOJI_BASE_CANDLE" if not valid_body else None))
                )
                order_blocks.append({
                    "type": "BULLISH_OB",
                    "index": i,
                    "top": round(ob_top, 5),
                    "bottom": round(ob_bottom, 5),
                    "mean_threshold": round((ob_top + ob_bottom) / 2.0, 5),
                    "timestamp": c0.get("timestamp"),
                    "mitigated": mitigated,
                    "tapped": tapped,
                    "active": is_valid,
                    "valid": is_valid,
                    "invalid_reason": inv_reason,
                    "impulse_atr_ratio": round(disp_up / atr_ref, 2),
                    "has_displacement": has_disp,
                })

        # Bearish Order Block candidate:
        # c0 is green (close > open), followed by strong red displacement
        if c0["close"] > c0["open"]:
            if c1["close"] < c1["open"] and c2["close"] < c2["open"] and (c2["close"] < c0["low"]):
                ob_top = c0["high"]
                ob_bottom = c0["low"]
                # Check mitigation
                mitigated = False
                tapped = False
                for k in range(i + 3, n):
                    bar = candles[k]
                    # If price rallies into OB zone
                    if bar["high"] >= ob_bottom:
                        tapped = True
                        # If price closes above OB top, invalidated
                        if bar["close"] > ob_top:
                            mitigated = True
                            break

                has_disp = disp_down >= atr_ref * 0.90
                valid_body = body0 >= atr_ref * 0.12
                is_valid = bool((not mitigated) and has_disp and valid_body)
                inv_reason = (
                    "MITIGATED_CLOSE_THROUGH"
                    if mitigated
                    else ("INSUFFICIENT_DISPLACEMENT" if not has_disp else ("DOJI_BASE_CANDLE" if not valid_body else None))
                )
                order_blocks.append({
                    "type": "BEARISH_OB",
                    "index": i,
                    "top": round(ob_top, 5),
                    "bottom": round(ob_bottom, 5),
                    "mean_threshold": round((ob_top + ob_bottom) / 2.0, 5),
                    "timestamp": c0.get("timestamp"),
                    "mitigated": mitigated,
                    "tapped": tapped,
                    "active": is_valid,
                    "valid": is_valid,
                    "invalid_reason": inv_reason,
                    "impulse_atr_ratio": round(disp_down / atr_ref, 2),
                    "has_displacement": has_disp,
                })

    active_bullish = [ob for ob in order_blocks if ob["type"] == "BULLISH_OB" and ob["valid"]]
    active_bearish = [ob for ob in order_blocks if ob["type"] == "BEARISH_OB" and ob["valid"]]
    invalid_obs = [ob for ob in order_blocks if not ob["valid"]]

    # Nearest active Bullish OB below current price
    nearest_demand = None
    bullish_below = [ob for ob in active_bullish if ob["top"] <= current_price or (ob["bottom"] <= current_price <= ob["top"])]
    if bullish_below:
        nearest_demand = max(bullish_below, key=lambda ob: ob["top"])

    # Nearest active Bearish OB above current price
    nearest_supply = None
    bearish_above = [ob for ob in active_bearish if ob["bottom"] >= current_price or (ob["bottom"] <= current_price <= ob["top"])]
    if bearish_above:
        nearest_supply = min(bearish_above, key=lambda ob: ob["bottom"])

    # Check freshest active OBs per side so an older zone does not shadow a new active OB
    inside_bullish_ob = next(
        (ob for ob in reversed(active_bullish) if ob["bottom"] <= current_price <= ob["top"]),
        None,
    )
    inside_bearish_ob = next(
        (ob for ob in reversed(active_bearish) if ob["bottom"] <= current_price <= ob["top"]),
        None,
    )
    inside_candidates = [ob for ob in (inside_bullish_ob, inside_bearish_ob) if ob is not None]
    inside_ob = max(inside_candidates, key=lambda ob: ob["index"]) if inside_candidates else None

    return {
        "all_order_blocks": order_blocks[-8:],
        "invalid_order_blocks": invalid_obs[-6:],
        "active_bullish_ob": active_bullish[-3:],
        "active_bearish_ob": active_bearish[-3:],
        "nearest_demand": nearest_demand,
        "nearest_supply": nearest_supply,
        "inside_order_block": inside_ob,
        "inside_bullish_ob": inside_bullish_ob,
        "inside_bearish_ob": inside_bearish_ob,
    }


def detect_fair_value_gaps(
    candles: List[Dict[str, Any]],
    lookback_bars: int = 50,
    current_price: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Detects Fair Value Gaps (FVG) / Imbalances:
    - Bullish FVG: Candle 1 High < Candle 3 Low (Gap between candle 1 and 3 wicks).
    - Bearish FVG: Candle 1 Low > Candle 3 High.
    Tracks whether the FVG is unmitigated (open), displaced, or filled.
    """
    n = len(candles)
    if n < 3:
        return {
            "all_fvgs": [],
            "active_fvgs": [],
            "validated_fvgs": [],
            "invalid_fvgs": [],
            "nearest_bullish_fvg": None,
            "nearest_bearish_fvg": None,
            "inside_fvg": None,
        }

    start_idx = max(0, n - lookback_bars)
    if current_price is None:
        current_price = candles[-1]["close"]
    else:
        current_price = float(current_price)

    # Compute ATR baseline to avoid treating tiny noise gaps as institutional imbalances
    trs = [max(c["high"] - c["low"], 1e-6) for c in candles[-min(15, n):]]
    atr_ref = sum(trs) / max(1, len(trs))
    fvgs = []

    for i in range(start_idx + 2, n):
        c1 = candles[i - 2]
        c2 = candles[i - 1]
        c3 = candles[i]
        c2_body = abs(c2["close"] - c2["open"])

        # Bullish FVG
        if c1["high"] < c3["low"]:
            gap_bottom = c1["high"]
            gap_top = c3["low"]
            gap_size = gap_top - gap_bottom
            gap_atr_ratio = gap_size / max(1e-6, atr_ref)
            has_displacement = (c2["close"] > c2["open"]) and (c2_body >= atr_ref * 0.45 or gap_atr_ratio >= 0.15)
            # Check mitigation by bars after i
            filled = False
            for k in range(i + 1, n):
                if candles[k]["low"] <= gap_bottom:
                    filled = True
                    break

            fvgs.append({
                "type": "BULLISH_FVG",
                "index": i - 1,
                "top": round(gap_top, 5),
                "bottom": round(gap_bottom, 5),
                "consequent_encroachment": round((gap_top + gap_bottom) / 2.0, 5),  # 50% FVG mid
                "gap_size": round(gap_size, 5),
                "gap_atr_ratio": round(gap_atr_ratio, 2),
                "has_displacement": has_displacement,
                "valid": bool((not filled) and has_displacement),
                "invalid_reason": "FILLED" if filled else (None if has_displacement else "NO_DISPLACEMENT"),
                "timestamp": c2.get("timestamp"),
                "filled": filled,
                "active": not filled,
            })

        # Bearish FVG
        if c1["low"] > c3["high"]:
            gap_top = c1["low"]
            gap_bottom = c3["high"]
            gap_size = gap_top - gap_bottom
            gap_atr_ratio = gap_size / max(1e-6, atr_ref)
            has_displacement = (c2["close"] < c2["open"]) and (c2_body >= atr_ref * 0.45 or gap_atr_ratio >= 0.15)
            filled = False
            for k in range(i + 1, n):
                if candles[k]["high"] >= gap_top:
                    filled = True
                    break

            fvgs.append({
                "type": "BEARISH_FVG",
                "index": i - 1,
                "top": round(gap_top, 5),
                "bottom": round(gap_bottom, 5),
                "consequent_encroachment": round((gap_top + gap_bottom) / 2.0, 5),
                "gap_size": round(gap_size, 5),
                "gap_atr_ratio": round(gap_atr_ratio, 2),
                "has_displacement": has_displacement,
                "valid": bool((not filled) and has_displacement),
                "invalid_reason": "FILLED" if filled else (None if has_displacement else "NO_DISPLACEMENT"),
                "timestamp": c2.get("timestamp"),
                "filled": filled,
                "active": not filled,
            })

    active_fvgs = [f for f in fvgs if f["active"]]
    validated_fvgs = [f for f in active_fvgs if f.get("valid")]
    invalid_fvgs = [f for f in fvgs if not f.get("valid")]
    active_bullish = [f for f in validated_fvgs if f["type"] == "BULLISH_FVG"]
    active_bearish = [f for f in validated_fvgs if f["type"] == "BEARISH_FVG"]

    nearest_bullish_fvg = None
    if active_bullish:
        nearest_bullish_fvg = min(active_bullish, key=lambda f: abs(current_price - f["top"]))

    nearest_bearish_fvg = None
    if active_bearish:
        nearest_bearish_fvg = min(active_bearish, key=lambda f: abs(current_price - f["bottom"]))

    # Select freshest validated FVG containing current_price
    inside_fvg = None
    for f in reversed(validated_fvgs):
        if f["bottom"] <= current_price <= f["top"]:
            inside_fvg = f
            break

    return {
        "all_fvgs": fvgs[-10:],
        "active_fvgs": validated_fvgs[-6:],
        "validated_fvgs": validated_fvgs[-6:],
        "invalid_fvgs": invalid_fvgs[-6:],
        "nearest_bullish_fvg": nearest_bullish_fvg,
        "nearest_bearish_fvg": nearest_bearish_fvg,
        "inside_fvg": inside_fvg,
    }


def detect_ob_fvg_confluence(
    order_blocks: Dict[str, Any],
    fvgs: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Detect spatial overlaps where Order Blocks and Fair Value Gaps align."""
    confluences: List[Dict[str, Any]] = []
    active_obs = (order_blocks.get("active_bullish_ob") or []) + (order_blocks.get("active_bearish_ob") or [])
    active_fvgs = fvgs.get("active_fvgs") or []

    for ob in active_obs:
        ob_dir = "BULLISH" if ob.get("type") == "BULLISH_OB" else "BEARISH"
        ob_height = max(1e-6, ob["top"] - ob["bottom"])
        for fvg in active_fvgs:
            fvg_dir = "BULLISH" if fvg.get("type") == "BULLISH_FVG" else "BEARISH"
            if ob_dir != fvg_dir:
                continue
            # Check direct overlap or tight adjacency within 0.5 * OB range
            gap_apart = max(0.0, max(ob["bottom"], fvg["bottom"]) - min(ob["top"], fvg["top"]))
            if gap_apart <= ob_height * 0.6:
                confluences.append({
                    "direction": ob_dir,
                    "type": f"{ob_dir}_OB_FVG_CONFLUENCE",
                    "ob_zone": [ob["bottom"], ob["top"]],
                    "fvg_zone": [fvg["bottom"], fvg["top"]],
                    "combined_bottom": min(ob["bottom"], fvg["bottom"]),
                    "combined_top": max(ob["top"], fvg["top"]),
                    "has_displacement": bool(fvg.get("has_displacement")),
                })
    return confluences


def analyze_smc(
    candles: List[Dict[str, Any]],
    current_price: Optional[float] = None,
    lookback: int = 4,
) -> Dict[str, Any]:
    """
    Complete Smart Money Concepts (SMC) evaluation:
    - Swing fractals
    - Market Structure (BOS & CHoCH)
    - Order Blocks
    - Fair Value Gaps (FVG)
    - Dealing Range & Equilibrium
    """
    if not candles:
        return {"status": "NO_DATA", "reason": "No candle data available"}

    if current_price is None:
        current_price = candles[-1]["close"]

    swings = find_swings(candles, lookback=lookback)
    structure = detect_market_structure(candles, swings)
    order_blocks = detect_order_blocks(candles, swings, current_price=current_price)
    fvgs = detect_fair_value_gaps(candles, current_price=current_price)
    ob_fvg_confluences = detect_ob_fvg_confluence(order_blocks, fvgs)

    # Dealing range calculation
    if swings:
        recent_high = max([s["price"] for s in swings[-6:] if s["type"] == "HIGH"], default=candles[-1]["high"])
        recent_low = min([s["price"] for s in swings[-6:] if s["type"] == "LOW"], default=candles[-1]["low"])
    else:
        recent_high = max([c["high"] for c in candles[-20:]], default=candles[-1]["high"])
        recent_low = min([c["low"] for c in candles[-20:]], default=candles[-1]["low"])

    range_diff = max(0.00001, recent_high - recent_low)
    eq = (recent_high + recent_low) / 2.0
    zone = "PREMIUM" if current_price >= eq else "DISCOUNT"

    return {
        "status": "OK",
        "trend": structure["trend"],
        "structure": structure,
        "order_blocks": order_blocks,
        "fvgs": fvgs,
        "ob_fvg_confluences": ob_fvg_confluences,
        "dealing_range": {
            "high": round(recent_high, 5),
            "low": round(recent_low, 5),
            "equilibrium": round(eq, 5),
            "zone": zone,
        },
        "current_price": current_price,
    }

