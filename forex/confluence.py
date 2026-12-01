"""Centralized Weighted 8-Strategy Institutional Confluence & Explainability Engine.

Evaluates all 8 institutional strategies with configurable weights, accounts for
spatial correlation (avoiding double/triple-counting stacked OB+FVG+OTE or
Sweep+Heatmap at the exact same price), and generates transparent:
- Confirming / Conflicting / Neutral strategy breakdowns
- Institutional 'WHY THIS SIGNAL WAS GENERATED' rationale
- Institutional 'WHY THIS SIGNAL WAS REJECTED' audit trail
- Structure invalidations and level references

Standard library only, Python 3.8+ compatible.
"""

from typing import Dict, List, Optional, Any


DEFAULT_STRATEGY_WEIGHTS: Dict[str, float] = {
    "smc_structure": 20.0,
    "order_blocks_fvg": 15.0,
    "liquidity_sweep": 15.0,
    "mtf_alignment": 15.0,
    "ict_sessions": 10.0,
    "fibonacci_ote": 10.0,
    "rsi_divergence": 5.0,
    "liquidity_heatmap": 10.0,
}


def normalize_strategy_weights(custom_weights: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """Validate and normalize configurable strategy weights (default total = 100%)."""
    weights = dict(DEFAULT_STRATEGY_WEIGHTS)
    if custom_weights and isinstance(custom_weights, dict):
        for k in list(weights.keys()):
            if k in custom_weights:
                try:
                    val = float(custom_weights[k])
                    if 0.0 <= val <= 100.0:
                        weights[k] = val
                except (TypeError, ValueError):
                    pass
    total = sum(weights.values())
    if total <= 0:
        return dict(DEFAULT_STRATEGY_WEIGHTS)
    if abs(total - 100.0) > 0.01:
        scale = 100.0 / total
        weights = {k: round(v * scale, 2) for k, v in weights.items()}
    return weights


def evaluate_weighted_strategies(
    *,
    symbol: str,
    current_price: float,
    atr: float,
    decimals: int,
    timestamp_utc: str,
    smc_data: Dict[str, Any],
    fib_data: Dict[str, Any],
    liq_data: Dict[str, Any],
    ict_data: Dict[str, Any],
    div_data: Dict[str, Any],
    mtf_data: Optional[Dict[str, Any]] = None,
    regime_data: Optional[Dict[str, Any]] = None,
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Produce standardized strategy evaluations + correlation-adjusted weighted scores."""
    w = normalize_strategy_weights(weights)
    buf = max(atr * 1.1, current_price * 0.0012 if current_price > 0 else 0.0005)
    mtf_data = mtf_data or {}
    regime_data = regime_data or {}

    struct = smc_data.get("structure", {}) or {}
    obs = smc_data.get("order_blocks", {}) or {}
    fvgs = smc_data.get("fvgs", {}) or {}
    ob_fvg_overlap = smc_data.get("ob_fvg_confluences") or []

    latest_bos = struct.get("latest_bos")
    latest_choch = struct.get("latest_choch")
    smc_trend = smc_data.get("trend", "NEUTRAL")

    strategies: List[Dict[str, Any]] = []

    # 1. SMC Market Structure (20%)
    s1_dir = "NEUTRAL"
    s1_conf = 25
    s1_status = "NEUTRAL"
    s1_expl = "Structure consolidating without decisive BOS or CHoCH."
    s1_levels: Dict[str, Any] = {
        "bos": latest_bos.get("price") if latest_bos else None,
        "choch": latest_choch.get("price") if latest_choch else None,
        "dealing_zone": (smc_data.get("dealing_range") or {}).get("zone"),
    }
    s1_inv = ["Opposite 5m candle close breaking recent structural pivot"]

    if latest_choch:
        s1_dir = latest_choch.get("direction", "NEUTRAL")
        s1_conf = 90 if smc_trend == s1_dir else 75
        s1_status = "CONFIRMED"
        s1_expl = f"{s1_dir} CHoCH confirmed at {latest_choch['price']} (Trend: {smc_trend})."
    elif latest_bos and smc_trend in ("BULLISH", "BEARISH"):
        s1_dir = smc_trend
        s1_conf = 95 if latest_bos.get("direction") == smc_trend else 65
        s1_status = "CONFIRMED"
        s1_expl = f"{smc_trend} structure (HH/HL or LH/LL) backed by BOS at {latest_bos['price']}."
    elif smc_trend in ("BULLISH", "BEARISH"):
        s1_dir = smc_trend
        s1_conf = 70
        s1_status = "SUPPORTING"
        s1_expl = f"Swing sequence leans {smc_trend}; awaiting fresh BOS break."

    strategies.append({
        "id": "smc_structure",
        "num": 1,
        "name": "SMC Market Structure",
        "direction": s1_dir,
        "confirmation_status": s1_status,
        "weight_pct": w["smc_structure"],
        "confidence_pct": s1_conf,
        "raw_contribution": round(w["smc_structure"] * (s1_conf / 100.0), 2) if s1_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,  # populated after correlation check
        "relevant_levels": s1_levels,
        "timestamp": timestamp_utc,
        "explanation": s1_expl,
        "invalidations": s1_inv,
    })

    # 2. Order Blocks & FVG (15%)
    inside_ob = obs.get("inside_order_block")
    inside_fvg = fvgs.get("inside_fvg")
    nearest_d = obs.get("nearest_demand")
    nearest_s = obs.get("nearest_supply")

    s2_dir = "NEUTRAL"
    s2_conf = 25
    s2_status = "NEUTRAL"
    s2_expl = "Price is trading between Demand and Supply zones."
    s2_zone_mid: Optional[float] = None
    s2_inv: List[str] = []

    bull_zone_hit = bool(
        (inside_ob and inside_ob.get("type") == "BULLISH_OB")
        or (inside_fvg and inside_fvg.get("type") == "BULLISH_FVG")
        or (nearest_d and abs(current_price - nearest_d["top"]) <= buf)
    )
    bear_zone_hit = bool(
        (inside_ob and inside_ob.get("type") == "BEARISH_OB")
        or (inside_fvg and inside_fvg.get("type") == "BEARISH_FVG")
        or (nearest_s and abs(current_price - nearest_s["bottom"]) <= buf)
    )

    if bull_zone_hit and not bear_zone_hit:
        s2_dir = "BULLISH"
        has_both = bool((inside_ob and inside_ob.get("type") == "BULLISH_OB") and (inside_fvg and inside_fvg.get("type") == "BULLISH_FVG")) or any(c.get("direction") == "BULLISH" for c in ob_fvg_overlap)
        s2_conf = 95 if has_both else 80
        s2_status = "CONFIRMED"
        s2_zone_mid = inside_ob["mean_threshold"] if inside_ob else (nearest_d["top"] if nearest_d else (inside_fvg["consequent_encroachment"] if inside_fvg else None))
        s2_expl = "Price actively mitigating institutional Demand OB / Validated Bullish FVG."
        if nearest_d:
            s2_inv.append(f"Invalidation below Demand OB bottom ({nearest_d['bottom']})")
    elif bear_zone_hit and not bull_zone_hit:
        s2_dir = "BEARISH"
        has_both = bool((inside_ob and inside_ob.get("type") == "BEARISH_OB") and (inside_fvg and inside_fvg.get("type") == "BEARISH_FVG")) or any(c.get("direction") == "BEARISH" for c in ob_fvg_overlap)
        s2_conf = 95 if has_both else 80
        s2_status = "CONFIRMED"
        s2_zone_mid = inside_ob["mean_threshold"] if inside_ob else (nearest_s["bottom"] if nearest_s else (inside_fvg["consequent_encroachment"] if inside_fvg else None))
        s2_expl = "Price actively rejecting institutional Supply OB / Validated Bearish FVG."
        if nearest_s:
            s2_inv.append(f"Invalidation above Supply OB top ({nearest_s['top']})")
    else:
        s2_inv.append("Zone requires displacement mitigation")

    strategies.append({
        "id": "order_blocks_fvg",
        "num": 2,
        "name": "Order Blocks & FVG",
        "direction": s2_dir,
        "confirmation_status": s2_status,
        "weight_pct": w["order_blocks_fvg"],
        "confidence_pct": s2_conf,
        "raw_contribution": round(w["order_blocks_fvg"] * (s2_conf / 100.0), 2) if s2_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,
        "relevant_levels": {
            "nearest_demand": nearest_d,
            "nearest_supply": nearest_s,
            "inside_fvg": inside_fvg,
            "ob_fvg_overlap_count": len(ob_fvg_overlap),
            "zone_mid": s2_zone_mid,
        },
        "timestamp": timestamp_utc,
        "explanation": s2_expl,
        "invalidations": s2_inv,
    })

    # 3. Liquidity Sweeps & Turtle Soup (15%)
    sweeps = liq_data.get("sweeps", {}) or {}
    recent_sweeps = sweeps.get("recent_sweeps") or []
    latest_sw = sweeps.get("latest_sweep") or {}
    s3_dir = "NEUTRAL"
    s3_conf = 20
    s3_status = "NEUTRAL"
    s3_lvl: Optional[float] = None
    s3_expl = "Monitoring BSL/SSL pools, EQH/EQL, and PDH/PDL for sweep + reclaim."
    s3_inv = ["Requires wick raid followed by candle reclaim back inside swept level"]

    if sweeps.get("has_bullish_sweep") and not sweeps.get("has_bearish_sweep"):
        reclaim_ok = bool(latest_sw.get("reclaim_confirmed", True))
        s3_dir = "BULLISH"
        s3_conf = 90 if reclaim_ok else 60
        s3_status = "CONFIRMED" if reclaim_ok else "SUPPORTING"
        s3_lvl = latest_sw.get("level_price") or liq_data.get("ssl_target")
        s3_expl = f"Sell-Side Liquidity (SSL) swept at {s3_lvl} with candle reclaim."
        s3_inv = [f"Invalidation below sweep low wick ({latest_sw.get('low_wick')})"]
    elif sweeps.get("has_bearish_sweep") and not sweeps.get("has_bullish_sweep"):
        reclaim_ok = bool(latest_sw.get("reclaim_confirmed", True))
        s3_dir = "BEARISH"
        s3_conf = 90 if reclaim_ok else 60
        s3_status = "CONFIRMED" if reclaim_ok else "SUPPORTING"
        s3_lvl = latest_sw.get("level_price") or liq_data.get("bsl_target")
        s3_expl = f"Buy-Side Liquidity (BSL) swept at {s3_lvl} with candle reclaim."
        s3_inv = [f"Invalidation above sweep high wick ({latest_sw.get('high_wick')})"]

    strategies.append({
        "id": "liquidity_sweep",
        "num": 3,
        "name": "Liquidity Sweeps & Turtle Soup",
        "direction": s3_dir,
        "confirmation_status": s3_status,
        "weight_pct": w["liquidity_sweep"],
        "confidence_pct": s3_conf,
        "raw_contribution": round(w["liquidity_sweep"] * (s3_conf / 100.0), 2) if s3_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,
        "relevant_levels": {
            "bsl_target": liq_data.get("bsl_target"),
            "ssl_target": liq_data.get("ssl_target"),
            "swept_level": s3_lvl,
            "pdh": (liq_data.get("daily_and_session_levels") or {}).get("pdh"),
            "pdl": (liq_data.get("daily_and_session_levels") or {}).get("pdl"),
        },
        "timestamp": timestamp_utc,
        "explanation": s3_expl,
        "invalidations": s3_inv,
    })

    # 4. Multi-Timeframe Alignment (15%)
    s4_dir = mtf_data.get("dominant_direction", "NEUTRAL")
    s4_align = float(mtf_data.get("alignment_score", 0.0) or 0.0)
    s4_conflicts = mtf_data.get("conflicts") or []
    if s4_dir in ("BULLISH", "BEARISH"):
        s4_conf = int(round(s4_align))
        s4_status = "CONFIRMED" if not s4_conflicts and s4_align >= 70 else ("CONFLICTING" if s4_conflicts else "SUPPORTING")
        s4_expl = mtf_data.get("summary") or f"Multi-timeframe hierarchy aligns {s4_dir} ({s4_align:.0f}%)."
    else:
        s4_conf = 25
        s4_status = "CONFLICTING" if s4_conflicts else "NEUTRAL"
        s4_expl = s4_conflicts[0] if s4_conflicts else "HTF/ITF/Entry timeframes lack directional alignment."

    strategies.append({
        "id": "mtf_alignment",
        "num": 4,
        "name": "Multi-Timeframe Alignment (D1/H4/H1/M15/M5)",
        "direction": s4_dir,
        "confirmation_status": s4_status,
        "weight_pct": w["mtf_alignment"],
        "confidence_pct": s4_conf,
        "raw_contribution": round(w["mtf_alignment"] * (s4_conf / 100.0), 2) if s4_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,
        "relevant_levels": {
            "htf_bias": mtf_data.get("htf_bias", "NEUTRAL"),
            "itf_bias": mtf_data.get("itf_bias", "NEUTRAL"),
            "etf_bias": mtf_data.get("etf_bias", "NEUTRAL"),
            "alignment_score": s4_align,
        },
        "timestamp": timestamp_utc,
        "explanation": s4_expl,
        "invalidations": s4_conflicts if s4_conflicts else ["Higher Timeframe reversal"],
    })

    # 5. ICT Sessions & Killzones (10%)
    kz = ict_data.get("killzones", {}) or {}
    judas = ict_data.get("judas_swing", {}) or {}
    is_kz = bool(kz.get("is_killzone_active") or kz.get("is_silver_bullet_active"))
    s5_dir = "NEUTRAL"
    s5_conf = 20
    s5_status = "NEUTRAL"
    s5_expl = f"Outside active ICT Killzone ({kz.get('primary_session', 'Off-Peak')})."

    if judas.get("detected"):
        s5_dir = "BULLISH" if judas.get("bias") == "LONG" else "BEARISH"
        s5_conf = 95
        s5_status = "CONFIRMED"
        s5_expl = judas.get("description") or f"Judas Swing {s5_dir} reversal inside session window."
    elif is_kz:
        # Killzone amplifies whichever structural bias is active without inventing a standalone side
        s5_dir = s1_dir if s1_dir in ("BULLISH", "BEARISH") else (mtf_data.get("htf_bias") if mtf_data.get("htf_bias") in ("BULLISH", "BEARISH") else "NEUTRAL")
        s5_conf = 80 if s5_dir != "NEUTRAL" else 50
        s5_status = "SUPPORTING"
        sess_names = ", ".join(k["name"] for k in (kz.get("active_killzones") or [])) or "Silver Bullet"
        s5_expl = f"Active high-liquidity session window ({sess_names})."

    strategies.append({
        "id": "ict_sessions",
        "num": 5,
        "name": "ICT Killzones & Sessions",
        "direction": s5_dir,
        "confirmation_status": s5_status,
        "weight_pct": w["ict_sessions"],
        "confidence_pct": s5_conf,
        "raw_contribution": round(w["ict_sessions"] * (s5_conf / 100.0), 2) if s5_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,
        "relevant_levels": ict_data.get("session_liquidity") or {},
        "timestamp": timestamp_utc,
        "explanation": s5_expl,
        "invalidations": ["Outside London/NY/Overlap configured killzone windows"],
    })

    # 6. Fibonacci Retracement & ICT OTE (10%)
    zone = fib_data.get("zone", "EQUILIBRIUM")
    in_ote = bool(fib_data.get("in_ote_zone"))
    sweet = fib_data.get("ote_sweet_spot")
    s6_dir = "NEUTRAL"
    s6_conf = 20
    s6_status = "NEUTRAL"
    s6_expl = f"Price at Equilibrium ({fib_data.get('equilibrium')}); awaiting retracement into 0.618-0.786 OTE."

    if zone == "DISCOUNT":
        s6_dir = "BULLISH"
        s6_conf = 90 if in_ote else 60
        s6_status = "CONFIRMED" if in_ote else "SUPPORTING"
        s6_expl = f"Discount zone (<50% Eq){' inside OTE Golden Pocket (0.705: ' + str(sweet) + ')' if in_ote else ''}."
    elif zone == "PREMIUM":
        s6_dir = "BEARISH"
        s6_conf = 90 if in_ote else 60
        s6_status = "CONFIRMED" if in_ote else "SUPPORTING"
        s6_expl = f"Premium zone (>50% Eq){' inside OTE Golden Pocket (0.705: ' + str(sweet) + ')' if in_ote else ''}."

    strategies.append({
        "id": "fibonacci_ote",
        "num": 6,
        "name": "Fibonacci Retracement & ICT OTE (0.618-0.786)",
        "direction": s6_dir,
        "confirmation_status": s6_status,
        "weight_pct": w["fibonacci_ote"],
        "confidence_pct": s6_conf,
        "raw_contribution": round(w["fibonacci_ote"] * (s6_conf / 100.0), 2) if s6_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,
        "relevant_levels": {
            "equilibrium": fib_data.get("equilibrium"),
            "ote_sweet_spot_0_705": sweet,
            "zone": zone,
            "in_ote": in_ote,
        },
        "timestamp": timestamp_utc,
        "explanation": s6_expl,
        "invalidations": ["Requires structural confirmation; Fib alone never triggers entries"],
    })

    # 7. RSI Hidden & Regular Divergence (5% - Supporting Confirmation Only)
    s7_dir = "NEUTRAL"
    s7_conf = 0
    s7_status = "NEUTRAL"
    s7_expl = "Scanning confirmed fractal pivots for non-repainting RSI divergence."
    if div_data.get("detected"):
        b = div_data.get("bias", "NEUTRAL")
        s7_dir = "BULLISH" if b == "BUY" else ("BEARISH" if b == "SELL" else "NEUTRAL")
        s7_conf = 90 if div_data.get("is_continuation") else 70
        s7_status = "SUPPORTING"
        s7_expl = f"{div_data.get('description')} (Supporting confirmation only)."

    strategies.append({
        "id": "rsi_divergence",
        "num": 7,
        "name": "RSI Hidden Divergence",
        "direction": s7_dir,
        "confirmation_status": s7_status,
        "weight_pct": w["rsi_divergence"],
        "confidence_pct": s7_conf,
        "raw_contribution": round(w["rsi_divergence"] * (s7_conf / 100.0), 2) if s7_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,
        "relevant_levels": div_data.get("details") or {},
        "timestamp": timestamp_utc,
        "explanation": s7_expl,
        "invalidations": ["Supporting signal only; invalidated if swing pivot breaks"],
    })

    # 8. Liquidity Heatmap Proxy (10%)
    hm = liq_data.get("heatmap", {}) or {}
    m_bias = hm.get("magnet_bias", "BALANCED")
    h_bsl = hm.get("hottest_bsl") or {}
    h_ssl = hm.get("hottest_ssl") or {}
    hm_target = hm.get("magnet_target")
    if m_bias == "BULLISH_MAGNET":
        s8_dir = "BULLISH"
        s8_conf = min(100, int(h_bsl.get("intensity", hm.get("total_bsl_heat", 60))))
        s8_status = "CONFIRMED" if s8_conf >= 70 else "SUPPORTING"
        s8_expl = f"OHLCV proxy heatmap shows dense BSL stop magnet at {hm_target} (Heat {s8_conf}%)."
    elif m_bias == "BEARISH_MAGNET":
        s8_dir = "BEARISH"
        s8_conf = min(100, int(h_ssl.get("intensity", hm.get("total_ssl_heat", 60))))
        s8_status = "CONFIRMED" if s8_conf >= 70 else "SUPPORTING"
        s8_expl = f"OHLCV proxy heatmap shows dense SSL stop magnet at {hm_target} (Heat {s8_conf}%)."
    else:
        s8_dir = "NEUTRAL"
        s8_conf = 30
        s8_status = "NEUTRAL"
        s8_expl = f"Liquidity heatmap balanced between BSL ({hm.get('total_bsl_heat', 0)}%) and SSL ({hm.get('total_ssl_heat', 0)}%)."

    strategies.append({
        "id": "liquidity_heatmap",
        "num": 8,
        "name": "Liquidity Heatmap (OHLCV Cluster Proxy)",
        "direction": s8_dir,
        "confirmation_status": s8_status,
        "weight_pct": w["liquidity_heatmap"],
        "confidence_pct": s8_conf,
        "raw_contribution": round(w["liquidity_heatmap"] * (s8_conf / 100.0), 2) if s8_dir != "NEUTRAL" else 0.0,
        "effective_contribution": 0.0,
        "relevant_levels": {
            "hottest_bsl": h_bsl.get("mid_price"),
            "hottest_ssl": h_ssl.get("mid_price"),
            "magnet_target": hm_target,
            "is_real_orderbook": False,
        },
        "timestamp": timestamp_utc,
        "explanation": s8_expl,
        "invalidations": ["Cluster absorbed once swept through without follow-through"],
    })

    # Apply Correlation Deduplication (prevent OB + FVG + Fib OTE or Sweep + Heatmap double-counting)
    correlation_adjustments: List[str] = []
    discount_total = 0.0
    for s in strategies:
        s["effective_contribution"] = s["raw_contribution"]

    strat_map = {s["id"]: s for s in strategies}
    s_ob = strat_map["order_blocks_fvg"]
    s_fib = strat_map["fibonacci_ote"]
    s_sw = strat_map["liquidity_sweep"]
    s_hm = strat_map["liquidity_heatmap"]

    # Overlap check 1: Fibonacci OTE located at exact same zone & direction as Order Block / FVG
    if s_ob["direction"] in ("BULLISH", "BEARISH") and s_fib["direction"] == s_ob["direction"] and s_fib["raw_contribution"] > 0:
        ob_mid = s_ob["relevant_levels"].get("zone_mid") or current_price
        ote_mid = s_fib["relevant_levels"].get("ote_sweet_spot_0_705")
        if ote_mid is not None and abs(float(ob_mid) - float(ote_mid)) <= buf * 1.5:
            discounted = round(s_fib["raw_contribution"] * 0.55, 2)
            saved = round(s_fib["raw_contribution"] - discounted, 2)
            s_fib["effective_contribution"] = discounted
            s_fib["explanation"] += " [Correlation Damped: coincides with OB/FVG zone]"
            discount_total += saved
            correlation_adjustments.append(
                f"OB/FVG + Fib OTE spatial overlap at {float(ote_mid):.{decimals}f} (-{saved:.1f} pts deduplicated)"
            )

    # Overlap check 2: Liquidity Sweep & Heatmap referencing same liquidity pool direction/price
    if s_sw["direction"] in ("BULLISH", "BEARISH") and s_hm["direction"] == s_sw["direction"] and s_hm["raw_contribution"] > 0:
        sw_lvl = s_sw["relevant_levels"].get("swept_level")
        hm_lvl = s_hm["relevant_levels"].get("hottest_ssl" if s_hm["direction"] == "BULLISH" else "hottest_bsl")
        if sw_lvl is not None and hm_lvl is not None and abs(float(sw_lvl) - float(hm_lvl)) <= buf * 2.0:
            discounted = round(s_hm["raw_contribution"] * 0.60, 2)
            saved = round(s_hm["raw_contribution"] - discounted, 2)
            s_hm["effective_contribution"] = discounted
            s_hm["explanation"] += " [Correlation Damped: shares same liquidity pool as Sweep]"
            discount_total += saved
            correlation_adjustments.append(
                f"Liquidity Sweep + Heatmap overlap near {float(sw_lvl):.{decimals}f} (-{saved:.1f} pts deduplicated)"
            )

    weighted_bull = round(sum(s["effective_contribution"] for s in strategies if s["direction"] == "BULLISH"), 1)
    weighted_bear = round(sum(s["effective_contribution"] for s in strategies if s["direction"] == "BEARISH"), 1)

    return {
        "weights": w,
        "strategies": strategies,
        "weighted_bullish_score": min(100.0, weighted_bull),
        "weighted_bearish_score": min(100.0, weighted_bear),
        "correlation_adjustments": correlation_adjustments,
        "correlation_discount_total": round(discount_total, 2),
        "regime": regime_data.get("regime", "Range / Consolidation"),
    }


def summarize_strategy_conflicts(
    strategies: List[Dict[str, Any]],
    target_direction: str,
) -> Dict[str, List[Dict[str, str]]]:
    """Partition the 8 strategies into confirming, conflicting, and neutral lists."""
    confirming: List[Dict[str, str]] = []
    conflicting: List[Dict[str, str]] = []
    neutral: List[Dict[str, str]] = []

    for s in strategies:
        entry = {
            "id": s["id"],
            "name": s["name"],
            "direction": s["direction"],
            "weight_pct": s["weight_pct"],
            "effective_contribution": s["effective_contribution"],
            "explanation": s["explanation"],
        }
        if target_direction in ("BULLISH", "BUY"):
            if s["direction"] == "BULLISH":
                confirming.append(entry)
            elif s["direction"] == "BEARISH":
                conflicting.append(entry)
            else:
                neutral.append(entry)
        elif target_direction in ("BEARISH", "SELL"):
            if s["direction"] == "BEARISH":
                confirming.append(entry)
            elif s["direction"] == "BULLISH":
                conflicting.append(entry)
            else:
                neutral.append(entry)
        else:
            if s["direction"] in ("BULLISH", "BEARISH"):
                conflicting.append(entry)
            else:
                neutral.append(entry)

    return {
        "confirming": confirming,
        "conflicting": conflicting,
        "neutral": neutral,
    }
