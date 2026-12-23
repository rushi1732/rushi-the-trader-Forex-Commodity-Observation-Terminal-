"""Historical Backtest Engine for Forex & COMEX Gold Paper Observation.

Strictly simulated observation:
- No look-ahead bias: each setup is evaluated strictly using past candles up to bar close.
- Accounts for realistic spread and 0.5 pip simulated slippage.
- Evaluates 2R exit targets against stop-loss invalidation levels.
- Purely simulated paper observation; zero broker connectivity.
"""

from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
import math

from .pairs import normalize_symbol, get_pair_info, to_pips, from_pips
from .profiles import get_instrument_profile
from .pricing import execution_price
from .exit import evaluate_smart_exit
from .sizer import size_position
from .data import fetch_chart, fetch_twelve_data_chart


def calculate_ema(values: List[float], period: int) -> List[Optional[float]]:
    """Compute Exponential Moving Average (EMA)."""
    if len(values) < period:
        return [None] * len(values)

    result: List[Optional[float]] = [None] * (period - 1)
    # Simple average for initial seed
    sma = sum(values[:period]) / period
    result.append(sma)

    k = 2.0 / (period + 1.0)
    current_ema = sma
    for val in values[period:]:
        current_ema = (val * k) + (current_ema * (1.0 - k))
        result.append(current_ema)

    return result


def _session_label_from_timestamp(ts_val: Any) -> str:
    """Classify trading session name (ET) from epoch timestamp or ISO string."""
    try:
        if isinstance(ts_val, (int, float)):
            dt_utc = datetime.fromtimestamp(float(ts_val), tz=timezone.utc)
        else:
            s = str(ts_val).replace(" UTC", "").replace(" ", "T")
            dt_utc = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        hour_utc = dt_utc.hour
        # Approximate ET mapping: UTC-5/UTC-4 (London 07-12 UTC, Overlap 12-16 UTC, NY 16-21 UTC, Asian 21-07 UTC)
        if 12 <= hour_utc < 16:
            return "London/NY Overlap"
        if 7 <= hour_utc < 12:
            return "London"
        if 16 <= hour_utc < 21:
            return "New York"
        return "Asian / Off-Peak"
    except Exception:
        return "Other"


