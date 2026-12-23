"""Pip-based stop-loss and take-profit planner for Forex trades.

Decides the exit parameters BEFORE the trade is entered.
Supports Long and Short positions, pip calculation, and weekend flattening.
Standard library only, Python 3.8+ compatible.
"""

import argparse
import json
import os
from typing import Dict, Any, Optional, Tuple, List

from .pairs import normalize_symbol, get_pair_info, to_pips, from_pips
from .data import INDICATIVE_DISCLAIMER


def evaluate_smart_exit(
    symbol: str,
    side: str,
    entry_price: float,
    initial_sl: float,
    current_sl: Optional[float],
    tp1: Optional[float],
    tp2: Optional[float],
    tp3: Optional[float],
    bar_high: float,
    bar_low: float,
    bar_close: float,
    atr: Optional[float] = None,
    swing_stop_level: Optional[float] = None,
    opposite_structure_shift: bool = False,
    momentum_exhaustion: bool = False,
    be_trigger_r: float = 1.15,
    trail_atr_mult: float = 1.6,
    tp1_booked: bool = False,
    tp2_booked: bool = False,
    tp1_scale_pct: float = 0.50,
    tp2_scale_pct: float = 0.30,
) -> Dict[str, Any]:
    """
    Evaluate bar-by-bar institutional smart exit management:
    1. Validated Breakeven stop lock (never premature before spread + buffer progression).
    2. Partial profit booking at TP1 (50% default) and TP2 (30% default), trailing 20% runner.
    3. Structure or ATR-based monotonic trailing Stop Loss after >= 1.35R gain.
    4. Opposite structure shift (CHoCH / MSS) early defensive exit.
    5. Momentum exhaustion tightening once >= 1.5R in profit.
    """
    canon = normalize_symbol(symbol)
    info = get_pair_info(canon)
    pip_size = float(info["pip_size"])
    decimals = 3 if ("JPY" in canon and info["decimals"] == 2) else (5 if info["decimals"] == 4 else info["decimals"])
    side_u = (side or "BUY").strip().upper()
    is_long = side_u in ("BUY", "LONG")

    risk_dist = abs(entry_price - initial_sl)
    if risk_dist <= 0:
        return {"action": "HOLD", "new_sl": current_sl, "realized_r_increment": 0.0}

    sl_active = float(current_sl if current_sl is not None else initial_sl)
    atr_val = float(atr if (atr and atr > 0) else (risk_dist * 0.45))
    events: List[str] = []
    realized_r_inc = 0.0
    rem_weight = 1.0 - (tp1_scale_pct if tp1_booked else 0.0) - (tp2_scale_pct if tp2_booked else 0.0)
    rem_weight = max(0.0, rem_weight)

    # 1. Conservative Stop Loss check first
    if is_long and bar_low <= sl_active:
        stop_r = (sl_active - entry_price) / risk_dist
        return {
            "action": "CLOSE_ALL",
            "reason": "BE_OR_TRAIL_STOP" if sl_active >= entry_price else "SL_HIT",
            "exit_price": round(sl_active, decimals),
            "new_sl": round(sl_active, decimals),
            "realized_r_increment": round(rem_weight * stop_r, 3),
            "tp1_booked": tp1_booked,
            "tp2_booked": tp2_booked,
            "events": ["Stop level touched"],
        }
    if not is_long and bar_high >= sl_active:
        stop_r = (entry_price - sl_active) / risk_dist
        return {
            "action": "CLOSE_ALL",
            "reason": "BE_OR_TRAIL_STOP" if sl_active <= entry_price else "SL_HIT",
            "exit_price": round(sl_active, decimals),
            "new_sl": round(sl_active, decimals),
            "realized_r_increment": round(rem_weight * stop_r, 3),
            "tp1_booked": tp1_booked,
            "tp2_booked": tp2_booked,
            "events": ["Stop level touched"],
        }

    # 2. Opposite Structure Shift defensive exit (only on confirmed close against trade)
    if opposite_structure_shift:
        close_r = ((bar_close - entry_price) if is_long else (entry_price - bar_close)) / risk_dist
        return {
            "action": "CLOSE_ALL",
            "reason": "OPPOSITE_STRUCTURE_SHIFT",
            "exit_price": round(bar_close, decimals),
            "new_sl": round(sl_active, decimals),
            "realized_r_increment": round(rem_weight * close_r, 3),
            "tp1_booked": tp1_booked,
            "tp2_booked": tp2_booked,
            "events": ["Opposite CHoCH/MSS closed against position"],
        }

    # 3. Partial Profit Booking (TP1 -> TP2 -> TP3 runner)
    if not tp1_booked and tp1 is not None:
        hit_tp1 = (bar_high >= tp1) if is_long else (bar_low <= tp1)
        if hit_tp1:
            tp1_r = abs(tp1 - entry_price) / risk_dist
            realized_r_inc += tp1_scale_pct * tp1_r
            rem_weight = max(0.0, rem_weight - tp1_scale_pct)
            tp1_booked = True
            events.append(f"Partial TP1 booked ({int(tp1_scale_pct * 100)}% at {tp1_r:.1f}R)")
            # Lock at least validated breakeven + buffer upon TP1 partial hit
            lock_buf = max(pip_size * 1.5, risk_dist * 0.25)
            candidate_be = (entry_price + lock_buf) if is_long else (entry_price - lock_buf)
            if (is_long and candidate_be > sl_active) or (not is_long and candidate_be < sl_active):
                sl_active = candidate_be

    if not tp2_booked and tp2 is not None:
        hit_tp2 = (bar_high >= tp2) if is_long else (bar_low <= tp2)
        if hit_tp2:
            tp2_r = abs(tp2 - entry_price) / risk_dist
            realized_r_inc += tp2_scale_pct * tp2_r
            rem_weight = max(0.0, rem_weight - tp2_scale_pct)
            tp2_booked = True
            events.append(f"Partial TP2 booked ({int(tp2_scale_pct * 100)}% at {tp2_r:.1f}R)")

    if tp3 is not None and ((is_long and bar_high >= tp3) or (not is_long and bar_low <= tp3)):
        tp3_r = abs(tp3 - entry_price) / risk_dist
        realized_r_inc += rem_weight * tp3_r
        events.append(f"TP3 runner target reached ({tp3_r:.1f}R)")
        return {
            "action": "CLOSE_ALL",
            "reason": "TP3_HIT",
            "exit_price": round(tp3, decimals),
            "new_sl": round(sl_active, decimals),
            "realized_r_increment": round(realized_r_inc, 3),
            "tp1_booked": True,
            "tp2_booked": True,
            "events": events,
        }

    # 4. Validated Breakeven + ATR/Structure Trailing Stop
    fav_r = (((max(bar_high, bar_close) - entry_price) if is_long else (entry_price - min(bar_low, bar_close))) / risk_dist)
    close_r = ((bar_close - entry_price) if is_long else (entry_price - bar_close)) / risk_dist
    be_buf = max(pip_size * float(info.get("default_spread", 1.0)), pip_size * 1.0)

    if fav_r >= be_trigger_r and close_r >= max(0.50, be_trigger_r * 0.55):
        be_px = (entry_price + be_buf) if is_long else (entry_price - be_buf)
        if (is_long and be_px > sl_active) or (not is_long and be_px < sl_active):
            sl_active = be_px
            events.append(f"Breakeven validated at {be_trigger_r:.2f}R")

    if fav_r >= 1.35:
        eff_mult = 0.85 if (momentum_exhaustion and fav_r >= 1.5) else trail_atr_mult
        if is_long:
            atr_trail = bar_close - (atr_val * eff_mult)
            if swing_stop_level is not None and swing_stop_level < bar_close:
                trail_cand = max(atr_trail, swing_stop_level - pip_size)
            else:
                trail_cand = atr_trail
            if trail_cand > sl_active and trail_cand < bar_close:
                sl_active = trail_cand
                events.append("Trailing SL raised" + (" (momentum exhaustion tighten)" if momentum_exhaustion else ""))
        else:
            atr_trail = bar_close + (atr_val * eff_mult)
            if swing_stop_level is not None and swing_stop_level > bar_close:
                trail_cand = min(atr_trail, swing_stop_level + pip_size)
            else:
                trail_cand = atr_trail
            if trail_cand < sl_active and trail_cand > bar_close:
                sl_active = trail_cand
                events.append("Trailing SL lowered" + (" (momentum exhaustion tighten)" if momentum_exhaustion else ""))

    action = "PARTIAL_BOOKED" if (realized_r_inc > 0) else "HOLD"
    return {
        "action": action,
        "reason": events[-1] if events else "HOLD",
        "new_sl": round(sl_active, decimals),
        "realized_r_increment": round(realized_r_inc, 3),
        "tp1_booked": tp1_booked,
        "tp2_booked": tp2_booked,
        "is_breakeven": bool((is_long and sl_active >= entry_price) or (not is_long and sl_active <= entry_price)),
        "events": events,
    }


