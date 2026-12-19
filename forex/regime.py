"""Advanced Market Regime & Volatility Classifier Engine.

Combines multiple quantitative indicators (directional efficiency ratio, directional
movement index, EMA stack slope/separation, ATR-14 vs baseline ATR-50 volatility
ratio, breakout expansion, and SMC reversal shifts) to classify market state into:
- Strong Bullish Trend
- Strong Bearish Trend
- Weak Trend
- Range / Consolidation
- High Volatility
- Low Volatility
- Breakout
- Potential Reversal

Adjusts dynamic confluence requirements during choppy/ranging regimes to avoid
low-quality overtrading. Standard library only, Python 3.8+ compatible.
"""

from typing import Dict, List, Optional, Any
from .pairs import to_pips, normalize_symbol


def _calc_ema(values: List[float], period: int) -> Optional[float]:
    if not values or len(values) < period:
        return None
    sma = sum(values[:period]) / period
    k = 2.0 / (period + 1.0)
    ema = sma
    for val in values[period:]:
        ema = (val * k) + (ema * (1.0 - k))
    return ema


def detect_market_regime(
    candles: List[Dict[str, Any]],
    symbol: str = "XAU/USD",
    smc_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Classify the market regime using multi-metric price action and volatility."""
    canon = normalize_symbol(symbol)
    if not candles or len(candles) < 10:
        return {
            "regime": "Range / Consolidation",
            "volatility_condition": "NORMAL",
            "direction": "NEUTRAL",
            "efficiency_ratio": 0.0,
            "dx_score": 0.0,
            "atr_pips": 0.0,
            "atr_baseline_ratio": 1.0,
            "is_ranging": True,
            "is_abnormal_volatility": False,
            "recommended_min_confluence": 70,
            "policy": "Insufficient bars for full regime classification; conservative threshold active.",
        }

    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    n = len(candles)

    # 1. True Range series (ATR-14 recent vs trailing ATR baseline)
    trs: List[float] = []
    plus_dm: List[float] = []
    minus_dm: List[float] = []
    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(max(tr, 1e-6))
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        plus_dm.append(up_move if (up_move > down_move and up_move > 0) else 0.0)
        minus_dm.append(down_move if (down_move > up_move and down_move > 0) else 0.0)

    atr_window = min(14, len(trs))
    base_window = min(50, len(trs))
    atr_recent = sum(trs[-atr_window:]) / max(1, atr_window)
    atr_baseline = sum(trs[-base_window:]) / max(1, base_window)
    atr_ratio = round(atr_recent / max(1e-6, atr_baseline), 2)
    atr_pips = round(to_pips(canon, atr_recent), 1)

    if atr_ratio >= 2.80:
        vol_condition = "EXTREME"
    elif atr_ratio >= 1.45:
        vol_condition = "HIGH"
    elif atr_ratio <= 0.62:
        vol_condition = "LOW"
    else:
        vol_condition = "NORMAL"

    is_abnormal_vol = (atr_ratio >= 2.80)

    # 2. Directional Movement (DI+ / DI- / DX)
    tr_sum = sum(trs[-atr_window:]) or 1e-6
    di_plus = (sum(plus_dm[-atr_window:]) / tr_sum) * 100.0
    di_minus = (sum(minus_dm[-atr_window:]) / tr_sum) * 100.0
    dx_score = round((abs(di_plus - di_minus) / max(1e-6, di_plus + di_minus)) * 100.0, 1)

    # 3. Kaufman Efficiency Ratio over trailing window (net displacement / total path)
    er_look = min(20, n - 1)
    net_move = abs(closes[-1] - closes[-1 - er_look])
    total_path = sum(abs(closes[i] - closes[i - 1]) for i in range(n - er_look, n))
    efficiency_ratio = round(net_move / max(1e-6, total_path), 2)
    net_direction = "BULLISH" if closes[-1] > closes[-1 - er_look] else ("BEARISH" if closes[-1] < closes[-1 - er_look] else "NEUTRAL")

    # 4. EMA Trend Alignment
    ema9 = _calc_ema(closes, 9)
    ema21 = _calc_ema(closes, 21)
    ema50 = _calc_ema(closes, 50)
    ema_bull = bool(ema9 and ema21 and closes[-1] > ema9 > ema21 and (ema50 is None or ema21 > ema50))
    ema_bear = bool(ema9 and ema21 and closes[-1] < ema9 < ema21 and (ema50 is None or ema21 < ema50))

    # 5. Breakout Detection (decisive close beyond trailing 18-bar box + expansion candle)
    box_len = min(18, n - 1)
    box_high = max(highs[-1 - box_len : -1])
    box_low = min(lows[-1 - box_len : -1])
    last_bar = candles[-1]
    last_body = abs(last_bar["close"] - last_bar["open"])
    is_breakout = (
        (last_bar["close"] > box_high or last_bar["close"] < box_low)
        and (last_body >= atr_recent * 0.70 or trs[-1] >= atr_recent * 1.25)
    )

    # 6. Reversal State from SMC CHoCH
    struct = (smc_data or {}).get("structure", {}) if smc_data else {}
    latest_choch = struct.get("latest_choch")
    choch_recent = bool(latest_choch and (n - 1 - latest_choch.get("broken_at_index", -99)) <= 5)

    # Multi-metric Regime Synthesis
    if vol_condition == "EXTREME":
        regime = "High Volatility"
        direction = net_direction
        threshold = 78
        is_ranging = False
    elif is_breakout and vol_condition in ("NORMAL", "HIGH"):
        regime = "Breakout"
        direction = "BULLISH" if last_bar["close"] > box_high else "BEARISH"
        threshold = 60
        is_ranging = False
    elif choch_recent:
        regime = "Potential Reversal"
        direction = latest_choch.get("direction", net_direction)
        threshold = 65
        is_ranging = False
    elif vol_condition == "LOW" and efficiency_ratio < 0.35:
        regime = "Low Volatility"
        direction = "NEUTRAL"
        threshold = 72
        is_ranging = True
    elif ema_bull and dx_score >= 30.0 and efficiency_ratio >= 0.40:
        regime = "Strong Bullish Trend"
        direction = "BULLISH"
        threshold = 55
        is_ranging = False
    elif ema_bear and dx_score >= 30.0 and efficiency_ratio >= 0.40:
        regime = "Strong Bearish Trend"
        direction = "BEARISH"
        threshold = 55
        is_ranging = False
    elif efficiency_ratio < 0.28 and dx_score < 25.0:
        regime = "Range / Consolidation"
        direction = "NEUTRAL"
        threshold = 72
        is_ranging = True
    elif vol_condition == "HIGH":
        regime = "High Volatility"
        direction = net_direction
        threshold = 68
        is_ranging = False
    elif (ema_bull or ema_bear or di_plus > di_minus or di_minus > di_plus) and efficiency_ratio >= 0.25:
        regime = "Weak Trend"
        direction = "BULLISH" if (ema_bull or di_plus > di_minus) else "BEARISH"
        threshold = 65
        is_ranging = False
    else:
        regime = "Range / Consolidation"
        direction = "NEUTRAL"
        threshold = 72
        is_ranging = True

    policy_map = {
        "Strong Bullish Trend": "Trend continuation favored. Prioritize pullbacks into Discount Demand OB / FVG.",
        "Strong Bearish Trend": "Downtrend continuation favored. Prioritize rallies into Premium Supply OB / FVG.",
        "Weak Trend": "Moderate directional bias. Raised confluence requirement; demand clear liquidity sweep or OB.",
        "Range / Consolidation": "Sideways range detected. Signal frequency reduced; minimum confluence raised to 72%.",
        "High Volatility": "Elevated expansion/volatility. Strict spread & structural SL checks enforced.",
        "Low Volatility": "Compressed range volatility. Avoid breakout chases; wait for expansion.",
        "Breakout": "Active structural expansion beyond prior range. Require candle-close confirmation.",
        "Potential Reversal": "Recent Change of Character (CHoCH) detected. Validate HTF alignment before execution.",
    }

    category_map = {
        "Strong Bullish Trend": "TRENDING",
        "Strong Bearish Trend": "TRENDING",
        "Weak Trend": "TRENDING",
        "Range / Consolidation": "RANGE / CONSOLIDATION",
        "High Volatility": "HIGH VOLATILITY",
        "Low Volatility": "LOW VOLATILITY",
        "Breakout": "BREAKOUT",
        "Potential Reversal": "TRANSITION",
    }
    regime_category = category_map.get(regime, "RANGE / CONSOLIDATION")

    rule_profiles = {
        "TRENDING": {
            "signal_frequency": "NORMAL",
            "allow_breakout_entries": True,
            "require_pullback_zone": False,
            "require_sweep_reclaim": False,
            "require_displacement_close": False,
        },
        "RANGE / CONSOLIDATION": {
            "signal_frequency": "REDUCED",
            "allow_breakout_entries": False,
            "require_pullback_zone": True,
            "require_sweep_reclaim": True,
            "require_displacement_close": True,
        },
        "HIGH VOLATILITY": {
            "signal_frequency": "STRICT",
            "allow_breakout_entries": False,
            "require_pullback_zone": True,
            "require_sweep_reclaim": True,
            "require_displacement_close": True,
        },
        "LOW VOLATILITY": {
            "signal_frequency": "RESTRICTED",
            "allow_breakout_entries": False,
            "require_pullback_zone": True,
            "require_sweep_reclaim": False,
            "require_displacement_close": True,
        },
        "BREAKOUT": {
            "signal_frequency": "SELECTIVE",
            "allow_breakout_entries": True,
            "require_pullback_zone": False,
            "require_sweep_reclaim": False,
            "require_displacement_close": True,
        },
        "TRANSITION": {
            "signal_frequency": "STRICT",
            "allow_breakout_entries": False,
            "require_pullback_zone": True,
            "require_sweep_reclaim": True,
            "require_displacement_close": True,
        },
    }

    return {
        "regime": regime,
        "regime_category": regime_category,
        "regime_rules": rule_profiles.get(regime_category, rule_profiles["RANGE / CONSOLIDATION"]),
        "volatility_condition": vol_condition,
        "direction": direction,
        "efficiency_ratio": efficiency_ratio,
        "dx_score": dx_score,
        "atr_pips": atr_pips,
        "atr_baseline_ratio": atr_ratio,
        "is_ranging": is_ranging,
        "is_abnormal_volatility": is_abnormal_vol,
        "recommended_min_confluence": threshold,
        "policy": policy_map.get(regime, "Standard institutional observation."),
    }