def _summarize_backtest_trades(
    trades: List[Dict[str, Any]],
    max_loss_usd: float,
    missed_valid_setups: int = 0,
) -> Dict[str, Any]:
    """Compute authentic metrics, expectancy, 10 institutional KPIs, BUY/SELL, regime, session, and strategy splits."""
    wins = 0
    losses = 0
    gross_profits = 0.0
    gross_losses = 0.0
    cumulative_pnl = 0.0
    peak_pnl = 0.0
    max_drawdown_usd = 0.0
    r_multiples: List[float] = []
    consec_losses = 0
    max_consec_losses = 0
    sl_hit_count = 0
    delay_vals: List[float] = []

    buy_stats = {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0}
    sell_stats = {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0}
    session_map: Dict[str, Dict[str, Any]] = {}
    strategy_map: Dict[str, Dict[str, Any]] = {}
    strategy_type_map: Dict[str, Dict[str, Any]] = {}
    regime_map: Dict[str, Dict[str, Any]] = {}

    for t in trades:
        outcome = t.get("outcome", "")
        pnl = float(t.get("pnl_usd", 0.0) or 0.0)
        risk_amt = max(0.01, float(t.get("risk_usd") or max_loss_usd or 50.0))
        r_mult = pnl / risk_amt
        r_multiples.append(r_mult)

        if isinstance(t.get("entry_delay_bars"), (int, float)):
            delay_vals.append(float(t["entry_delay_bars"]))
        if str(t.get("close_reason") or "").upper() == "SL_HIT" or (outcome == "LOSS" and not t.get("close_reason")):
            sl_hit_count += 1

        cumulative_pnl += pnl
        if cumulative_pnl > peak_pnl:
            peak_pnl = cumulative_pnl
        dd = peak_pnl - cumulative_pnl
        if dd > max_drawdown_usd:
            max_drawdown_usd = dd

        is_win = outcome == "WIN" or pnl > 0
        if is_win:
            wins += 1
            gross_profits += max(0.0, pnl)
            consec_losses = 0
        else:
            losses += 1
            gross_losses += abs(min(0.0, pnl))
            consec_losses += 1
            if consec_losses > max_consec_losses:
                max_consec_losses = consec_losses

        side = str(t.get("side", "BUY")).upper()
        bucket = buy_stats if side == "BUY" else sell_stats
        bucket["trades"] += 1
        bucket["pnl_usd"] = round(bucket["pnl_usd"] + pnl, 2)
        if is_win:
            bucket["wins"] += 1
        else:
            bucket["losses"] += 1

        sess = t.get("session") or _session_label_from_timestamp(t.get("entry_ts") or t.get("entry_time"))
        s_row = session_map.setdefault(sess, {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0})
        s_row["trades"] += 1
        s_row["pnl_usd"] = round(s_row["pnl_usd"] + pnl, 2)
        if is_win:
            s_row["wins"] += 1
        else:
            s_row["losses"] += 1

        strat_name = str(t.get("strategy", "Institutional"))[:48]
        st_row = strategy_map.setdefault(strat_name, {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0})
        st_row["trades"] += 1
        st_row["pnl_usd"] = round(st_row["pnl_usd"] + pnl, 2)
        if is_win:
            st_row["wins"] += 1
        else:
            st_row["losses"] += 1

        stype = str(t.get("strategy_type") or "TREND")
        ty_row = strategy_type_map.setdefault(stype, {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0})
        ty_row["trades"] += 1
        ty_row["pnl_usd"] = round(ty_row["pnl_usd"] + pnl, 2)
        if is_win:
            ty_row["wins"] += 1
        else:
            ty_row["losses"] += 1

        reg_name = str(t.get("regime") or "Unknown")
        rg_row = regime_map.setdefault(reg_name, {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0})
        rg_row["trades"] += 1
        rg_row["pnl_usd"] = round(rg_row["pnl_usd"] + pnl, 2)
        if is_win:
            rg_row["wins"] += 1
        else:
            rg_row["losses"] += 1

    total_trades = wins + losses
    win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
    profit_factor = (gross_profits / gross_losses) if gross_losses > 0 else (gross_profits if gross_profits > 0 else 1.0)
    avg_win = (gross_profits / wins) if wins > 0 else 0.0
    avg_loss = (gross_losses / losses) if losses > 0 else 0.0
    avg_rr = (avg_win / avg_loss) if avg_loss > 0 else (2.0 if wins > 0 else 0.0)
    expectancy_usd = (cumulative_pnl / total_trades) if total_trades > 0 else 0.0
    expectancy_r = (sum(r_multiples) / len(r_multiples)) if r_multiples else 0.0
    sl_freq = (sl_hit_count / total_trades * 100.0) if total_trades > 0 else 0.0
    avg_delay = (sum(delay_vals) / len(delay_vals)) if delay_vals else 0.0

    for d in (buy_stats, sell_stats):
        d["win_rate_pct"] = round((d["wins"] / d["trades"]) * 100.0, 1) if d["trades"] > 0 else 0.0
    for mp in (session_map, strategy_map, strategy_type_map, regime_map):
        for d in mp.values():
            d["win_rate_pct"] = round((d["wins"] / d["trades"]) * 100.0, 1) if d["trades"] > 0 else 0.0

    return {
        "total_trades": total_trades,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(win_rate, 1),
        "net_pnl_usd": round(cumulative_pnl, 2),
        "gross_profit_usd": round(gross_profits, 2),
        "gross_loss_usd": round(gross_losses, 2),
        "profit_factor": round(profit_factor, 2),
        "avg_win_usd": round(avg_win, 2),
        "avg_loss_usd": round(avg_loss, 2),
        "avg_rr": round(avg_rr, 2),
        "expectancy_usd": round(expectancy_usd, 2),
        "expectancy_r": round(expectancy_r, 2),
        "max_drawdown_usd": round(max_drawdown_usd, 2),
        "max_drawdown_pct": round((max_drawdown_usd / 5000.0) * 100.0, 2),
        "max_consecutive_losses": max_consec_losses,
        "sl_hit_frequency_pct": round(sl_freq, 1),
        "avg_entry_delay_bars": round(avg_delay, 2),
        "missed_valid_setups": int(missed_valid_setups),
        "risk_per_trade_usd": max_loss_usd,
        "buy_vs_sell": {"BUY": buy_stats, "SELL": sell_stats},
        "session_breakdown": session_map,
        "strategy_breakdown": strategy_map,
        "strategy_type_breakdown": strategy_type_map,
        "regime_breakdown": regime_map,
    }


