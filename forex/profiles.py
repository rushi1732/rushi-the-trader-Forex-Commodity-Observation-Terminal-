"""Instrument-Specific Optimization Profiles & Configuration Engine.

Provides market-calibrated thresholds for volatility, spreads, stop-loss bounds,
liquidity sweep tolerances, scoring weights, and session rules across:
- XAUUSD (Gold Spot / Metals)
- MAJOR_FOREX (EUR/USD, GBP/USD, USD/JPY, USD/CHF, USD/CAD, AUD/USD, NZD/USD)
- MINOR_FOREX (Cross pairs & minor currency pairs)
- BTCUSD (Bitcoin)
- CRYPTO_OTHER (ETH/USD and other crypto assets)

Supports optional overrides from forex/config.json without hardcoding Gold parameters
into general Forex or crypto logic. Standard library only, Python 3.8+ compatible.
"""

import json
import os
from typing import Dict, Any, Optional
from .pairs import normalize_symbol, get_pair_info


MAJOR_FOREX_SET = {
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "USD/CHF",
    "USD/CAD",
    "AUD/USD",
    "NZD/USD",
}


DEFAULT_DUAL_ENGINE_WEIGHTS: Dict[str, float] = {
    "market_structure": 20.0,
    "trend_mtf": 20.0,
    "momentum": 15.0,
    "liquidity_ict_smc": 15.0,
    "entry_confirmation": 15.0,
    "volatility_regime": 10.0,
    "volume_confirmation": 5.0,
}