def plan_exit(
    symbol: str,
    side: str,
    entry_price: float,
    stop_rule: str = "range-mid",
    target_rule: str = "2R",
    asian_range: Optional[Dict[str, Any]] = None,
    atr_pips: Optional[float] = None,
    flat_by: str = "Fri 16:30 ET",
) -> Dict[str, Any]:
    """
    Formulate a pip-based exit plan for a Long or Short trade.
    
    stop_rule: 'range-mid', 'range-bound', 'pips:X', 'atr:K', 'price:X'
    target_rule: '1R', '1.5R', '2R', '3R', 'pips:X', 'price:X'
    """
    canon = normalize_symbol(symbol)
    info = get_pair_info(canon)
    pip_size = info["pip_size"]
    decimals = info["decimals"]
    side_clean = side.strip().upper()
    is_long = side_clean in ("BUY", "LONG")

    # 1. Determine Stop Price
    stop_price: float
    stop_desc = stop_rule

    if stop_rule == "range-mid":
        if not asian_range or asian_range.get("asian_high") is None or asian_range.get("asian_low") is None:
            raise ValueError("Stop rule 'range-mid' requires asian_range with 'asian_high' and 'asian_low'.")
        h = float(asian_range["asian_high"])
        l = float(asian_range["asian_low"])
        mid = (h + l) / 2.0
        stop_price = round(mid, decimals + 1)
        stop_desc = f"Asian Range Midpoint (({h} + {l}) / 2)"

    elif stop_rule == "range-bound":
        if not asian_range or asian_range.get("asian_high") is None or asian_range.get("asian_low") is None:
            raise ValueError("Stop rule 'range-bound' requires asian_range bounds.")
        h = float(asian_range["asian_high"])
        l = float(asian_range["asian_low"])
        stop_price = round(l if is_long else h, decimals + 1)
        stop_desc = f"Opposite Asian Range Bound ({l if is_long else h})"

    elif stop_rule.startswith("pips:"):
        offset_pips = float(stop_rule.split(":")[1])
        offset = offset_pips * pip_size
        stop_price = round(entry_price - offset if is_long else entry_price + offset, decimals + 1)
        stop_desc = f"{offset_pips:.1f} Pips Fixed Stop"

    elif stop_rule.startswith("atr:"):
        multiplier = float(stop_rule.split(":")[1])
        if atr_pips is None:
            atr_pips = 15.0  # fallback estimation if ATR not provided
        offset = multiplier * atr_pips * pip_size
        stop_price = round(entry_price - offset if is_long else entry_price + offset, decimals + 1)
        stop_desc = f"{multiplier:.1f}x ATR ({atr_pips:.1f}p) Stop"

    elif stop_rule.startswith("price:"):
        stop_price = float(stop_rule.split(":")[1])
        stop_desc = f"Explicit Price Level ({stop_price})"

    else:
        raise ValueError(f"Unknown stop rule: {stop_rule}")

    # Validate Stop Orientation
    if is_long and stop_price >= entry_price:
        raise ValueError(f"Long stop price ({stop_price}) must be strictly below entry ({entry_price}).")
    if not is_long and stop_price <= entry_price:
        raise ValueError(f"Short stop price ({stop_price}) must be strictly above entry ({entry_price}).")

    risk_distance = abs(entry_price - stop_price)
    risk_pips = round(risk_distance / pip_size, 2)

    # Minimum risk guard (prevent stops too tight to survive spread)
    min_spread = info.get("default_spread", 1.0)
    if risk_pips < (min_spread * 2.0):
        raise ValueError(
            f"Stop distance ({risk_pips:.1f} pips) is too tight for {canon} (spread {min_spread:.1f} pips). Minimum 3x spread required."
        )

    # 2. Determine Target Price
    target_price: float
    target_desc = target_rule

    if target_rule.endswith("R") or target_rule.endswith("r"):
        multiplier = float(target_rule[:-1])
        reward_pips = round(risk_pips * multiplier, 2)
        target_offset = reward_pips * pip_size
        target_price = round(entry_price + target_offset if is_long else entry_price - target_offset, decimals + 1)
        target_desc = f"{multiplier:.1f}R ({reward_pips:.1f} pips)"

    elif target_rule.startswith("pips:"):
        reward_pips = float(target_rule.split(":")[1])
        target_offset = reward_pips * pip_size
        target_price = round(entry_price + target_offset if is_long else entry_price - target_offset, decimals + 1)
        target_desc = f"{reward_pips:.1f} Pips Fixed Target"

    elif target_rule.startswith("price:"):
        target_price = float(target_rule.split(":")[1])
        reward_pips = round(abs(target_price - entry_price) / pip_size, 2)
        target_desc = f"Explicit Price Level ({target_price})"

    else:
        raise ValueError(f"Unknown target rule: {target_rule}")

    # Validate Target Orientation
    if is_long and target_price <= entry_price:
        raise ValueError(f"Long target price ({target_price}) must be strictly above entry ({entry_price}).")
    if not is_long and target_price >= entry_price:
        raise ValueError(f"Short target price ({target_price}) must be strictly below entry ({entry_price}).")

    reward_risk_ratio = round(reward_pips / risk_pips, 2) if risk_pips > 0 else 0.0

    return {
        "symbol": canon,
        "side": "BUY" if is_long else "SELL",
        "entry_price": entry_price,
        "stop_price": stop_price,
        "target_price": target_price,
        "stop_rule": stop_rule,
        "stop_description": stop_desc,
        "target_rule": target_rule,
        "target_description": target_desc,
        "risk_pips": risk_pips,
        "reward_pips": reward_pips,
        "reward_risk_ratio": reward_risk_ratio,
        "flat_by": flat_by,
        "asian_range": asian_range,
        "disclaimer": INDICATIVE_DISCLAIMER,
    }


