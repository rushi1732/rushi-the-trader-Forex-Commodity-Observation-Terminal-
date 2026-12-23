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
from .profiles import get_instrument_profile, DEFAULT_DUAL_ENGINE_WEIGHTS
from .pairs import to_pips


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
        disp_ok = bool(latest_sw.get("displacement_confirmed", True))
        struct_ok = (s1_dir == "BULLISH")
        s3_dir = "BULLISH"
        if reclaim_ok and (disp_ok or struct_ok):
            s3_conf = 90 if (disp_ok and struct_ok) else 80
            s3_status = "CONFIRMED" if struct_ok else "SUPPORTING"
            s3_expl = f"Sell-Side Liquidity (SSL) swept at {latest_sw.get('level_price') or liq_data.get('ssl_target')} with reclaim" + (" & structure alignment." if struct_ok else " (awaiting structure confirmation).")
        else:
            s3_conf = 55
            s3_status = "SUPPORTING"
            s3_expl = f"SSL sweep detected at {latest_sw.get('level_price') or liq_data.get('ssl_target')}; pending structure & displacement confirmation."
        s3_lvl = latest_sw.get("level_price") or liq_data.get("ssl_target")
        s3_inv = [f"Invalidation below sweep low wick ({latest_sw.get('low_wick')})"]
    elif sweeps.get("has_bearish_sweep") and not sweeps.get("has_bullish_sweep"):
        reclaim_ok = bool(latest_sw.get("reclaim_confirmed", True))
        disp_ok = bool(latest_sw.get("displacement_confirmed", True))
        struct_ok = (s1_dir == "BEARISH")
        s3_dir = "BEARISH"
        if reclaim_ok and (disp_ok or struct_ok):
            s3_conf = 90 if (disp_ok and struct_ok) else 80
            s3_status = "CONFIRMED" if struct_ok else "SUPPORTING"
            s3_expl = f"Buy-Side Liquidity (BSL) swept at {latest_sw.get('level_price') or liq_data.get('bsl_target')} with reclaim" + (" & structure alignment." if struct_ok else " (awaiting structure confirmation).")
        else:
            s3_conf = 55
            s3_status = "SUPPORTING"
            s3_expl = f"BSL sweep detected at {latest_sw.get('level_price') or liq_data.get('bsl_target')}; pending structure & displacement confirmation."
        s3_lvl = latest_sw.get("level_price") or liq_data.get("bsl_target")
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


