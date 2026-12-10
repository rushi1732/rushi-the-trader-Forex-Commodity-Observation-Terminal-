"""Advanced Multi-Timeframe Hierarchy Engine (D1, H4, H1, M30, M15, M5).

Constructs clock-aligned multi-timeframe OHLCV context and computes:
- Higher Timeframe Bias (D1, H4)
- Intermediate Timeframe Bias (H1, M30)
- Entry Timeframe Confirmation (M15, M5)
- Trend Alignment Score (0 - 100%)
- Conflicting Timeframe Warnings & HTF Veto Protections

Standard library only, Python 3.8+ compatible.
"""

from typing import Dict, List, Optional, Any
from .smc import analyze_smc


def _calc_ema_last(values: List[float], period: int) -> Optional[float]:
    if not values or len(values) < period:
        return None
    sma = sum(values[:period]) / period
    k = 2.0 / (period + 1.0)
    ema = sma
    for val in values[period:]:
        ema = (val * k) + (ema * (1.0 - k))
    return ema


def resample_candles(
    candles: List[Dict[str, Any]],
    target_minutes: int,
) -> List[Dict[str, Any]]:
    """Aggregate lower-timeframe candles into clock-aligned higher-timeframe bars."""
    if not candles or target_minutes <= 0:
        return []
    bucket_sec = target_minutes * 60
    buckets: Dict[int, List[Dict[str, Any]]] = {}
    for c in candles:
        ts = int(c.get("timestamp") or c.get("time") or 0)
        if ts <= 0:
            continue
        b_key = (ts // bucket_sec) * bucket_sec
        buckets.setdefault(b_key, []).append(c)

    out: List[Dict[str, Any]] = []
    for b_ts in sorted(buckets.keys()):
        group = buckets[b_ts]
        out.append({
            "timestamp": b_ts,
            "time": b_ts,
            "open": group[0]["open"],
            "high": max(x["high"] for x in group),
            "low": min(x["low"] for x in group),
            "close": group[-1]["close"],
            "volume": sum(int(x.get("volume") or 0) for x in group),
            "bars_merged": len(group),
        })
    return out


def _evaluate_tf_bias(
    candles_tf: List[Dict[str, Any]],
    label: str,
    live_price: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute directional bias, confidence, and structure notes for one timeframe."""
    if not candles_tf or len(candles_tf) < 2:
        return {
            "timeframe": label,
            "bias": "NEUTRAL",
            "confidence": 0,
            "bars_available": len(candles_tf or []),
            "smc_trend": "NEUTRAL",
            "ema_fast": None,
            "ema_slow": None,
            "reason": f"Insufficient {label} history ({len(candles_tf or [])} bars)",
        }

    closes = [float(c["close"]) for c in candles_tf]
    cur_p = float(live_price if (live_price is not None and live_price > 0) else closes[-1])
    n = len(closes)

    ema9 = _calc_ema_last(closes, 9) if n >= 9 else None
    ema21 = _calc_ema_last(closes, 21) if n >= 21 else None
    ema50 = _calc_ema_last(closes, 50) if n >= 50 else None
    ema_fast = ema9 if ema9 is not None else (_calc_ema_last(closes, min(5, n)) if n >= 3 else closes[0])
    ema_slow = ema50 if ema50 is not None else (ema21 if ema21 is not None else _calc_ema_last(closes, max(3, n // 2)))

    smc_tf = analyze_smc(candles_tf, current_price=cur_p) if n >= 12 else {"trend": "NEUTRAL"}
    smc_trend = smc_tf.get("trend", "NEUTRAL")

    bull_pts = 0
    bear_pts = 0
    reasons: List[str] = []

    if ema50 is not None:
        if cur_p > ema50:
            bull_pts += 35
            reasons.append(f"Price above {label} EMA-50 ({ema50:.2f})")
        elif cur_p < ema50:
            bear_pts += 35
            reasons.append(f"Price below {label} EMA-50 ({ema50:.2f})")

    if ema9 is not None and ema21 is not None:
        if cur_p > ema9 > ema21:
            bull_pts += 30
            reasons.append(f"{label} EMA-9 > EMA-21 bullish stack")
        elif cur_p < ema9 < ema21:
            bear_pts += 30
            reasons.append(f"{label} EMA-9 < EMA-21 bearish stack")
        elif ema9 > ema21:
            bull_pts += 15
        elif ema9 < ema21:
            bear_pts += 15
    elif ema_fast is not None:
        if cur_p > ema_fast:
            bull_pts += 25
            reasons.append(f"Price above {label} trend EMA")
        elif cur_p < ema_fast:
            bear_pts += 25
            reasons.append(f"Price below {label} trend EMA")

    if smc_trend == "BULLISH":
        bull_pts += 25
        reasons.append(f"{label} swing structure HH/HL")
    elif smc_trend == "BEARISH":
        bear_pts += 25
        reasons.append(f"{label} swing structure LH/LL")

    look = min(4, n - 1)
    slope = closes[-1] - closes[-1 - look]
    if slope > 0:
        bull_pts += 10
    elif slope < 0:
        bear_pts += 10

    if bull_pts >= bear_pts + 15 and bull_pts >= 30:
        bias = "BULLISH"
        confidence = min(100, bull_pts)
    elif bear_pts >= bull_pts + 15 and bear_pts >= 30:
        bias = "BEARISH"
        confidence = min(100, bear_pts)
    else:
        bias = "NEUTRAL"
        confidence = max(0, 100 - abs(bull_pts - bear_pts) * 2) if (bull_pts + bear_pts > 0) else 0

    return {
        "timeframe": label,
        "bias": bias,
        "confidence": int(round(confidence)),
        "bars_available": n,
        "smc_trend": smc_trend,
        "ema_fast": round(ema_fast, 5) if ema_fast is not None else None,
        "ema_slow": round(ema_slow, 5) if ema_slow is not None else None,
        "reason": "; ".join(reasons) if reasons else f"{label} consolidating",
    }


def _combine_tier_bias(first: Dict[str, Any], second: Dict[str, Any], tier_name: str) -> Dict[str, Any]:
    """Synthesize two adjacent timeframes (e.g. D1 & H4) into one tier verdict."""
    b1, c1 = first["bias"], first["confidence"]
    b2, c2 = second["bias"], second["confidence"]

    # Prefer timeframe with meaningful bar depth if one only has 1-2 bars
    if first["bars_available"] < 3 and second["bars_available"] >= 3:
        return {"bias": b2, "confidence": c2, "agreement": True, "primary_source": second["timeframe"]}
    if second["bars_available"] < 3 and first["bars_available"] >= 3:
        return {"bias": b1, "confidence": c1, "agreement": True, "primary_source": first["timeframe"]}

    if b1 == b2:
        return {"bias": b1, "confidence": int(round((c1 + c2) / 2.0)), "agreement": True, "primary_source": f"{first['timeframe']}/{second['timeframe']}"}
    if b1 == "NEUTRAL":
        return {"bias": b2, "confidence": int(round(c2 * 0.8)), "agreement": True, "primary_source": second["timeframe"]}
    if b2 == "NEUTRAL":
        return {"bias": b1, "confidence": int(round(c1 * 0.8)), "agreement": True, "primary_source": first["timeframe"]}
    # Direct intra-tier opposition -> weighted conflict
    if abs(c1 - c2) >= 20:
        dom = first if c1 > c2 else second
        return {"bias": dom["bias"], "confidence": max(35, abs(c1 - c2)), "agreement": False, "primary_source": dom["timeframe"]}
    return {"bias": "NEUTRAL", "confidence": 30, "agreement": False, "primary_source": tier_name}


def analyze_multi_timeframe(
    candles: List[Dict[str, Any]],
    symbol: str,
    live_price: Optional[float] = None,
    base_interval: str = "5m",
    candles_15m: Optional[List[Dict[str, Any]]] = None,
    htf_candles: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Build complete D1 -> H4 -> H1 -> M30 -> M15 -> M5 institutional MTF hierarchy."""
    htf_candles = htf_candles or {}
    c_m5 = htf_candles.get("5m") or candles or []
    c_m15 = htf_candles.get("15m") or candles_15m or resample_candles(c_m5, 15)
    c_m30 = htf_candles.get("30m") or resample_candles(c_m5, 30)
    c_h1 = htf_candles.get("1h") or resample_candles(c_m5, 60)
    c_h4 = htf_candles.get("4h") or resample_candles(c_h1 if len(c_h1) >= 4 else c_m5, 240)
    c_d1 = htf_candles.get("1d") or resample_candles(c_h4 if len(c_h4) >= 2 else c_m5, 1440)

    ev_d1 = _evaluate_tf_bias(c_d1, "D1", live_price=live_price)
    ev_h4 = _evaluate_tf_bias(c_h4, "H4", live_price=live_price)
    ev_h1 = _evaluate_tf_bias(c_h1, "H1", live_price=live_price)
    ev_m30 = _evaluate_tf_bias(c_m30, "M30", live_price=live_price)
    ev_m15 = _evaluate_tf_bias(c_m15, "M15", live_price=live_price)
    ev_m5 = _evaluate_tf_bias(c_m5, "M5", live_price=live_price)

    htf_tier = _combine_tier_bias(ev_d1, ev_h4, "HTF")
    # If neither D1 nor H4 has enough bars yet (e.g. short 30-bar fixture), synthesize HTF gracefully from H1/M15
    if ev_d1["bars_available"] < 3 and ev_h4["bars_available"] < 3:
        htf_tier = _combine_tier_bias(ev_h1, ev_m15, "HTF_PROXY")
        htf_tier["is_proxy"] = True
    elif ev_d1["bars_available"] < 5 and ev_h4["bars_available"] >= 3:
        # On 300-bar 5m feeds (~25h), D1 only has 2-4 partial UTC-day slices; defer HTF verdict to H4
        htf_tier = {
            "bias": ev_h4["bias"],
            "confidence": ev_h4["confidence"],
            "agreement": True,
            "primary_source": "H4",
            "is_proxy": False,
        }
    else:
        htf_tier["is_proxy"] = False

    itf_tier = _combine_tier_bias(ev_h1, ev_m30, "ITF")
    etf_tier = _combine_tier_bias(ev_m15, ev_m5, "ETF")

    # Alignment score and dominant direction
    tier_weights = [
        ("Higher (D1/H4)", htf_tier, 45.0),
        ("Intermediate (H1/M30)", itf_tier, 30.0),
        ("Entry (M15/M5)", etf_tier, 25.0),
    ]

    bull_weight = 0.0
    bear_weight = 0.0
    for _, t_info, w in tier_weights:
        scale = max(0.35, t_info["confidence"] / 100.0)
        if t_info["bias"] == "BULLISH":
            bull_weight += w * scale
        elif t_info["bias"] == "BEARISH":
            bear_weight += w * scale

    if bull_weight > bear_weight + 10.0:
        dominant = "BULLISH"
        alignment_score = round(min(100.0, (bull_weight / 100.0) * 100.0), 1)
    elif bear_weight > bull_weight + 10.0:
        dominant = "BEARISH"
        alignment_score = round(min(100.0, (bear_weight / 100.0) * 100.0), 1)
    else:
        dominant = "NEUTRAL"
        alignment_score = round(max(0.0, 50.0 - abs(bull_weight - bear_weight)), 1)

    # Full-agreement bonus if all active directional tiers match
    active_biases = [t["bias"] for _, t, _ in tier_weights if t["bias"] in ("BULLISH", "BEARISH")]
    if len(active_biases) == 3 and len(set(active_biases)) == 1:
        alignment_score = round(max(alignment_score, 90.0), 1)

    conflicts: List[str] = []
    if htf_tier["bias"] in ("BULLISH", "BEARISH") and itf_tier["bias"] in ("BULLISH", "BEARISH") and htf_tier["bias"] != itf_tier["bias"]:
        conflicts.append(
            f"Timeframe Conflict: Intermediate ({itf_tier['bias']}) opposes Higher Timeframe ({htf_tier['bias']})"
        )
    if htf_tier["bias"] in ("BULLISH", "BEARISH") and etf_tier["bias"] in ("BULLISH", "BEARISH") and htf_tier["bias"] != etf_tier["bias"]:
        conflicts.append(
            f"Timeframe Conflict: Entry M15/M5 ({etf_tier['bias']}) opposes Higher Timeframe ({htf_tier['bias']})"
        )
    if not htf_tier.get("agreement", True):
        conflicts.append("Internal Higher Timeframe disagreement between D1 and H4")

    return {
        "symbol": symbol,
        "base_interval": base_interval,
        "higher_timeframe": {
            "bias": htf_tier["bias"],
            "confidence": htf_tier["confidence"],
            "is_proxy": htf_tier.get("is_proxy", False),
            "source": htf_tier["primary_source"],
            "d1": ev_d1,
            "h4": ev_h4,
        },
        "intermediate_timeframe": {
            "bias": itf_tier["bias"],
            "confidence": itf_tier["confidence"],
            "source": itf_tier["primary_source"],
            "h1": ev_h1,
            "m30": ev_m30,
        },
        "entry_timeframe": {
            "bias": etf_tier["bias"],
            "confidence": etf_tier["confidence"],
            "source": etf_tier["primary_source"],
            "m15": ev_m15,
            "m5": ev_m5,
        },
        "timeframes": {
            "D1": ev_d1,
            "H4": ev_h4,
            "H1": ev_h1,
            "M30": ev_m30,
            "M15": ev_m15,
            "M5": ev_m5,
        },
        "dominant_direction": dominant,
        "alignment_score": alignment_score,
        "conflicts": conflicts,
        "has_conflicts": len(conflicts) > 0,
        "htf_bias": htf_tier["bias"],
        "itf_bias": itf_tier["bias"],
        "etf_bias": etf_tier["bias"],
        "summary": (
            f"HTF({htf_tier['bias']}) / ITF({itf_tier['bias']}) / Entry({etf_tier['bias']}) "
            f"[Alignment: {alignment_score:.0f}%]"
        ),
    }