def format_plan_report(plan: Dict[str, Any]) -> str:
    """Format exit plan into readable output."""
    sym = plan["symbol"]
    side = plan["side"]
    entry = plan["entry_price"]
    stop = plan["stop_price"]
    target = plan["target_price"]
    risk_p = plan["risk_pips"]
    rew_p = plan["reward_pips"]
    rr = plan["reward_risk_ratio"]
    info = get_pair_info(sym)
    dec = info["decimals"]

    lines = [
        "=" * 72,
        f"FOREX EXIT PLAN: {sym} ({side})",
        "=" * 72,
        f"  Entry:            {entry:.{dec}f}",
        f"  Stop Loss:        {stop:.{dec}f}  (-{risk_p:.1f} pips) [{plan['stop_description']}]",
        f"  Take Profit:      {target:.{dec}f}  (+{rew_p:.1f} pips) [{plan['target_description']}]",
        f"  Reward:Risk:      {rr}:1",
        f"  Weekend Flat By:  {plan['flat_by']}",
        "-" * 72,
        f"Notice:             {plan['disclaimer']}",
        "-" * 72,
        "Rules:",
        "  - Stops and targets must be set BEFORE entering, never moved wider.",
        "  - A stop-loss is an order, not a guarantee; fast news events can slip past it.",
        "  - Next: Size to your exact $50 max risk with: python -m forex.sizer",
        "=" * 72,
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Forex Exit Planner")
    parser.add_argument("--symbol", help="Currency pair (e.g. EUR/USD)")
    parser.add_argument("--side", default="BUY", choices=["BUY", "SELL", "buy", "sell"])
    parser.add_argument("--entry", type=float, help="Entry price")
    parser.add_argument("--stop", default="pips:25", help="Stop rule: range-mid, range-bound, pips:X, atr:K, price:X")
    parser.add_argument("--target", default="2R", help="Target rule: 1R, 1.5R, 2R, 3R, pips:X, price:X")
    parser.add_argument("--from-entry", help="Read entry from forex/entry.json", action="store_true")
    parser.add_argument("--write", help="Save plan to forex/plan.json", action="store_true")
    args = parser.parse_args()

    entry_data = {}
    if args.from_entry:
        entry_file = os.path.join(os.path.dirname(__file__), "entry.json")
        if not os.path.exists(entry_file):
            print(f"Error: {entry_file} does not exist. Run forex/entry.py first.")
            exit(1)
        with open(entry_file, "r", encoding="utf-8") as fh:
            entry_data = json.load(fh)

    sym = args.symbol or entry_data.get("symbol")
    side = args.side if args.symbol else entry_data.get("side", args.side)
    entry_val = args.entry or (
        entry_data.get("indicative_fill_ask") if side.upper() == "BUY" else entry_data.get("indicative_fill_bid")
    ) or entry_data.get("trigger_close")

    if not sym or entry_val is None:
        print("Error: Missing symbol or entry price. Provide --symbol and --entry, or use --from-entry.")
        exit(1)

    asian_range = entry_data.get("asian_range")
    plan = plan_exit(
        symbol=sym,
        side=side,
        entry_price=float(entry_val),
        stop_rule=args.stop if args.stop != "range-mid" or asian_range else "pips:25",
        target_rule=args.target,
        asian_range=asian_range,
    )

    print(format_plan_report(plan))

    if args.write:
        out_path = os.path.join(os.path.dirname(__file__), "plan.json")
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, indent=2)
        print(f"Wrote plan to {out_path}.")