def _simulate_institutional_replay(
    candles: List[Dict[str, Any]],
    canon: str,
    interval: str,
    max_loss_usd: float,
    spread_pips: float,
    slippage_pips: float,
    start_idx: int = 35,
    entry_mode: str = "confirmed",
    engine_version: str = "upgraded",
    diagnostics_out: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Bar-by-bar 8-strategy confluence replay with strict no-lookahead slicing & Smart Exit support."""
    from .signals import evaluate_confluence_signal

    prof = get_instrument_profile(canon)
    dec = int(prof.get("signal_decimals", 2 if ("XAU" in canon or "BTC" in canon or "JPY" in canon) else 5))
    is_gold = "XAU" in canon
    trades: List[Dict[str, Any]] = []
    cumulative_pnl = 0.0
    n_candles = len(candles)
    i = max(25, start_idx)
    missed_valid = 0

    while i < n_candles - 1:
        win_start = max(0, i + 1 - 220)
        sub = candles[win_start : i + 1]
        c_bar = candles[i]
        c_close = c_bar["close"]
        c_ts = c_bar.get("timestamp") or c_bar.get("datetime_utc", "N/A")
        bar_dt = datetime.fromtimestamp(float(c_ts), tz=timezone.utc) if isinstance(c_ts, (int, float)) and c_ts > 0 else None

        sig = evaluate_confluence_signal(
            symbol=canon,
            candles=sub,
            interval=interval,
            now_dt=bar_dt,
            live_price=c_close,
            live_spread_pips=spread_pips,
            offline_data={"dummy": True},
            entry_mode=entry_mode,
            max_risk_usd=max_loss_usd,
        )
        action = sig.get("action")
        if action not in ("BUY", "SELL"):
            ds = sig.get("dual_scores") or {}
            b_q = (ds.get("buy") or {}).get("quality")
            s_q = (ds.get("sell") or {}).get("quality")
            if b_q in ("VALID SETUP", "HIGH QUALITY") or s_q in ("VALID SETUP", "HIGH QUALITY"):
                missed_valid += 1
            i += 1
            continue

        plan = sig.get("execution_plan", {})
        stop_price = plan.get("stop_loss")
        target_price = plan.get("take_profit_1")
        target_price_2 = plan.get("take_profit_2")
        target_price_3 = plan.get("take_profit_3")
        if not stop_price or not target_price:
            i += 1
            continue

        sim_fill = execution_price(
            symbol=canon,
            side=action,
            mid_price=c_close,
            spread_pips=spread_pips,
            slippage_pips=slippage_pips,
        )
        if to_pips(canon, abs(sim_fill - stop_price)) < float(prof.get("min_sl_pips", 3.0) * 0.4):
            i += 1
            continue

        sizing = size_position(
            symbol=canon,
            side=action,
            entry_price=sim_fill,
            stop_price=stop_price,
            max_loss_usd=max_loss_usd,
        )
        actual_risk = sizing.get("max_loss_usd", max_loss_usd)
        rr1 = float(plan.get("rr_ratio_tp1") or 2.0)

        # Estimate bar delay from latest structural pivot / sweep if available
        smc_struct = ((sig.get("components") or {}).get("smc") or {}).get("structure") or {}
        bos_idx = ((smc_struct.get("latest_bos") or {}).get("index"))
        entry_delay = max(0, (len(sub) - 1) - int(bos_idx)) if isinstance(bos_idx, (int, float)) else 0

        outcome = "OPEN"
        close_reason = "OPEN"
        exit_bar_idx = i
        exit_price = sim_fill
        exit_time = c_ts
        trade_pnl_usd = 0.0

        if engine_version == "upgraded":
            cur_sl = float(stop_price)
            tp1_booked = False
            tp2_booked = False
            total_r_realized = 0.0
            init_risk_px = max(1e-6, abs(sim_fill - stop_price))
            max_j = min(i + 80, n_candles)
            for j in range(i + 1, max_j):
                f_c = candles[j]
                f_h = float(f_c["high"])
                f_l = float(f_c["low"])
                f_cl = float(f_c["close"])
                f_t = f_c.get("timestamp") or f_c.get("datetime_utc", "N/A")
                atr_slice = candles[max(0, j - 13) : j + 1]
                bar_atr = sum(float(x["high"]) - float(x["low"]) for x in atr_slice) / max(1, len(atr_slice))
                smart_out = evaluate_smart_exit(
                    symbol=canon,
                    side=action,
                    entry_price=sim_fill,
                    initial_sl=stop_price,
                    current_sl=cur_sl,
                    tp1=target_price,
                    tp2=target_price_2,
                    tp3=target_price_3,
                    bar_high=f_h,
                    bar_low=f_l,
                    bar_close=f_cl,
                    atr=bar_atr,
                    be_trigger_r=float(prof.get("be_trigger_r", 1.15)),
                    tp1_booked=tp1_booked,
                    tp2_booked=tp2_booked,
                )
                total_r_realized += float(smart_out.get("realized_r_increment", 0.0) or 0.0)
                tp1_booked = bool(smart_out.get("tp1_booked", tp1_booked))
                tp2_booked = bool(smart_out.get("tp2_booked", tp2_booked))
                if smart_out.get("new_sl") is not None:
                    cur_sl = float(smart_out["new_sl"])

                if smart_out.get("action") == "CLOSE_ALL":
                    close_reason = str(smart_out.get("reason", "EXIT"))
                    exit_bar_idx = j
                    exit_price = float(smart_out.get("exit_price") or f_cl)
                    exit_time = f_t
                    trade_pnl_usd = actual_risk * total_r_realized
                    if abs(trade_pnl_usd) < 0.05 and not tp1_booked and close_reason in ("BE_OR_TRAIL_STOP", "SL_HIT"):
                        close_reason = "BE_HIT"
                    outcome = "WIN" if trade_pnl_usd > 0 else "LOSS"
                    break
            else:
                # Close out cleanly at end of simulation window if still open (especially if partials already booked)
                if max_j > i + 1:
                    f_last = candles[max_j - 1]
                    f_cl = float(f_last["close"])
                    f_t = f_last.get("timestamp") or f_last.get("datetime_utc", "N/A")
                    rem_w = max(0.0, 1.0 - (0.50 if tp1_booked else 0.0) - (0.30 if tp2_booked else 0.0))
                    close_r = ((f_cl - sim_fill) if action == "BUY" else (sim_fill - f_cl)) / init_risk_px
                    total_r_realized += rem_w * close_r
                    trade_pnl_usd = actual_risk * total_r_realized
                    close_reason = "TP1_PARTIAL_END" if tp1_booked else "WINDOW_END"
                    exit_bar_idx = max_j - 1
                    exit_price = f_cl
                    exit_time = f_t
                    outcome = "WIN" if trade_pnl_usd > 0 else "LOSS"
        else:
            for j in range(i + 1, min(i + 65, n_candles)):
                f_c = candles[j]
                f_h = f_c["high"]
                f_l = f_c["low"]
                f_t = f_c.get("timestamp") or f_c.get("datetime_utc", "N/A")

                if action == "BUY":
                    if f_l <= stop_price:
                        outcome, close_reason, exit_bar_idx, exit_price, exit_time = "LOSS", "SL_HIT", j, stop_price, f_t
                        trade_pnl_usd = -actual_risk
                        break
                    elif f_h >= target_price:
                        outcome, close_reason, exit_bar_idx, exit_price, exit_time = "WIN", "TP1_HIT", j, target_price, f_t
                        trade_pnl_usd = actual_risk * rr1
                        break
                else:
                    if f_h >= stop_price:
                        outcome, close_reason, exit_bar_idx, exit_price, exit_time = "LOSS", "SL_HIT", j, stop_price, f_t
                        trade_pnl_usd = -actual_risk
                        break
                    elif f_l <= target_price:
                        outcome, close_reason, exit_bar_idx, exit_price, exit_time = "WIN", "TP1_HIT", j, target_price, f_t
                        trade_pnl_usd = actual_risk * rr1
                        break

        if outcome in ("WIN", "LOSS"):
            cumulative_pnl += trade_pnl_usd
            entry_dt = datetime.fromtimestamp(c_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if isinstance(c_ts, (int, float)) else str(c_ts)
            exit_dt = datetime.fromtimestamp(exit_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if isinstance(exit_time, (int, float)) else str(exit_time)
            trades.append({
                "trade_no": len(trades) + 1,
                "symbol": canon,
                "side": action,
                "strategy_type": sig.get("strategy_type") or "TREND",
                "regime": (sig.get("regime") or {}).get("regime") or "Unknown",
                "timeframe": interval,
                "entry_ts": c_ts,
                "entry_time": entry_dt,
                "exit_time": exit_dt,
                "entry_delay_bars": entry_delay,
                "session": _session_label_from_timestamp(c_ts),
                "entry_price": round(sim_fill, dec),
                "stop_price": round(stop_price, dec),
                "target_price": round(target_price, dec),
                "exit_price": round(exit_price, dec),
                "close_reason": close_reason,
                "lot_size": sizing.get("lot_size", 0.01),
                "units": sizing.get("units", 1),
                "unit_label": "oz" if is_gold else "units",
                "risk_usd": actual_risk,
                "outcome": outcome,
                "pnl_usd": round(trade_pnl_usd, 2),
                "cumulative_pnl_usd": round(cumulative_pnl, 2),
                "strategy": f"{sig.get('strategy_type', 'TREND')} Dual Engine ({sig.get('signal_quality', 'VALID SETUP')})",
            })
            i = exit_bar_idx + 1
        else:
            i += 1

    if diagnostics_out is not None:
        diagnostics_out["missed_valid_setups"] = missed_valid
    return trades


def compute_paper_performance_summary(journal: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute live paper-trading performance strictly from actual recorded journal entries."""
    total_signals = len(journal or [])
    if not journal:
        return {
            "total_signals": 0,
            "executed_trades": 0,
            "open_trades": 0,
            "closed_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": None,
            "net_pnl_usd": 0.0,
            "avg_rr": None,
            "expectancy_usd": 0.0,
            "profit_factor": None,
            "max_drawdown_usd": 0.0,
            "buy_vs_sell": {"BUY": {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0, "win_rate_pct": 0.0}, "SELL": {"trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0, "win_rate_pct": 0.0}},
            "session_breakdown": {},
            "strategy_breakdown": {},
            "note": "No paper trades recorded yet.",
        }

    open_trades = [j for j in journal if str(j.get("status", "")).upper() == "OPEN"]
    closed = [j for j in journal if str(j.get("status", "")).upper() != "OPEN"]
    normalized_closed: List[Dict[str, Any]] = []
    for item in reversed(closed):
        pnl = float(item.get("pnl_usd", 0.0) or 0.0)
        normalized_closed.append({
            "side": item.get("side", "BUY"),
            "pnl_usd": pnl,
            "risk_usd": float(item.get("risk_usd") or 50.0),
            "outcome": "WIN" if pnl > 0 else "LOSS",
            "entry_time": item.get("timestamp", ""),
            "strategy": item.get("note", "Paper Observation"),
        })
    metrics = _summarize_backtest_trades(normalized_closed, 50.0) if normalized_closed else _summarize_backtest_trades([], 50.0)
    return {
        "total_signals": total_signals,
        "executed_trades": total_signals,
        "open_trades": len(open_trades),
        "closed_trades": len(normalized_closed),
        "wins": metrics["wins"],
        "losses": metrics["losses"],
        "win_rate_pct": metrics["win_rate_pct"] if normalized_closed else None,
        "net_pnl_usd": metrics["net_pnl_usd"],
        "avg_rr": metrics["avg_rr"] if normalized_closed else None,
        "expectancy_usd": metrics["expectancy_usd"],
        "profit_factor": metrics["profit_factor"] if normalized_closed else None,
        "max_drawdown_usd": metrics["max_drawdown_usd"],
        "buy_vs_sell": metrics["buy_vs_sell"],
        "session_breakdown": metrics["session_breakdown"],
        "strategy_breakdown": metrics["strategy_breakdown"],
        "note": "Computed strictly from recorded paper observation journal entries." if normalized_closed else f"{len(open_trades)} open trade(s); awaiting exit for closed metrics.",
    }


def run_backtest(
    symbol: str = "XAU/USD",
    interval: str = "5m",
    range_period: str = "5d",
    offline_data: Optional[Dict[str, Any]] = None,
    max_loss_usd: float = 50.0,
    lookback_window: int = 15,
    twelve_data_api_key: Optional[str] = None,
    mode: str = "range_breakout",
    walk_forward: bool = True,
    entry_mode: str = "confirmed",
    engine_version: str = "upgraded",
) -> Dict[str, Any]:
    """Execute historical bar-by-bar backtest with optional walk-forward out-of-sample split.

    Guarantees:
    - No look-ahead: trades triggered strictly on completed candles.
    - Fills include bid/ask spread and 0.5 pip slippage.
    - Supports both 'range_breakout' (default) and 'institutional' (8-strategy confluence).
    """
    canon = normalize_symbol(symbol)
    pair_info = get_pair_info(canon)
    is_gold = "XAU" in canon
    spread_pips = pair_info.get("default_spread", 1.0)
    slippage_pips = 0.5

    # 1. Fetch candles
    chart = None
    if is_gold and twelve_data_api_key:
        try:
            chart = fetch_twelve_data_chart(
                symbol=canon,
                interval=interval,
                api_key=twelve_data_api_key,
                offline_data=offline_data,
            )
        except Exception:
            chart = None

    if chart is None:
        try:
            chart = fetch_chart(
                symbol=canon,
                interval=interval,
                range_period=range_period,
                offline_data=offline_data,
            )
        except Exception as e:
            return {
                "symbol": canon,
                "status": "ERROR",
                "error": f"Failed to load chart data for backtest: {str(e)}",
                "trades": [],
                "metrics": {
                    "total_trades": 0,
                    "wins": 0,
                    "losses": 0,
                    "win_rate_pct": None,
                    "win_rate_label": "N/A (Error)",
                    "net_pnl_usd": 0.0,
                    "profit_factor": 1.0,
                    "max_drawdown_usd": 0.0,
                },
            }

    candles = chart.get("candles", [])
    if len(candles) < lookback_window + 5:
        return {
            "symbol": canon,
            "status": "INSUFFICIENT_DATA",
            "error": f"Insufficient data/logic: {len(candles)} candles available, at least {lookback_window + 5} required.",
            "trades": [],
            "metrics": {
                "total_trades": 0,
                "win_rate_pct": 0.0,
                "net_pnl_usd": 0.0,
            },
            "disclaimer": "Historical backtest is simulated observation only. Past performance does not guarantee future results."
        }

    is_institutional = (mode == "institutional")
    trades: List[Dict[str, Any]] = []
    bt_diag: Dict[str, Any] = {"missed_valid_setups": 0}
    if is_institutional:
        trades = _simulate_institutional_replay(
            candles=candles,
            canon=canon,
            interval=interval,
            max_loss_usd=max_loss_usd,
            spread_pips=spread_pips,
            slippage_pips=slippage_pips,
            entry_mode=entry_mode,
            engine_version=engine_version,
            diagnostics_out=bt_diag,
        )
    else:
        cumulative_pnl = 0.0
        i = lookback_window
        n_candles = len(candles)

        while i < n_candles - 1:
            # Strict no look-ahead: reference range is computed only from past completed candles
            ref_candles = candles[i - lookback_window : i]
            range_high = max(c["high"] for c in ref_candles)
            range_low = min(c["low"] for c in ref_candles)
            range_mid = (range_high + range_low) / 2.0

            current_candle = candles[i]
            c_close = current_candle["close"]
            c_time = current_candle.get("datetime_utc") or str(current_candle.get("timestamp", "N/A"))

            trade_side = None
            stop_price = None

            # Long breakout: completed candle closes strictly above reference range high
            if c_close > range_high:
                trade_side = "BUY"
                stop_price = range_mid
            # Short breakdown: completed candle closes strictly below reference range low
            elif c_close < range_low:
                trade_side = "SELL"
                stop_price = range_mid

            if trade_side is None:
                i += 1
                continue

            # Simulated fill at bar close + spread + slippage
            sim_fill = execution_price(
                symbol=canon,
                side=trade_side,
                mid_price=c_close,
                spread_pips=spread_pips,
                slippage_pips=slippage_pips,
            )

            risk_pips_val = to_pips(canon, abs(sim_fill - stop_price))
            if risk_pips_val < 3.0:
                i += 1
                continue

            target_dist = abs(sim_fill - stop_price) * 2.0
            if trade_side == "BUY":
                target_price = sim_fill + target_dist
            else:
                target_price = sim_fill - target_dist

            # Position sizing
            sizing = size_position(
                symbol=canon,
                side=trade_side,
                entry_price=sim_fill,
                stop_price=stop_price,
                max_loss_usd=max_loss_usd,
            )
            trade_lot_size = sizing.get("lot_size", 0.01)
            trade_units = sizing.get("units", 1)
            actual_risk_usd = sizing.get("max_loss_usd", max_loss_usd)

            # Forward scan future bars to see outcome
            outcome = "OPEN"
            exit_bar_idx = i
            exit_price = sim_fill
            exit_time = c_time
            trade_pnl_usd = 0.0

            for j in range(i + 1, min(i + 65, n_candles)):
                f_candle = candles[j]
                f_high = f_candle["high"]
                f_low = f_candle["low"]
                f_time = f_candle.get("datetime_utc") or str(f_candle.get("timestamp", "N/A"))

                if trade_side == "BUY":
                    # Check stop first (conservative assumption)
                    if f_low <= stop_price:
                        outcome = "LOSS"
                        exit_bar_idx = j
                        exit_price = stop_price
                        exit_time = f_time
                        trade_pnl_usd = -actual_risk_usd
                        break
                    elif f_high >= target_price:
                        outcome = "WIN"
                        exit_bar_idx = j
                        exit_price = target_price
                        exit_time = f_time
                        trade_pnl_usd = actual_risk_usd * 2.0  # 2R win
                        break
                else:  # SELL
                    if f_high >= stop_price:
                        outcome = "LOSS"
                        exit_bar_idx = j
                        exit_price = stop_price
                        exit_time = f_time
                        trade_pnl_usd = -actual_risk_usd
                        break
                    elif f_low <= target_price:
                        outcome = "WIN"
                        exit_bar_idx = j
                        exit_price = target_price
                        exit_time = f_time
                        trade_pnl_usd = actual_risk_usd * 2.0  # 2R win
                        break

            if outcome in ("WIN", "LOSS"):
                cumulative_pnl += trade_pnl_usd
                if isinstance(c_time, (int, float)):
                    trade_entry_dt = datetime.fromtimestamp(c_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                else:
                    trade_entry_dt = str(c_time)

                if isinstance(exit_time, (int, float)):
                    trade_exit_dt = datetime.fromtimestamp(exit_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                else:
                    trade_exit_dt = str(exit_time)

                raw_ts = current_candle.get("timestamp") or c_time
                trades.append({
                    "trade_no": len(trades) + 1,
                    "symbol": canon,
                    "side": trade_side,
                    "timeframe": interval,
                    "entry_ts": raw_ts,
                    "entry_time": trade_entry_dt,
                    "exit_time": trade_exit_dt,
                    "session": _session_label_from_timestamp(raw_ts),
                    "entry_price": round(sim_fill, 2 if is_gold else 5),
                    "stop_price": round(stop_price, 2 if is_gold else 5),
                    "target_price": round(target_price, 2 if is_gold else 5),
                    "exit_price": round(exit_price, 2 if is_gold else 5),
                    "lot_size": trade_lot_size,
                    "units": trade_units,
                    "unit_label": "oz" if is_gold else "units",
                    "risk_usd": actual_risk_usd,
                    "outcome": outcome,
                    "pnl_usd": round(trade_pnl_usd, 2),
                    "cumulative_pnl_usd": round(cumulative_pnl, 2),
                    "strategy": "trader-scanner (Range Breakout) + trader-entry (Candle Close) + trader-exit (2R Plan)",
                })

                # Advance outer loop past the trade exit bar to prevent duplicate entries on the same swing
                i = exit_bar_idx + 1
            else:
                i += 1

    metrics_obj = _summarize_backtest_trades(trades, max_loss_usd, missed_valid_setups=int(bt_diag.get("missed_valid_setups", 0)))

    # Walk-Forward Out-of-Sample Split (Chronological 70% In-Sample vs 30% Out-of-Sample)
    walk_forward_summary: Optional[Dict[str, Any]] = None
    if walk_forward and len(candles) >= 35:
        split_idx = int(len(candles) * 0.70)
        split_ts = candles[split_idx].get("timestamp") if split_idx < len(candles) else None
        is_trades = [t for t in trades if (isinstance(t.get("entry_ts"), (int, float)) and split_ts and t["entry_ts"] < split_ts)]
        oos_trades = [t for t in trades if t not in is_trades]
        is_metrics = _summarize_backtest_trades(is_trades, max_loss_usd)
        oos_metrics = _summarize_backtest_trades(oos_trades, max_loss_usd)
        # 3-Fold Chronological Walk-Forward Out-of-Sample segments
        folds = []
        fold_size = max(15, (len(candles) - 35) // 3)
        for fi in range(3):
            f_start = min(len(candles) - 1, 35 + fi * fold_size)
            f_end = min(len(candles), f_start + fold_size) if fi < 2 else len(candles)
            t_start = candles[f_start].get("timestamp") if f_start < len(candles) else None
            t_end = candles[f_end - 1].get("timestamp") if f_end - 1 < len(candles) else None
            f_trades = [
                t for t in trades
                if isinstance(t.get("entry_ts"), (int, float)) and t_start and t_end and t_start <= t["entry_ts"] <= t_end
            ]
            f_met = _summarize_backtest_trades(f_trades, max_loss_usd)
            folds.append({
                "fold": fi + 1,
                "bars": max(0, f_end - f_start),
                "trades": f_met["total_trades"],
                "win_rate_pct": f_met["win_rate_pct"],
                "net_pnl_usd": f_met["net_pnl_usd"],
                "expectancy_r": f_met["expectancy_r"],
            })

        if is_metrics["total_trades"] == 0 and oos_metrics["total_trades"] == 0:
            wf_verdict = "INSUFFICIENT_TRADES"
        elif oos_metrics["total_trades"] > 0 and oos_metrics["expectancy_r"] >= 0:
            wf_verdict = "PASS_OOS_POSITIVE"
        elif oos_metrics["total_trades"] == 0:
            wf_verdict = "NO_OOS_TRADES"
        else:
            wf_verdict = "CAUTION_OOS_NEGATIVE"
        walk_forward_summary = {
            "split_ratio": 0.70,
            "in_sample_bars": split_idx,
            "out_of_sample_bars": len(candles) - split_idx,
            "in_sample": is_metrics,
            "out_of_sample": oos_metrics,
            "walk_forward_folds": folds,
            "verdict": wf_verdict,
        }

    t0 = candles[0].get("timestamp") or candles[0].get("datetime_utc", "N/A")
    t1 = candles[-1].get("timestamp") or candles[-1].get("datetime_utc", "N/A")
    if isinstance(t0, (int, float)):
        start_date = datetime.fromtimestamp(t0, tz=timezone.utc).strftime("%Y-%m-%d")
    else:
        start_date = str(t0)[:10]

    if isinstance(t1, (int, float)):
        end_date = datetime.fromtimestamp(t1, tz=timezone.utc).strftime("%Y-%m-%d")
    else:
        end_date = str(t1)[:10]

    return {
        "symbol": canon,
        "interval": interval,
        "mode": mode,
        "status": "COMPLETED",
        "date_range": f"{start_date} to {end_date}",
        "candles_analyzed": len(candles),
        "metrics": metrics_obj,
        "summary": metrics_obj,
        "walk_forward": walk_forward_summary,
        "trades": trades,
        "disclaimer": (
            "HISTORICAL BACKTEST NOTICE: Results are strictly from simulated historical candle replay with spread and 0.5 pip slippage. "
            "No live orders, no broker connections. Past simulated performance does not guarantee future results."
        ),
        "paper_only": True,
    }


def compare_engines_backtest(
    symbol: str = "XAU/USD",
    interval: str = "5m",
    range_period: str = "5d",
    offline_data: Optional[Dict[str, Any]] = None,
    max_loss_usd: float = 50.0,
    twelve_data_api_key: Optional[str] = None,
    candles: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Scientifically compare identical historical datasets across:
    1. Old/Baseline Range-Breakout Engine (mode='range_breakout')
    2. Old Fixed-Exit Institutional Replay (engine_version='legacy_baseline', mode='institutional')
    3. Upgraded Dual-Strategy Confirmed Engine (engine_version='upgraded', entry_mode='confirmed')
    4. Upgraded Dual-Strategy Early Engine (engine_version='upgraded', entry_mode='early')
    Zero parameter optimization on test slices; includes 70/30 OOS & 3-fold walk-forward.
    """
    canon = normalize_symbol(symbol)
    if candles is not None:
        shared_offline = {"symbol": canon, "candles": candles}
    elif offline_data is not None:
        shared_offline = offline_data
    else:
        chart = fetch_twelve_data_chart(symbol=canon, interval=interval, range_period=range_period, api_key=twelve_data_api_key)
        raw_candles = chart.get("candles") if chart else []
        if not raw_candles:
            chart = fetch_chart(symbol=canon, interval=interval, range_period=range_period)
            raw_candles = chart.get("candles") if chart else []
        shared_offline = {"symbol": canon, "candles": raw_candles}

    old_range = run_backtest(
        symbol=canon,
        interval=interval,
        range_period=range_period,
        offline_data=shared_offline,
        max_loss_usd=max_loss_usd,
        mode="range_breakout",
        walk_forward=True,
    )
    old_fixed_inst = run_backtest(
        symbol=canon,
        interval=interval,
        range_period=range_period,
        offline_data=shared_offline,
        max_loss_usd=max_loss_usd,
        mode="institutional",
        walk_forward=True,
        entry_mode="confirmed",
        engine_version="legacy_baseline",
    )
    new_confirmed = run_backtest(
        symbol=canon,
        interval=interval,
        range_period=range_period,
        offline_data=shared_offline,
        max_loss_usd=max_loss_usd,
        mode="institutional",
        walk_forward=True,
        entry_mode="confirmed",
        engine_version="upgraded",
    )
    new_early = run_backtest(
        symbol=canon,
        interval=interval,
        range_period=range_period,
        offline_data=shared_offline,
        max_loss_usd=max_loss_usd,
        mode="institutional",
        walk_forward=True,
        entry_mode="early",
        engine_version="upgraded",
    )

    m_old_rb = old_range.get("metrics") or {}
    m_old_fi = old_fixed_inst.get("metrics") or {}
    m_new_c = new_confirmed.get("metrics") or {}
    m_new_e = new_early.get("metrics") or {}

    return {
        "symbol": canon,
        "interval": interval,
        "candles_analyzed": new_confirmed.get("candles_analyzed", 0),
        "date_range": new_confirmed.get("date_range"),
        "old_range_breakout": old_range,
        "old_fixed_exit_institutional": old_fixed_inst,
        "upgraded_confirmed": new_confirmed,
        "upgraded_early": new_early,
        "comparison_delta_vs_range_breakout": {
            "trades_delta": int(m_new_c.get("total_trades", 0)) - int(m_old_rb.get("total_trades", 0)),
            "win_rate_delta_pct": round(float(m_new_c.get("win_rate_pct", 0.0)) - float(m_old_rb.get("win_rate_pct", 0.0)), 1),
            "net_pnl_delta_usd": round(float(m_new_c.get("net_pnl_usd", 0.0)) - float(m_old_rb.get("net_pnl_usd", 0.0)), 2),
            "profit_factor_delta": round(float(m_new_c.get("profit_factor", 1.0)) - float(m_old_rb.get("profit_factor", 1.0)), 2),
            "sl_frequency_delta_pct": round(float(m_new_c.get("sl_hit_frequency_pct", 0.0)) - float(m_old_rb.get("sl_hit_frequency_pct", 0.0)), 1),
        },
        "comparison_delta_vs_fixed_exit": {
            "win_rate_delta_pct": round(float(m_new_c.get("win_rate_pct", 0.0)) - float(m_old_fi.get("win_rate_pct", 0.0)), 1),
            "net_pnl_delta_usd": round(float(m_new_c.get("net_pnl_usd", 0.0)) - float(m_old_fi.get("net_pnl_usd", 0.0)), 2),
            "sl_frequency_delta_pct": round(float(m_new_c.get("sl_hit_frequency_pct", 0.0)) - float(m_old_fi.get("sl_hit_frequency_pct", 0.0)), 1),
        },
        "early_vs_confirmed_delta": {
            "trades_delta": int(m_new_e.get("total_trades", 0)) - int(m_new_c.get("total_trades", 0)),
            "net_pnl_delta_usd": round(float(m_new_e.get("net_pnl_usd", 0.0)) - float(m_new_c.get("net_pnl_usd", 0.0)), 2),
        },
        "paper_only": True,
    }