def validate_entry_zones(
    symbol: str,
    current_price: float,
    atr: float,
    decimals: int,
    pip_size: float,
    smc_data: Dict[str, Any],
    fib_data: Dict[str, Any],
    liq_data: Dict[str, Any],
    candles_count: int = 0,
    ema9: Optional[float] = None,
    ema21: Optional[float] = None,
    is_bullish_momentum: bool = False,
    is_bearish_momentum: bool = False,
    bullish_candle_confirmed: bool = True,
    bearish_candle_confirmed: bool = True,
    extra_bullish_zones: Optional[List[str]] = None,
    extra_bearish_zones: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Centralized Entry Zone Validation Engine.
    Evaluates Demand/Supply, validated Order Blocks, validated FVGs, OTE, and confirmed Sweeps
    against ONE consistent snapshot price. Never classifies the same price as both INSIDE and OUTSIDE.
    """
    canon = (symbol or "").upper()
    is_btc = "BTC" in canon
    atr_safe = max(pip_size * 2.0, float(atr or 0.0))

    ob_data = (smc_data or {}).get("order_blocks") or {}
    fvg_data = (smc_data or {}).get("fvgs") or {}
    struct = (smc_data or {}).get("structure") or {}

    inside_ob = ob_data.get("inside_order_block")
    if inside_ob and not inside_ob.get("valid", not inside_ob.get("mitigated", False)):
        inside_ob = None
    nearest_demand = ob_data.get("nearest_demand")
    if nearest_demand and not nearest_demand.get("valid", not nearest_demand.get("mitigated", False)):
        nearest_demand = None
    nearest_supply = ob_data.get("nearest_supply")
    if nearest_supply and not nearest_supply.get("valid", not nearest_supply.get("mitigated", False)):
        nearest_supply = None

    inside_fvg = fvg_data.get("inside_fvg")
    if inside_fvg and not inside_fvg.get("valid", not inside_fvg.get("filled", False)):
        inside_fvg = None

    phys_bull: List[Dict[str, str]] = []
    phys_bear: List[Dict[str, str]] = []

    def _add_z(target: List[Dict[str, str]], ztype: str, label: str, status_tag: str) -> None:
        if not any(z["label"] == label for z in target):
            target.append({"type": ztype, "label": label, "status": status_tag})

    # 1. Validated Order Block / Demand & Supply Zone containment
    if inside_ob:
        if inside_ob.get("type") == "BULLISH_OB":
            _add_z(phys_bull, "ORDER_BLOCK", f"Bullish Order Block ({inside_ob['bottom']} - {inside_ob['top']})", "INSIDE ORDER BLOCK")
        elif inside_ob.get("type") == "BEARISH_OB":
            _add_z(phys_bear, "ORDER_BLOCK", f"Bearish Order Block ({inside_ob['bottom']} - {inside_ob['top']})", "INSIDE ORDER BLOCK")

    if nearest_demand and nearest_demand["bottom"] <= current_price <= nearest_demand["top"]:
        _add_z(phys_bull, "DEMAND_ZONE", f"Bullish Demand Zone ({nearest_demand['bottom']} - {nearest_demand['top']})", "INSIDE DEMAND ZONE")
    if nearest_supply and nearest_supply["bottom"] <= current_price <= nearest_supply["top"]:
        _add_z(phys_bear, "SUPPLY_ZONE", f"Bearish Supply Zone ({nearest_supply['bottom']} - {nearest_supply['top']})", "INSIDE SUPPLY ZONE")

    ob_mit_buf = max(80.0, current_price * 0.0012) if is_btc else max(pip_size * 5, pip_size * 6.0)
    if nearest_demand and abs(current_price - nearest_demand["top"]) <= ob_mit_buf:
        _add_z(phys_bull, "DEMAND_ZONE", f"Bullish Demand Mitigation Zone ({nearest_demand['bottom']:.{decimals}f} - {nearest_demand['top']:.{decimals}f})", "INSIDE DEMAND ZONE")
    if nearest_supply and abs(current_price - nearest_supply["bottom"]) <= ob_mit_buf:
        _add_z(phys_bear, "SUPPLY_ZONE", f"Bearish Supply Mitigation Zone ({nearest_supply['bottom']:.{decimals}f} - {nearest_supply['top']:.{decimals}f})", "INSIDE SUPPLY ZONE")

    # 2. Validated Fair Value Gap (FVG) containment
    if inside_fvg:
        if inside_fvg.get("type") == "BULLISH_FVG":
            _add_z(phys_bull, "FVG", f"Bullish FVG Zone ({inside_fvg['bottom']} - {inside_fvg['top']})", "INSIDE FVG")
        elif inside_fvg.get("type") == "BEARISH_FVG":
            _add_z(phys_bear, "FVG", f"Bearish FVG Zone ({inside_fvg['bottom']} - {inside_fvg['top']})", "INSIDE FVG")

    # 3. Fibonacci Optimal Trade Entry (OTE 0.618 - 0.786)
    zone = (fib_data or {}).get("zone", "EQUILIBRIUM")
    if (fib_data or {}).get("in_ote_zone") and (fib_data or {}).get("levels"):
        sh_p = float((fib_data.get("swing_high") or {}).get("price", 0.0))
        sl_p = float((fib_data.get("swing_low") or {}).get("price", 0.0))
        if candles_count < 50 or (sh_p - sl_p) >= atr_safe * 4.5:
            ote_top = (fib_data.get("ote_zone") or {}).get("top", 0)
            ote_bot = (fib_data.get("ote_zone") or {}).get("bottom", 0)
            ote_rng = f"({min(ote_top, ote_bot):.{decimals}f} - {max(ote_top, ote_bot):.{decimals}f})"
            if zone == "DISCOUNT":
                _add_z(phys_bull, "OTE", f"Fibonacci Discount OTE Zone {ote_rng}", "WAITING FOR CONFIRMATION")
            elif zone == "PREMIUM":
                _add_z(phys_bear, "OTE", f"Fibonacci Premium OTE Zone {ote_rng}", "WAITING FOR CONFIRMATION")

    # 4. Confirmed Liquidity Sweep Zone (with tight proximity & recent window)
    sweeps = ((liq_data or {}).get("sweeps") or {}).get("recent_sweeps") or []
    sw_buf = max(120.0, current_price * 0.0018) if is_btc else max(pip_size * 12, pip_size * 15.0)
    look_sw_start = max(0, candles_count - 3) if candles_count else 0
    rec_ssl = [s for s in sweeps if s.get("sentiment") == "BULLISH" and s.get("candle_index", 0) >= look_sw_start]
    if rec_ssl and abs(current_price - rec_ssl[-1]["level_price"]) <= sw_buf:
        _add_z(phys_bull, "LIQUIDITY_SWEEP", f"Turtle Soup SSL Sweep Zone at {rec_ssl[-1]['level_price']:.{decimals}f}", "WAITING FOR CONFIRMATION")
    rec_bsl = [s for s in sweeps if s.get("sentiment") == "BEARISH" and s.get("candle_index", 0) >= look_sw_start]
    if rec_bsl and abs(current_price - rec_bsl[-1]["level_price"]) <= sw_buf:
        _add_z(phys_bear, "LIQUIDITY_SWEEP", f"Turtle Soup BSL Sweep Zone at {rec_bsl[-1]['level_price']:.{decimals}f}", "WAITING FOR CONFIRMATION")

    # 5. BOS / CHoCH Retest & Dynamic EMA Value Area
    latest_bos = struct.get("latest_bos")
    latest_choch = struct.get("latest_choch")
    bos_age = (candles_count - 1 - latest_bos.get("broken_at_index", 0)) if (latest_bos and candles_count) else 999
    choch_age = (candles_count - 1 - latest_choch.get("broken_at_index", 0)) if (latest_choch and candles_count) else 999
    bos_buf = max(100.0, current_price * 0.0015) if is_btc else max(pip_size * 10, pip_size * 12.0)
    min_bos_age = 2 if candles_count >= 50 else 0
    if latest_bos and min_bos_age <= bos_age <= 8 and abs(current_price - latest_bos["price"]) <= bos_buf:
        if latest_bos.get("direction") == "BULLISH":
            _add_z(phys_bull, "BOS_RETEST", f"Bullish BOS Retest & Continuation Zone at {latest_bos['price']:.{decimals}f}", "WAITING FOR CONFIRMATION")
        elif latest_bos.get("direction") == "BEARISH":
            _add_z(phys_bear, "BOS_RETEST", f"Bearish BOS Retest & Continuation Zone at {latest_bos['price']:.{decimals}f}", "WAITING FOR CONFIRMATION")
    elif latest_choch and min_bos_age <= choch_age <= 8 and abs(current_price - latest_choch["price"]) <= bos_buf:
        if latest_choch.get("direction") == "BULLISH":
            _add_z(phys_bull, "CHOCH_RETEST", f"Bullish CHoCH Retest & Reversal Zone at {latest_choch['price']:.{decimals}f}", "WAITING FOR CONFIRMATION")
        elif latest_choch.get("direction") == "BEARISH":
            _add_z(phys_bear, "CHOCH_RETEST", f"Bearish CHoCH Retest & Reversal Zone at {latest_choch['price']:.{decimals}f}", "WAITING FOR CONFIRMATION")

    ema_buf = max(50.0, current_price * 0.0008) if is_btc else max(pip_size * 6, pip_size * 8.0)
    if is_bullish_momentum and ema9 and ema21 and zone != "PREMIUM":
        if current_price >= ema21 and abs(current_price - ema9) <= ema_buf:
            _add_z(phys_bull, "EMA_VALUE", f"Dynamic Institutional EMA-9/21 Support Zone ({ema9:.{decimals}f})", "WAITING FOR CONFIRMATION")
    elif is_bearish_momentum and ema9 and ema21 and zone != "DISCOUNT":
        if current_price <= ema21 and abs(current_price - ema9) <= ema_buf:
            _add_z(phys_bear, "EMA_VALUE", f"Dynamic Institutional EMA-9/21 Resistance Zone ({ema9:.{decimals}f})", "WAITING FOR CONFIRMATION")

    for lbl in (extra_bullish_zones or []):
        _add_z(phys_bull, "PRECISION_ZONE", lbl, "INSIDE DEMAND ZONE")
    for lbl in (extra_bearish_zones or []):
        _add_z(phys_bear, "PRECISION_ZONE", lbl, "INSIDE SUPPLY ZONE")

    in_bull = len(phys_bull) > 0
    in_bear = len(phys_bear) > 0
    is_inside_any = in_bull or in_bear

    if not is_inside_any:
        status = "OUTSIDE ENTRY ZONE"
        direction = "NEUTRAL"
        primary = None
    else:
        # Prioritize concrete physical zone status matching confirmation state
        all_candidates = (
            [(z, "BULLISH", bullish_candle_confirmed) for z in phys_bull]
            + [(z, "BEARISH", bearish_candle_confirmed) for z in phys_bear]
        )
        priority_order = {"ORDER_BLOCK": 1, "FVG": 2, "DEMAND_ZONE": 3, "SUPPLY_ZONE": 3, "PRECISION_ZONE": 4, "OTE": 5, "LIQUIDITY_SWEEP": 6, "BOS_RETEST": 7, "CHOCH_RETEST": 7, "EMA_VALUE": 8}
        all_candidates.sort(key=lambda item: priority_order.get(item[0]["type"], 99))
        top_z, top_dir, candle_ok = all_candidates[0]
        primary = top_z
        if in_bull and in_bear:
            direction = "CONFLICT"
            status = top_z["status"] if candle_ok else "WAITING FOR CONFIRMATION"
        else:
            direction = top_dir
            if top_z["type"] in ("ORDER_BLOCK", "FVG", "DEMAND_ZONE", "SUPPLY_ZONE"):
                status = top_z["status"] if candle_ok else "WAITING FOR CONFIRMATION"
            else:
                status = "WAITING FOR CONFIRMATION"

    return {
        "status": status,
        "direction": direction,
        "is_inside_any_zone": is_inside_any,
        "inside_bullish_zone": in_bull,
        "inside_bearish_zone": in_bear,
        "physical_bullish_zones": [z["label"] for z in phys_bull],
        "physical_bearish_zones": [z["label"] for z in phys_bear],
        "primary_zone": primary["label"] if primary else None,
        "primary_zone_type": primary["type"] if primary else None,
        "snapshot_price": current_price,
        "consistency_verified": (status == "OUTSIDE ENTRY ZONE") == (not is_inside_any),
    }


def evaluate_trade_eligibility(
    candidate_side: str,
    confluence_score: int,
    required_confluence: int,
    mtf_data: Dict[str, Any],
    smc_data: Dict[str, Any],
    liq_data: Dict[str, Any],
    entry_zone_validation: Dict[str, Any],
    regime_data: Dict[str, Any],
    candle_confirmed: bool,
    risk_plan_valid: bool,
    spread_ok: bool,
    extra_blockers: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Centralized Trade Eligibility Engine.
    Strictly decouples Confluence Score (indicator agreement %) from Trade Eligibility (execution validity).
    A high confluence score (e.g. 72%) never makes a setup eligible if any institutional gate fails.
    """
    side_u = (candidate_side or "NEUTRAL").upper()
    target_dir = "BULLISH" if side_u == "BUY" else ("BEARISH" if side_u == "SELL" else mtf_data.get("dominant_direction", "NEUTRAL"))

    htf_dir = mtf_data.get("htf_direction") or mtf_data.get("htf_bias", "NEUTRAL")
    align_val = float(mtf_data.get("alignment_score", 0.0) or 0.0)
    mtf_ok = (target_dir in ("BULLISH", "BEARISH")) and (htf_dir == target_dir or htf_dir == "NEUTRAL") and (align_val >= 45.0)
    mtf_detail = f"HTF={htf_dir}, Align={align_val:.0f}%, Opposing={','.join(mtf_data.get('opposing_timeframes') or []) or 'None'}"

    struct = (smc_data or {}).get("structure") or {}
    latest_bos = struct.get("latest_bos") or {}
    latest_choch = struct.get("latest_choch") or {}
    struct_dir = struct.get("trend", "NEUTRAL")
    struct_ok = (
        target_dir in ("BULLISH", "BEARISH")
        and (
            struct_dir == target_dir
            or latest_bos.get("direction") == target_dir
            or latest_choch.get("direction") == target_dir
        )
    )
    struct_detail = f"Trend={struct_dir}, BOS={latest_bos.get('type') or 'None'}, CHoCH={latest_choch.get('type') or 'None'}"

    sweeps = (liq_data or {}).get("sweeps") or {}
    latest_sw = sweeps.get("latest_sweep") or {}
    hm = (liq_data or {}).get("heatmap") or {}
    sw_dir_match = (
        (target_dir == "BULLISH" and sweeps.get("has_bullish_sweep"))
        or (target_dir == "BEARISH" and sweeps.get("has_bearish_sweep"))
    )
    hm_match = (
        (target_dir == "BULLISH" and hm.get("magnet_bias") == "BULLISH_MAGNET")
        or (target_dir == "BEARISH" and hm.get("magnet_bias") == "BEARISH_MAGNET")
    )
    sw_disp_ok = bool(latest_sw.get("displacement_confirmed", True)) and struct_ok
    liq_ok = bool((sw_dir_match and sw_disp_ok) or (hm_match and struct_ok))
    liq_detail = (
        latest_sw.get("description")
        if sw_dir_match
        else (f"Liquidity Magnet={hm.get('magnet_bias', 'NEUTRAL')}, Sweep={'Active' if latest_sw else 'None'}")
    )

    ez_status = entry_zone_validation.get("status", "OUTSIDE ENTRY ZONE")
    ez_side_ok = (
        (target_dir == "BULLISH" and entry_zone_validation.get("inside_bullish_zone"))
        or (target_dir == "BEARISH" and entry_zone_validation.get("inside_bearish_zone"))
    )
    ez_ok = bool(entry_zone_validation.get("is_inside_any_zone") and ez_side_ok)
    ez_detail = f"{ez_status}" + (f" ({entry_zone_validation.get('primary_zone')})" if entry_zone_validation.get("primary_zone") else "")

    reg_cat = regime_data.get("regime_category") or regime_data.get("regime", "RANGE / CONSOLIDATION")
    abn_vol = bool(regime_data.get("is_abnormal_volatility"))
    regime_ok = bool((not abn_vol) and spread_ok)
    regime_detail = f"{regime_data.get('regime', 'Unknown')} [{reg_cat}] (Vol: {regime_data.get('volatility_condition', 'NORMAL')})"

    checks = {
        "mtf_alignment": {"passed": mtf_ok, "status": "PASS" if mtf_ok else "FAIL", "detail": mtf_detail},
        "structure_confirmation": {"passed": struct_ok, "status": "PASS" if struct_ok else "FAIL", "detail": struct_detail},
        "liquidity_confirmation": {"passed": liq_ok, "status": "PASS" if liq_ok else "FAIL", "detail": liq_detail},
        "ob_fvg_confirmation": {"passed": ez_ok, "status": "PASS" if ez_ok else "FAIL", "detail": ez_detail},
        "candle_confirmation": {"passed": bool(candle_confirmed), "status": "PASS" if candle_confirmed else "FAIL", "detail": "Closed candle confirmed" if candle_confirmed else "Missing closed candle confirmation"},
        "market_regime": {"passed": regime_ok, "status": "PASS" if regime_ok else "FAIL", "detail": regime_detail},
        "risk_plan": {"passed": bool(risk_plan_valid), "status": "PASS" if risk_plan_valid else "FAIL", "detail": "Valid SL/TP1(2R)/TP2(3.5R)/TP3(4.5R)" if risk_plan_valid else "Incomplete or invalid SL/TP risk plan"},
    }

    rejections: List[str] = []
    for r in (extra_blockers or []):
        if r and r not in rejections:
            rejections.append(r)

    if not spread_ok:
        rejections.append("[SPREAD GUARD] Live spread exceeds instrument safety limit.")
    if abn_vol:
        rejections.append(f"[VOLATILITY GUARD] Abnormal {regime_data.get('volatility_condition')} volatility detected.")
    if not mtf_ok:
        rejections.append(f"[MTF ALIGNMENT] {mtf_detail}")
    if not ez_ok:
        if entry_zone_validation.get("is_inside_any_zone"):
            rejections.append(f"[ENTRY VALIDATION] Zone {entry_zone_validation.get('primary_zone')} does not support {side_u if side_u in ('BUY','SELL') else target_dir} setup.")
        else:
            rejections.append("[ENTRY VALIDATION] Price is OUTSIDE ENTRY ZONE (between valid Demand/Supply/OB/FVG/OTE levels).")
    if not struct_ok:
        rejections.append(f"[STRUCTURE CONFIRMATION] Missing aligned BOS/CHoCH/MSS ({struct_detail}).")
    if not candle_confirmed:
        rejections.append("[CANDLE CONFIRMATION] Waiting for valid candle-close confirmation (wick-only / counter-body rejected).")
    if confluence_score < required_confluence:
        rejections.append(f"[CONFLUENCE FLOOR] Confluence {confluence_score}% below regime minimum {required_confluence}%.")
    if not risk_plan_valid and side_u in ("BUY", "SELL"):
        rejections.append("[RISK PLAN] SL/TP construction failed structural risk-reward bounds.")

    passed_count = sum(1 for c in checks.values() if c["passed"])
    raw_elig_pct = int(round((passed_count / len(checks)) * 100))

    has_active_signal = side_u in ("BUY", "SELL") and risk_plan_valid and mtf_ok and ez_ok and candle_confirmed and regime_ok and (confluence_score >= required_confluence)
    if has_active_signal and not extra_blockers:
        elig_status = "ELIGIBLE"
        elig_score = raw_elig_pct
    elif not regime_ok or (not mtf_ok and mtf_data.get("contradiction_detected")) or confluence_score < 45:
        elig_status = "REJECTED"
        elig_score = min(75, raw_elig_pct)
    else:
        elig_status = "WAIT" if ez_status == "WAITING FOR CONFIRMATION" or not ez_ok or not candle_confirmed else "REJECTED"
        elig_score = min(85, raw_elig_pct)

    return {
        "eligible": bool(elig_status == "ELIGIBLE"),
        "status": elig_status,
        "eligibility_score": elig_score,
        "confluence_score": int(confluence_score),
        "required_confluence": int(required_confluence),
        "candidate_direction": side_u if side_u in ("BUY", "SELL") else target_dir,
        "checks": checks,
        "final_eligibility": elig_status,
        "rejection_reasons": rejections,
    }


def _ema_series_local(values: List[float], period: int) -> List[Optional[float]]:
    if len(values) < period or period <= 0:
        return [None] * len(values)
    out: List[Optional[float]] = [None] * (period - 1)
    sma = sum(values[:period]) / period
    out.append(sma)
    k = 2.0 / (period + 1.0)
    ema = sma
    for val in values[period:]:
        ema = (val * k) + (ema * (1.0 - k))
        out.append(ema)
    return out


def compute_dual_strategy_context(
    symbol: str,
    candles: List[Dict[str, Any]],
    current_price: float,
    atr: float,
    div_data: Optional[Dict[str, Any]] = None,
    profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Compute early-entry momentum, EMA 20/50/200 stack, pullback exhaustion,
    move extension distance, and tick-volume confirmation cleanly without repainting.
    """
    prof = profile or get_instrument_profile(symbol, current_price=current_price, atr_price=atr)
    n = len(candles or [])
    if n < 10:
        return {
            "ema9": None, "ema20": None, "ema50": None, "ema200": None,
            "trend_ema_bull": False, "trend_ema_bear": False,
            "momentum_dir": "NEUTRAL", "momentum_strength": 0.0,
            "momentum_accel_bull": False, "momentum_accel_bear": False,
            "pullback_exhaustion_bull": False, "pullback_exhaustion_bear": False,
            "extension_ema20_atr": 0.0,
            "is_overextended_bull": False, "is_overextended_bear": False,
            "volume_available": False, "volume_confirmed": False, "relative_volume": 1.0,
        }

    closes = [float(c["close"]) for c in candles]
    atr_safe = max(prof["pip_size"] * 1.5, float(atr or 0.0))

    e9_s = _ema_series_local(closes, 9)
    e20_s = _ema_series_local(closes, 20)
    e50_s = _ema_series_local(closes, 50)
    e200_s = _ema_series_local(closes, 200 if n >= 200 else (100 if n >= 100 else 50))

    ema9 = e9_s[-1]
    ema20 = e20_s[-1]
    ema50 = e50_s[-1]
    ema200 = e200_s[-1]

    ema20_prev = e20_s[-4] if n >= 24 and e20_s[-4] is not None else ema20
    ema20_rising = bool(ema20 and ema20_prev and ema20 > ema20_prev)
    ema20_falling = bool(ema20 and ema20_prev and ema20 < ema20_prev)

    trend_ema_bull = bool(
        ema20 is not None
        and ((ema50 is not None and current_price > ema50 and ema20 >= ema50 - atr_safe * 0.15)
             or (ema50 is None and current_price > ema20 and ema20_rising))
    )
    trend_ema_bear = bool(
        ema20 is not None
        and ((ema50 is not None and current_price < ema50 and ema20 <= ema50 + atr_safe * 0.15)
             or (ema50 is None and current_price < ema20 and ema20_falling))
    )

    # Multi-bar rate of change & momentum acceleration (early detection without waiting on slow 15m EMA crosses)
    roc3 = (closes[-1] - closes[max(0, n - 4)]) / atr_safe
    roc8 = (closes[-1] - closes[max(0, n - 9)]) / atr_safe
    prev_roc3 = ((closes[max(0, n - 4)] - closes[max(0, n - 7)]) / atr_safe) if n >= 8 else roc3

    c_last = candles[-1]
    c_rng = max(1e-6, float(c_last["high"]) - float(c_last["low"]))
    c_body = float(c_last["close"]) - float(c_last["open"])
    body_ratio = abs(c_body) / c_rng

    div_d = div_data or {}
    rsi_val = float(div_d.get("rsi_current", 50.0) or 50.0)
    stoch_k = div_d.get("stoch_rsi_k")
    stoch_bull = bool(div_d.get("stoch_bullish_cross")) or (stoch_k is not None and stoch_k > 45 and roc3 > 0.3)
    stoch_bear = bool(div_d.get("stoch_bearish_cross")) or (stoch_k is not None and stoch_k < 55 and roc3 < -0.3)

    mom_bull_score = 0.0
    mom_bear_score = 0.0
    if roc3 >= 0.40:
        mom_bull_score += 40.0
    if roc8 >= 0.80:
        mom_bull_score += 25.0
    if c_body > 0 and body_ratio >= 0.35:
        mom_bull_score += 20.0
    if rsi_val >= 52.0 or stoch_bull:
        mom_bull_score += 15.0

    if roc3 <= -0.40:
        mom_bear_score += 40.0
    if roc8 <= -0.80:
        mom_bear_score += 25.0
    if c_body < 0 and body_ratio >= 0.35:
        mom_bear_score += 20.0
    if rsi_val <= 48.0 or stoch_bear:
        mom_bear_score += 15.0

    mom_dir = "BULLISH" if mom_bull_score >= mom_bear_score + 15 else ("BEARISH" if mom_bear_score >= mom_bull_score + 15 else "NEUTRAL")
    mom_accel_bull = bool(roc3 > 0.45 and roc3 > prev_roc3 and c_body >= atr_safe * 0.20)
    mom_accel_bear = bool(roc3 < -0.45 and roc3 < prev_roc3 and c_body <= -atr_safe * 0.20)

    # Pullback exhaustion: 2-4 corrective candles decelerating followed by impulse reclaim
    pb_exh_bull = False
    pb_exh_bear = False
    if n >= 6:
        b1 = candles[-2]
        b2 = candles[-3]
        b3 = candles[-4]
        prev_reds = [max(0.0, b["open"] - b["close"]) for b in (b3, b2, b1)]
        prev_greens = [max(0.0, b["close"] - b["open"]) for b in (b3, b2, b1)]
        lower_wick_last = min(c_last["open"], c_last["close"]) - c_last["low"]
        upper_wick_last = c_last["high"] - max(c_last["open"], c_last["close"])

        if (b2["close"] < b2["open"] or b1["close"] < b1["open"]) and (c_body >= atr_safe * 0.18 or lower_wick_last >= c_rng * 0.40):
            if c_last["close"] > b1["close"] and prev_reds[-1] <= max(prev_reds[0], atr_safe * 0.8):
                pb_exh_bull = True
        if (b2["close"] > b2["open"] or b1["close"] > b1["open"]) and (-c_body >= atr_safe * 0.18 or upper_wick_last >= c_rng * 0.40):
            if c_last["close"] < b1["close"] and prev_greens[-1] <= max(prev_greens[0], atr_safe * 0.8):
                pb_exh_bear = True

    # Move Extension Guard: avoid chasing late entries far stretched from EMA-20
    ext_ema20 = ((current_price - ema20) / atr_safe) if ema20 else 0.0
    max_ext = float(prof.get("max_ema20_extension_atr", 2.6))
    is_overext_bull = bool(ema20 and ext_ema20 > max_ext)
    is_overext_bear = bool(ema20 and (-ext_ema20) > max_ext)

    # Tick-volume confirmation (honest: unavailable when feed returns all-zero volume)
    vols = [float(c.get("volume") or 0.0) for c in candles[-21:]]
    pos_vols = [v for v in vols if v > 0]
    vol_avail = len(pos_vols) >= 10
    if vol_avail:
        avg_vol = sum(pos_vols[:-1] or pos_vols) / max(1, len(pos_vols[:-1] or pos_vols))
        last_vol = float(candles[-1].get("volume") or 0.0)
        rel_vol = round(last_vol / max(1e-6, avg_vol), 2) if avg_vol > 0 else 1.0
        vol_conf = rel_vol >= 0.85
    else:
        rel_vol = 1.0
        vol_conf = False

    return {
        "ema9": round(ema9, 5) if ema9 is not None else None,
        "ema20": round(ema20, 5) if ema20 is not None else None,
        "ema50": round(ema50, 5) if ema50 is not None else None,
        "ema200": round(ema200, 5) if ema200 is not None else None,
        "trend_ema_bull": trend_ema_bull,
        "trend_ema_bear": trend_ema_bear,
        "momentum_dir": mom_dir,
        "momentum_strength": round(max(mom_bull_score, mom_bear_score), 1),
        "momentum_bull_score": round(mom_bull_score, 1),
        "momentum_bear_score": round(mom_bear_score, 1),
        "momentum_accel_bull": mom_accel_bull,
        "momentum_accel_bear": mom_accel_bear,
        "pullback_exhaustion_bull": pb_exh_bull,
        "pullback_exhaustion_bear": pb_exh_bear,
        "extension_ema20_atr": round(ext_ema20, 2),
        "is_overextended_bull": is_overext_bull,
        "is_overextended_bear": is_overext_bear,
        "volume_available": vol_avail,
        "volume_confirmed": vol_conf,
        "relative_volume": rel_vol,
        "rsi_current": round(rsi_val, 2),
        "stoch_rsi_k": stoch_k,
    }


def score_dual_strategy_models(
    *,
    symbol: str,
    candles: List[Dict[str, Any]],
    current_price: float,
    atr: float,
    smc_data: Dict[str, Any],
    mtf_data: Dict[str, Any],
    liq_data: Dict[str, Any],
    fib_data: Dict[str, Any],
    ict_data: Dict[str, Any],
    div_data: Dict[str, Any],
    regime_data: Dict[str, Any],
    dual_ctx: Dict[str, Any],
    entry_zone_val: Dict[str, Any],
    spread_ok: bool,
    bull_entry_ready: bool,
    bear_entry_ready: bool,
    profile: Dict[str, Any],
    custom_weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Transparent 7-component weighted confluence model separated cleanly into:
    - Trend Following BUY & SELL scores
    - Reversal Detection BUY & SELL scores
    - Non-correlated composite scores mapped to HIGH QUALITY / VALID SETUP / NO TRADE
    (Never presented as a win probability.)
    """
    w = dict(DEFAULT_DUAL_ENGINE_WEIGHTS)
    if custom_weights:
        for k in list(w.keys()):
            if k in custom_weights:
                try:
                    w[k] = float(custom_weights[k])
                except (TypeError, ValueError):
                    pass
    tot_w = sum(w.values()) or 100.0
    w = {k: (v / tot_w) * 100.0 for k, v in w.items()}

    struct = smc_data.get("structure") or {}
    latest_bos = struct.get("latest_bos") or {}
    latest_choch = struct.get("latest_choch") or {}
    smc_trend = smc_data.get("trend", "NEUTRAL")
    sweeps = liq_data.get("sweeps") or {}
    bull_sweep = bool(sweeps.get("has_bullish_sweep"))
    bear_sweep = bool(sweeps.get("has_bearish_sweep"))
    in_bull_zone = bool(entry_zone_val.get("inside_bullish_zone"))
    in_bear_zone = bool(entry_zone_val.get("inside_bearish_zone"))

    htf_dir = mtf_data.get("htf_direction") or mtf_data.get("htf_bias", "NEUTRAL")
    intra_dir = mtf_data.get("intraday_direction", "NEUTRAL")
    etf_dir = mtf_data.get("etf_direction") or mtf_data.get("etf_bias", "NEUTRAL")
    reg_cat = str(regime_data.get("regime_category") or "TRENDING")
    abn_vol = bool(regime_data.get("is_abnormal_volatility"))

    def _calc_side_scores(side: str) -> Dict[str, Any]:
        is_b = side == "BULLISH"
        dir_lbl = "BULLISH" if is_b else "BEARISH"

        # 1. Market Structure (20%) - distinct Trend vs Reversal structure score
        trend_struct = 0.0
        rev_struct = 0.0
        if smc_trend == dir_lbl:
            trend_struct += 0.55
        if latest_bos.get("direction") == dir_lbl:
            trend_struct += 0.45
        if latest_choch.get("direction") == dir_lbl:
            rev_struct += 0.70
            trend_struct = max(trend_struct, 0.45)
        if smc_trend == dir_lbl and latest_choch.get("direction") == dir_lbl:
            rev_struct = min(1.0, rev_struct + 0.30)

        # 2. Trend & MTF Context (20%)
        mtf_pts = 0.0
        if (dual_ctx["trend_ema_bull"] if is_b else dual_ctx["trend_ema_bear"]):
            mtf_pts += 0.40
        if htf_dir == dir_lbl:
            mtf_pts += 0.35
        elif htf_dir == "NEUTRAL":
            mtf_pts += 0.15
        if intra_dir == dir_lbl:
            mtf_pts += 0.25
        elif etf_dir == dir_lbl:
            mtf_pts += 0.15

        # Counter-trend penalty on Trend Following; mild guard on Reversal
        rev_mtf = 0.55 if (intra_dir == dir_lbl or etf_dir == dir_lbl) else (0.35 if htf_dir == "NEUTRAL" else 0.15)
        if htf_dir not in (dir_lbl, "NEUTRAL"):
            mtf_pts = max(0.0, mtf_pts - 0.30)

        # 3. Momentum (15%)
        mom_raw = (dual_ctx["momentum_bull_score"] if is_b else dual_ctx["momentum_bear_score"]) / 100.0
        if (dual_ctx["momentum_accel_bull"] if is_b else dual_ctx["momentum_accel_bear"]):
            mom_raw = min(1.0, mom_raw + 0.20)
        if (dual_ctx["pullback_exhaustion_bull"] if is_b else dual_ctx["pullback_exhaustion_bear"]):
            mom_raw = min(1.0, mom_raw + 0.20)

        # 4. Liquidity / ICT / SMC Zone (15%) - deduplicated (any valid OB/FVG/OTE/Sweep cluster contributes once cleanly)
        has_zone = in_bull_zone if is_b else in_bear_zone
        has_sw = bull_sweep if is_b else bear_sweep
        div_match = div_data.get("detected") and div_data.get("bias") == ("BUY" if is_b else "SELL")
        kz_active = bool((ict_data.get("killzones") or {}).get("is_killzone_active"))
        liq_trend = 0.0
        if has_zone:
            liq_trend += 0.65
        elif (fib_data.get("zone") == ("DISCOUNT" if is_b else "PREMIUM")):
            liq_trend += 0.35
        if has_sw or kz_active:
            liq_trend = min(1.0, liq_trend + 0.35)

        liq_rev = 0.0
        if has_sw:
            liq_rev += 0.55
        if has_zone:
            liq_rev = min(1.0, liq_rev + 0.30)
        if div_match:
            liq_rev = min(1.0, liq_rev + 0.35)

        # 5. Entry Confirmation (15%)
        entry_ready = bull_entry_ready if is_b else bear_entry_ready
        over_ext = dual_ctx["is_overextended_bull"] if is_b else dual_ctx["is_overextended_bear"]
        entry_pts = 1.0 if (entry_ready and not over_ext) else (0.35 if has_zone and not over_ext else 0.0)

        # 6. Volatility & Regime (10%)
        if abn_vol or not spread_ok:
            vol_reg = 0.0
        elif reg_cat in ("TRENDING", "BREAKOUT"):
            vol_reg = 1.0
        elif reg_cat == "HIGH VOLATILITY":
            vol_reg = 0.70
        elif reg_cat == "TRANSITION":
            vol_reg = 0.75
        else:
            vol_reg = 0.55  # Range / Low Vol penalizes trend chasing smoothly

        # 7. Volume Confirmation (5%)
        if dual_ctx["volume_available"]:
            vol_pts = 1.0 if dual_ctx["volume_confirmed"] else 0.35
        else:
            vol_pts = 0.60  # Neutral baseline when broker tick volume is unprovided

        trend_total = round(
            w["market_structure"] * trend_struct
            + w["trend_mtf"] * min(1.0, mtf_pts)
            + w["momentum"] * mom_raw
            + w["liquidity_ict_smc"] * liq_trend
            + w["entry_confirmation"] * entry_pts
            + w["volatility_regime"] * vol_reg
            + w["volume_confirmation"] * vol_pts,
            1,
        )
        rev_total = round(
            w["market_structure"] * rev_struct
            + w["trend_mtf"] * rev_mtf
            + w["momentum"] * max(mom_raw, 0.45 if div_match else 0.0)
            + w["liquidity_ict_smc"] * liq_rev
            + w["entry_confirmation"] * entry_pts
            + w["volatility_regime"] * (0.85 if reg_cat in ("TRANSITION", "RANGE / CONSOLIDATION") else vol_reg * 0.8)
            + w["volume_confirmation"] * vol_pts,
            1,
        )

        # Classify best active strategy type cleanly without overstating probability
        best_type = "TREND" if trend_total >= rev_total else "REVERSAL"
        best_score = max(trend_total, rev_total)
        hq_thr = float(profile.get("high_quality_threshold", 74.0))
        val_thr = float(profile.get("valid_setup_threshold", 58.0))
        if best_score >= hq_thr and entry_ready and not over_ext:
            quality = "HIGH QUALITY"
        elif best_score >= val_thr and not over_ext:
            quality = "VALID SETUP"
        else:
            quality = "NO TRADE"

        return {
            "trend_score": int(round(trend_total)),
            "reversal_score": int(round(rev_total)),
            "score": int(round(best_score)),
            "strategy_type": best_type if best_score >= val_thr else "NONE",
            "quality": quality,
            "components": {
                "market_structure": round(w["market_structure"] * (trend_struct if best_type == "TREND" else rev_struct), 1),
                "trend_mtf": round(w["trend_mtf"] * (min(1.0, mtf_pts) if best_type == "TREND" else rev_mtf), 1),
                "momentum": round(w["momentum"] * mom_raw, 1),
                "liquidity_ict_smc": round(w["liquidity_ict_smc"] * (liq_trend if best_type == "TREND" else liq_rev), 1),
                "entry_confirmation": round(w["entry_confirmation"] * entry_pts, 1),
                "volatility_regime": round(w["volatility_regime"] * vol_reg, 1),
                "volume_confirmation": round(w["volume_confirmation"] * vol_pts, 1),
            },
        }

    buy_eval = _calc_side_scores("BULLISH")
    sell_eval = _calc_side_scores("BEARISH")

    return {
        "weights": {k: round(v, 2) for k, v in w.items()},
        "buy": buy_eval,
        "sell": sell_eval,
        "buy_score": buy_eval["score"],
        "sell_score": sell_eval["score"],
        "trend_buy_score": buy_eval["trend_score"],
        "trend_sell_score": sell_eval["trend_score"],
        "reversal_buy_score": buy_eval["reversal_score"],
        "reversal_sell_score": sell_eval["reversal_score"],
        "is_probability_claim": False,
        "score_disclaimer": "Weighted multi-factor confluence score (0-100); measures technical alignment, not guaranteed win probability.",
    }


def build_signal_rejection_diagnostics(
    *,
    signal_side: str,
    market_direction: str,
    regime_data: Dict[str, Any],
    mtf_data: Dict[str, Any],
    smc_data: Dict[str, Any],
    liq_data: Dict[str, Any],
    dual_ctx: Dict[str, Any],
    dual_scores: Dict[str, Any],
    buy_reasons: List[str],
    sell_reasons: List[str],
    buy_sl_valid: str,
    sell_sl_valid: str,
    buy_entry_status: str,
    sell_entry_status: str,
) -> Dict[str, Any]:
    """
    Build structured BUY & SELL signal rejection diagnostics answering explicitly:
    - Market direction & regime
    - Separate BUY & SELL scores + strategy type + quality
    - Per-side Structure, Momentum, Liquidity, Entry Confirmation, SL Validation
    - Exact human-readable rejection reason whenever NO SIGNAL
    """
    struct = (smc_data or {}).get("structure") or {}
    latest_bos = struct.get("latest_bos") or {}
    latest_choch = struct.get("latest_choch") or {}
    sweeps = (liq_data or {}).get("sweeps") or {}

    def _side_diag(side: str, d_eval: Dict[str, Any], reasons: List[str], sl_st: str, entry_st: str) -> Dict[str, Any]:
        is_confirmed = (signal_side == side)
        dir_u = "BULLISH" if side == "BUY" else "BEARISH"
        struct_txt = (
            f"CHoCH {dir_u} confirmed"
            if latest_choch.get("direction") == dir_u
            else (
                f"BOS {dir_u} confirmed"
                if latest_bos.get("direction") == dir_u
                else f"Swing Trend: {struct.get('trend', 'NEUTRAL')}"
            )
        )
        if (side == "BUY" and dual_ctx.get("momentum_accel_bull")) or (side == "SELL" and dual_ctx.get("momentum_accel_bear")):
            mom_txt = "Strong (Accelerating)"
        elif dual_ctx.get("momentum_dir") == dir_u:
            mom_txt = "Aligned"
        elif (side == "BUY" and dual_ctx.get("pullback_exhaustion_bull")) or (side == "SELL" and dual_ctx.get("pullback_exhaustion_bear")):
            mom_txt = "Pullback Exhaustion Turning"
        else:
            mom_txt = f"Opposing/Neutral ({dual_ctx.get('momentum_dir', 'NEUTRAL')})"

        sw_flag = sweeps.get("has_bullish_sweep") if side == "BUY" else sweeps.get("has_bearish_sweep")
        liq_txt = "Confirmed Sweep + Reclaim" if sw_flag else ("Volume/Zone Proxy Active" if d_eval["components"]["liquidity_ict_smc"] >= 7.0 else "Not confirmed")

        clean_reasons = []
        seen = set()
        for r in reasons:
            if r and r not in seen:
                seen.add(r)
                clean_reasons.append(r)

        if is_confirmed:
            primary_reason = f"{side} confirmed ({d_eval['strategy_type']} | {d_eval['quality']})"
        elif clean_reasons:
            primary_reason = clean_reasons[0]
        else:
            primary_reason = f"{side} score {d_eval['score']} below setup threshold or missing confirmation"

        return {
            "side": side,
            "status": "CONFIRMED" if is_confirmed else "REJECTED",
            "strategy_type": d_eval["strategy_type"],
            "quality": d_eval["quality"],
            "score": d_eval["score"],
            "trend_score": d_eval["trend_score"],
            "reversal_score": d_eval["reversal_score"],
            "trend": market_direction,
            "structure": struct_txt,
            "momentum": mom_txt,
            "liquidity": liq_txt,
            "entry_confirmation": entry_st,
            "volume": f"{dual_ctx.get('relative_volume', 1.0):.2f}x avg" if dual_ctx.get("volume_available") else "Unavailable",
            "sl_validation": sl_st,
            "reason": primary_reason,
            "reasons": clean_reasons,
        }

    buy_diag = _side_diag("BUY", dual_scores["buy"], buy_reasons, buy_sl_valid, buy_entry_status)
    sell_diag = _side_diag("SELL", dual_scores["sell"], sell_reasons, sell_sl_valid, sell_entry_status)

    summary_lines = [
        f"BUY: {buy_diag['status']} | Score: {buy_diag['score']} ({buy_diag['strategy_type']} / {buy_diag['quality']}) | Reason: {buy_diag['reason']}",
        f"SELL: {sell_diag['status']} | Score: {sell_diag['score']} ({sell_diag['strategy_type']} / {sell_diag['quality']}) | Reason: {sell_diag['reason']}",
    ]

    return {
        "market_direction": market_direction,
        "regime": regime_data.get("regime", "Range / Consolidation"),
        "regime_category": regime_data.get("regime_category", "RANGE / CONSOLIDATION"),
        "mtf_alignment": f"{mtf_data.get('htf_bias', 'NEUTRAL')} / {mtf_data.get('itf_bias', 'NEUTRAL')} / {mtf_data.get('etf_bias', 'NEUTRAL')} ({mtf_data.get('alignment_score', 0):.0f}%)",
        "final_decision": signal_side if signal_side in ("BUY", "SELL") else "NO SIGNAL",
        "buy": buy_diag,
        "sell": sell_diag,
        "summary_text": " || ".join(summary_lines),
    }
