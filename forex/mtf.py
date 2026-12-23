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


def _normalize_candles_timeline(candles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return chronologically sorted, timestamp-deduplicated OHLCV candles."""
    by_ts: Dict[int, Dict[str, Any]] = {}
    for c in candles or []:
        ts = int(c.get("timestamp") or c.get("time") or 0)
        if ts <= 0:
            continue
        norm = dict(c)
        norm["timestamp"] = ts
        norm["time"] = ts
        by_ts[ts] = norm
    return [by_ts[t] for t in sorted(by_ts.keys())]


def resample_candles(
    candles: List[Dict[str, Any]],
    target_minutes: int,
) -> List[Dict[str, Any]]:
    """Aggregate lower-timeframe candles into clock-aligned higher-timeframe bars."""
    ordered = _normalize_candles_timeline(candles)
    if not ordered or target_minutes <= 0:
        return []
    bucket_sec = target_minutes * 60
    buckets: Dict[int, List[Dict[str, Any]]] = {}
    for c in ordered:
        ts = c["timestamp"]
        b_key = (ts // bucket_sec) * bucket_sec
        buckets.setdefault(b_key, []).append(c)

    out: List[Dict[str, Any]] = []
    for b_ts in sorted(buckets.keys()):
        group = sorted(buckets[b_ts], key=lambda x: x["timestamp"])
        out.append({
            "timestamp": b_ts,
            "time": b_ts,
            "open": group[0]["open"],
            "high": max(x["high"] for x in group),
            "low": min(x["low"] for x in group),
            "close": group[-1]["close"],
            "volume": sum(int(x.get("volume") or 0) for x in group),
            "bars_merged": len(group),
            "last_bar_timestamp": group[-1]["timestamp"],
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
    c_m1 = _normalize_candles_timeline(htf_candles.get("1m") or [])
    c_m5 = _normalize_candles_timeline(htf_candles.get("5m") or candles or [])
    c_m15 = _normalize_candles_timeline(htf_candles.get("15m") or candles_15m) if (htf_candles.get("15m") or candles_15m) else resample_candles(c_m5, 15)
    c_m30 = _normalize_candles_timeline(htf_candles.get("30m")) if htf_candles.get("30m") else resample_candles(c_m5, 30)
    c_h1 = _normalize_candles_timeline(htf_candles.get("1h")) if htf_candles.get("1h") else resample_candles(c_m5, 60)
    c_h4 = _normalize_candles_timeline(htf_candles.get("4h")) if htf_candles.get("4h") else resample_candles(c_h1 if len(c_h1) >= 4 else c_m5, 240)
    c_d1 = _normalize_candles_timeline(htf_candles.get("1d")) if htf_candles.get("1d") else resample_candles(c_h4 if len(c_h4) >= 2 else c_m5, 1440)

    ev_m1 = _evaluate_tf_bias(c_m1, "M1", live_price=live_price) if c_m1 else None
    ev_d1 = _evaluate_tf_bias(c_d1, "D1", live_price=live_price)
    ev_h4 = _evaluate_tf_bias(c_h4, "H4", live_price=live_price)
    ev_h1 = _evaluate_tf_bias(c_h1, "H1", live_price=live_price)
    ev_m30 = _evaluate_tf_bias(c_m30, "M30", live_price=live_price)
    ev_m15 = _evaluate_tf_bias(c_m15, "M15", live_price=live_price)
    ev_m5 = _evaluate_tf_bias(c_m5, "M5", live_price=live_price)

    tf_series = {"D1": c_d1, "H4": c_h4, "H1": c_h1, "M30": c_m30, "M15": c_m15, "M5": c_m5}
    tf_evals = {"D1": ev_d1, "H4": ev_h4, "H1": ev_h1, "M30": ev_m30, "M15": ev_m15, "M5": ev_m5}
    for tf_k, ev in tf_evals.items():
        bars = tf_series[tf_k]
        ev["last_timestamp"] = int(bars[-1].get("last_bar_timestamp") or bars[-1].get("timestamp") or 0) if bars else None
        ev["is_partial"] = (ev["bars_available"] < 5) if tf_k == "D1" else (ev["bars_available"] < 4)

    htf_tier = _combine_tier_bias(ev_d1, ev_h4, "HTF")
    # If neither D1 nor H4 has enough bars yet (e.g. short 30-bar fixture), synthesize HTF gracefully from H1/M15
    if ev_d1["bars_available"] < 3 and ev_h4["bars_available"] < 3:
        htf_tier = _combine_tier_bias(ev_h1, ev_m15, "HTF_PROXY")
        htf_tier["is_proxy"] = True
    elif ev_d1["bars_available"] < 5 and ev_h4["bars_available"] >= 3:
        # On 300-bar 5m feeds (~25h), D1 only has 2-4 partial UTC-day slices; defer HTF verdict to H4
        # but preserve disagreement visibility whenever partial D1 explicitly opposes H4.
        d1_opposes_h4 = (
            ev_d1["bias"] in ("BULLISH", "BEARISH")
            and ev_h4["bias"] in ("BULLISH", "BEARISH")
            and ev_d1["bias"] != ev_h4["bias"]
        )
        htf_tier = {
            "bias": ev_h4["bias"],
            "confidence": ev_h4["confidence"] if not d1_opposes_h4 else max(45, ev_h4["confidence"] - 15),
            "agreement": not d1_opposes_h4,
            "primary_source": "H4 (D1 Partial)",
            "is_proxy": False,
        }
    else:
        htf_tier["is_proxy"] = False

    itf_tier = _combine_tier_bias(ev_h1, ev_m30, "ITF")
    etf_tier = _combine_tier_bias(ev_m15, ev_m5, "ETF")

    # Independent per-timeframe weights for genuine MTF alignment scoring (D1..M5)
    tf_weights = {
        "D1": 20.0 if ev_d1["bars_available"] >= 5 else (10.0 if ev_d1["bars_available"] >= 2 else 0.0),
        "H4": 22.0 if ev_h4["bars_available"] >= 2 else 0.0,
        "H1": 20.0 if ev_h1["bars_available"] >= 2 else 0.0,
        "M30": 14.0 if ev_m30["bars_available"] >= 2 else 0.0,
        "M15": 14.0 if ev_m15["bars_available"] >= 2 else 0.0,
        "M5": 10.0 if ev_m5["bars_available"] >= 2 else 0.0,
    }

    bull_tf_weight = 0.0
    bear_tf_weight = 0.0
    total_active_weight = 0.0
    for tf_k, ev in tf_evals.items():
        w = tf_weights[tf_k]
        if w <= 0:
            continue
        total_active_weight += w
        if ev["bias"] == "BULLISH":
            bull_tf_weight += w
        elif ev["bias"] == "BEARISH":
            bear_tf_weight += w

    # Tier dominance (respects HTF hierarchy while cross-checking all 6 individual TFs)
    tier_weights = [
        ("Higher (D1/H4)", htf_tier, 45.0),
        ("Intermediate (H1/M30)", itf_tier, 30.0),
        ("Entry (M15/M5)", etf_tier, 25.0),
    ]
    tier_bull_w = 0.0
    tier_bear_w = 0.0
    for _, t_info, w in tier_weights:
        scale = max(0.35, t_info["confidence"] / 100.0)
        if t_info["bias"] == "BULLISH":
            tier_bull_w += w * scale
        elif t_info["bias"] == "BEARISH":
            tier_bear_w += w * scale

    if tier_bull_w > tier_bear_w + 10.0 and bull_tf_weight >= bear_tf_weight:
        dominant = "BULLISH"
    elif tier_bear_w > tier_bull_w + 10.0 and bear_tf_weight >= bull_tf_weight:
        dominant = "BEARISH"
    else:
        dominant = "NEUTRAL"

    opposing_tfs: List[str] = []
    aligned_tfs: List[str] = []
    neutral_tfs: List[str] = []
    bull_tfs: List[str] = []
    bear_tfs: List[str] = []
    for tf_k, ev in tf_evals.items():
        if tf_weights[tf_k] <= 0:
            continue
        b = ev["bias"]
        if b == "BULLISH":
            bull_tfs.append(tf_k)
        elif b == "BEARISH":
            bear_tfs.append(tf_k)
        if b == "NEUTRAL":
            neutral_tfs.append(tf_k)
        elif dominant in ("BULLISH", "BEARISH"):
            if b == dominant:
                aligned_tfs.append(tf_k)
            else:
                opposing_tfs.append(tf_k)

    # When overall dominant bias is NEUTRAL yet active directional TFs oppose each other, record the conflict
    if dominant == "NEUTRAL" and bull_tfs and bear_tfs:
        opposing_tfs = list(bear_tfs if len(bull_tfs) >= len(bear_tfs) else bull_tfs)
        aligned_tfs = list(bull_tfs if len(bull_tfs) >= len(bear_tfs) else bear_tfs)

    # Calculate true alignment_score strictly from actual TF outputs
    if total_active_weight <= 0:
        alignment_score = 0.0
    elif dominant in ("BULLISH", "BEARISH"):
        agree_w = bull_tf_weight if dominant == "BULLISH" else bear_tf_weight
        oppose_w = bear_tf_weight if dominant == "BULLISH" else bull_tf_weight
        agree_pct = (agree_w / total_active_weight) * 100.0
        oppose_penalty = (oppose_w / total_active_weight) * 35.0
        alignment_score = round(max(0.0, min(100.0, agree_pct - oppose_penalty)), 1)
    else:
        diff_pct = abs(bull_tf_weight - bear_tf_weight) / total_active_weight * 100.0
        alignment_score = round(max(0.0, min(55.0, 48.0 - diff_pct)), 1)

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
        conflicts.append(f"Internal Higher Timeframe disagreement: D1({ev_d1['bias']}) vs H4({ev_h4['bias']})")
    if not itf_tier.get("agreement", True):
        conflicts.append(f"Internal Intermediate disagreement: H1({ev_h1['bias']}) vs M30({ev_m30['bias']})")
    if not etf_tier.get("agreement", True):
        conflicts.append(f"Internal Entry TF disagreement: M15({ev_m15['bias']}) vs M5({ev_m5['bias']})")

    # NEVER display >= 90% alignment when ANY active timeframe contradicts or stays NEUTRAL
    has_contradiction = len(opposing_tfs) > 0 or len(conflicts) > 0
    if has_contradiction:
        alignment_score = round(min(alignment_score, 84.0), 1)
    elif neutral_tfs:
        alignment_score = round(min(alignment_score, 88.0), 1)

    # Intraday alignment (1H + M30 + M15 + M5) so slow partial H4/D1 lags don't obscure clear intraday swings
    intra_weights = [("H1", ev_h1, 35.0), ("M30", ev_m30, 25.0), ("M15", ev_m15, 25.0), ("M5", ev_m5, 15.0)]
    intra_bull = sum(w for _, ev, w in intra_weights if ev["bars_available"] >= 2 and ev["bias"] == "BULLISH")
    intra_bear = sum(w for _, ev, w in intra_weights if ev["bars_available"] >= 2 and ev["bias"] == "BEARISH")
    intra_tot = sum(w for _, ev, w in intra_weights if ev["bars_available"] >= 2)
    if intra_tot > 0 and intra_bull > intra_bear + 10.0 and ev_h1["bias"] != "BEARISH":
        intraday_direction = "BULLISH"
        intraday_alignment = round((intra_bull / intra_tot) * 100.0, 1)
    elif intra_tot > 0 and intra_bear > intra_bull + 10.0 and ev_h1["bias"] != "BULLISH":
        intraday_direction = "BEARISH"
        intraday_alignment = round((intra_bear / intra_tot) * 100.0, 1)
    else:
        intraday_direction = "NEUTRAL"
        intraday_alignment = round(max(0.0, 50.0 - abs(intra_bull - intra_bear)), 1)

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
            "m1": ev_m1,
        },
        "timeframes": tf_evals,
        "m1_context": ev_m1,
        "dominant_direction": dominant,
        "intraday_direction": intraday_direction,
        "intraday_alignment_score": intraday_alignment,
        "htf_direction": htf_tier["bias"],
        "itf_direction": itf_tier["bias"],
        "etf_direction": etf_tier["bias"],
        "alignment_score": alignment_score,
        "aligned_timeframes": aligned_tfs,
        "opposing_timeframes": opposing_tfs,
        "neutral_timeframes": neutral_tfs,
        "contradiction_detected": has_contradiction,
        "conflicts": conflicts,
        "has_conflicts": len(conflicts) > 0 or len(opposing_tfs) > 0,
        "htf_bias": htf_tier["bias"],
        "itf_bias": itf_tier["bias"],
        "etf_bias": etf_tier["bias"],
        "summary": (
            f"HTF({htf_tier['bias']}) / ITF({itf_tier['bias']}) / Entry({etf_tier['bias']}) "
            f"[Alignment: {alignment_score:.0f}% | Intraday: {intraday_direction} {intraday_alignment:.0f}%]"
        ),
    }