_BASE_PROFILES: Dict[str, Dict[str, Any]] = {
    "XAUUSD": {
        "profile_name": "XAUUSD",
        "asset_class": "metal",
        "max_spread_pips": 4.5,
        "min_atr_pips": 5.0,
        "asian_active_min_atr_pips": 10.0,
        "deadzone_expansion_atr_pips": 55.0,
        "deadzone_hours_utc": [0, 1, 2],
        "prime_hours_utc": [7, 21],
        "asian_active_hours_utc": [3, 7],
        "min_sl_pips": 40.0,
        "max_structural_sl_pips": 180.0,
        "extreme_sl_reject_mult": 1.35,
        "sl_atr_buffer_mult": 0.85,
        "range_compression_atr_mult": 2.4,
        "eq_tolerance_pips": 4.0,
        "min_sweep_pips": 2.0,
        "ob_prox_atr_mult": 0.65,
        "bos_retest_atr_mult": 0.85,
        "max_ema20_extension_atr": 2.8,
        "valid_setup_threshold": 58.0,
        "high_quality_threshold": 74.0,
        "early_entry_threshold": 64.0,
        "be_trigger_r": 1.15,
        "tp1_rr": 2.0,
        "tp2_rr": 3.5,
        "tp3_rr": 4.5,
        "price_precision": 2,
    },
    "MAJOR_FOREX": {
        "profile_name": "MAJOR_FOREX",
        "asset_class": "major_forex",
        "max_spread_pips": 3.2,
        "min_atr_pips": 1.4,
        "asian_active_min_atr_pips": 2.0,
        "deadzone_expansion_atr_pips": 5.0,
        "deadzone_hours_utc": [22, 23],
        "prime_hours_utc": [6, 20],
        "asian_active_hours_utc": [0, 6],
        "min_sl_pips": 8.0,
        "min_sl_pips_jpy": 10.0,
        "max_structural_sl_pips": 42.0,
        "max_structural_sl_pips_jpy": 55.0,
        "extreme_sl_reject_mult": 1.35,
        "sl_atr_buffer_mult": 0.75,
        "range_compression_atr_mult": 2.2,
        "eq_tolerance_pips": 2.5,
        "min_sweep_pips": 1.2,
        "ob_prox_atr_mult": 0.65,
        "bos_retest_atr_mult": 0.85,
        "max_ema20_extension_atr": 2.6,
        "valid_setup_threshold": 56.0,
        "high_quality_threshold": 72.0,
        "early_entry_threshold": 62.0,
        "be_trigger_r": 1.15,
        "tp1_rr": 2.0,
        "tp2_rr": 3.5,
        "tp3_rr": 4.5,
        "price_precision": 5,
        "price_precision_jpy": 3,
    },
    "MINOR_FOREX": {
        "profile_name": "MINOR_FOREX",
        "asset_class": "minor_forex",
        "max_spread_pips": 4.8,
        "min_atr_pips": 2.0,
        "asian_active_min_atr_pips": 2.5,
        "deadzone_expansion_atr_pips": 7.5,
        "deadzone_hours_utc": [22, 23],
        "prime_hours_utc": [6, 20],
        "asian_active_hours_utc": [0, 6],
        "min_sl_pips": 10.0,
        "min_sl_pips_jpy": 14.0,
        "max_structural_sl_pips": 55.0,
        "max_structural_sl_pips_jpy": 70.0,
        "extreme_sl_reject_mult": 1.35,
        "sl_atr_buffer_mult": 0.85,
        "range_compression_atr_mult": 2.4,
        "eq_tolerance_pips": 3.5,
        "min_sweep_pips": 1.5,
        "ob_prox_atr_mult": 0.70,
        "bos_retest_atr_mult": 0.90,
        "max_ema20_extension_atr": 2.6,
        "valid_setup_threshold": 58.0,
        "high_quality_threshold": 74.0,
        "early_entry_threshold": 64.0,
        "be_trigger_r": 1.15,
        "tp1_rr": 2.0,
        "tp2_rr": 3.5,
        "tp3_rr": 4.5,
        "price_precision": 5,
        "price_precision_jpy": 3,
    },
    "BTCUSD": {
        "profile_name": "BTCUSD",
        "asset_class": "crypto_btc",
        "max_spread_pips": 50.0,
        "min_atr_pips": 25.0,
        "asian_active_min_atr_pips": 25.0,
        "deadzone_expansion_atr_pips": 60.0,
        "deadzone_hours_utc": [],
        "prime_hours_utc": [0, 24],
        "asian_active_hours_utc": [0, 24],
        "min_sl_pips": 150.0,
        "min_sl_pips_high_tier": 650.0,
        "max_structural_sl_pips": 1400.0,
        "extreme_sl_reject_mult": 1.40,
        "sl_atr_buffer_mult": 1.10,
        "range_compression_atr_mult": 2.3,
        "eq_tolerance_pips": 40.0,
        "min_sweep_pips": 25.0,
        "ob_prox_atr_mult": 0.75,
        "bos_retest_atr_mult": 0.95,
        "max_ema20_extension_atr": 2.9,
        "valid_setup_threshold": 56.0,
        "high_quality_threshold": 72.0,
        "early_entry_threshold": 62.0,
        "be_trigger_r": 1.15,
        "tp1_rr": 2.0,
        "tp2_rr": 3.5,
        "tp3_rr": 4.5,
        "price_precision": 2,
    },
    "CRYPTO_OTHER": {
        "profile_name": "CRYPTO_OTHER",
        "asset_class": "crypto",
        "max_spread_pips": 15.0,
        "min_atr_pips": 4.0,
        "asian_active_min_atr_pips": 4.0,
        "deadzone_expansion_atr_pips": 12.0,
        "deadzone_hours_utc": [],
        "prime_hours_utc": [0, 24],
        "asian_active_hours_utc": [0, 24],
        "min_sl_pips": 15.0,
        "max_structural_sl_pips": 220.0,
        "extreme_sl_reject_mult": 1.40,
        "sl_atr_buffer_mult": 1.0,
        "range_compression_atr_mult": 2.3,
        "eq_tolerance_pips": 8.0,
        "min_sweep_pips": 3.0,
        "ob_prox_atr_mult": 0.70,
        "bos_retest_atr_mult": 0.90,
        "max_ema20_extension_atr": 2.8,
        "valid_setup_threshold": 58.0,
        "high_quality_threshold": 74.0,
        "early_entry_threshold": 64.0,
        "be_trigger_r": 1.15,
        "tp1_rr": 2.0,
        "tp2_rr": 3.5,
        "tp3_rr": 4.5,
        "price_precision": 2,
    },
}


def _load_config_overrides() -> Dict[str, Any]:
    cfg_path = os.path.join(os.path.dirname(__file__), "config.json")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return {}


def classify_instrument_profile(symbol: str) -> str:
    """Map any symbol to its canonical optimization profile key."""
    canon = normalize_symbol(symbol)
    if "XAU" in canon:
        return "XAUUSD"
    if "BTC" in canon:
        return "BTCUSD"
    info = get_pair_info(canon)
    asset_type = str(info.get("asset_type", "")).lower()
    if "crypto" in asset_type or canon in ("ETH/USD", "SOL/USD", "XRP/USD"):
        return "CRYPTO_OTHER"
    if canon in MAJOR_FOREX_SET:
        return "MAJOR_FOREX"
    return "MINOR_FOREX"


def get_instrument_profile(
    symbol: str,
    current_price: Optional[float] = None,
    atr_price: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Build the complete configurable optimization profile for the requested symbol.
    Scales dynamic precision and BTC price-tier SL floors automatically.
    """
    canon = normalize_symbol(symbol)
    info = get_pair_info(canon)
    profile_key = classify_instrument_profile(canon)
    prof = dict(_BASE_PROFILES[profile_key])

    cfg = _load_config_overrides()
    user_profiles = cfg.get("instrument_profiles") or {}
    if profile_key in user_profiles and isinstance(user_profiles[profile_key], dict):
        prof.update(user_profiles[profile_key])
    if canon in user_profiles and isinstance(user_profiles[canon], dict):
        prof.update(user_profiles[canon])

    is_jpy = "JPY" in canon or info.get("quote") == "JPY"
    pip_size = float(info["pip_size"])
    base_decimals = int(info["decimals"])

    # Use pipette precision for non-JPY / JPY FX while preserving compatibility
    signal_decimals = (
        int(prof.get("price_precision_jpy", 3))
        if is_jpy and profile_key in ("MAJOR_FOREX", "MINOR_FOREX")
        else int(prof.get("price_precision", base_decimals))
    )
    if profile_key in ("XAUUSD", "BTCUSD", "CRYPTO_OTHER"):
        signal_decimals = base_decimals

    eff_min_sl_pips = float(prof.get("min_sl_pips", 10.0))
    eff_max_sl_pips = float(prof.get("max_structural_sl_pips", 50.0))

    if is_jpy and profile_key in ("MAJOR_FOREX", "MINOR_FOREX"):
        eff_min_sl_pips = float(prof.get("min_sl_pips_jpy", eff_min_sl_pips))
        eff_max_sl_pips = float(prof.get("max_structural_sl_pips_jpy", eff_max_sl_pips))

    px = float(current_price or 0.0)
    atr_pips_est = (float(atr_price) / pip_size) if (atr_price and pip_size > 0) else 0.0

    if profile_key == "BTCUSD":
        if px >= 65000.0:
            eff_min_sl_pips = max(float(prof.get("min_sl_pips_high_tier", 650.0)), (px * 0.0085) / pip_size)
            eff_max_sl_pips = max(eff_min_sl_pips * 2.1, atr_pips_est * 7.5 if atr_pips_est > 0 else 1600.0)
        elif px > 0:
            tier_min = max(150.0, px * 0.0055, atr_pips_est * 2.2)
            eff_min_sl_pips = round(tier_min, 1)
            eff_max_sl_pips = round(max(tier_min * 2.2, atr_pips_est * 7.0, 900.0), 1)
    elif profile_key == "CRYPTO_OTHER" and px > 0:
        eff_min_sl_pips = round(max(10.0, (px * 0.005) / pip_size, atr_pips_est * 2.0), 1)
        eff_max_sl_pips = round(max(eff_min_sl_pips * 2.4, (px * 0.018) / pip_size), 1)

    prof["symbol"] = canon
    prof["pip_size"] = pip_size
    prof["decimals"] = base_decimals
    prof["signal_decimals"] = signal_decimals
    prof["is_jpy"] = is_jpy
    prof["effective_min_sl_pips"] = round(eff_min_sl_pips, 2)
    prof["effective_max_sl_pips"] = round(eff_max_sl_pips, 2)
    prof["default_spread"] = float(info.get("default_spread", 1.5))
    return prof
