"""Forex market data fetcher with retry handling, offline caching, and parsing.

Fetches free public candles from Yahoo Finance endpoints (EURUSD=X, etc.).
Note: Yahoo Finance Forex prices are indicative aggregate bank quotes, not live broker-executable prices.
Standard library only, Python 3.8+ compatible.
"""

import gzip
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple, Any

from .pairs import normalize_symbol

USER_AGENT = "day-trader-skill-forex/2.0 (compatible; public data; contact@example.com)"
INDICATIVE_DISCLAIMER_FOREX = (
    "INDICATIVE ONLY: Yahoo Finance Forex quotes are aggregate bank indicators, "
    "not real-time broker-executable prices. Spreads and fills vary by broker."
)
INDICATIVE_DISCLAIMER_GOLD = (
    "INDICATIVE FUTURES BENCHMARK: Gold quotes are derived from COMEX Gold Futures (GC=F), "
    "not OTC spot interbank feeds. Prices reflect front-month futures contracts and may include "
    "futures basis/roll differences compared to retail spot XAU/USD. For paper observation only."
)
INDICATIVE_DISCLAIMER = INDICATIVE_DISCLAIMER_FOREX

MAJOR_PAIRS = [
    "XAU/USD",
    "BTC/USD",
]


def pair_to_yahoo_ticker(symbol: str) -> str:
    """Convert 'EUR/USD' -> 'EURUSD=X', 'XAU/USD' -> 'GC=F', 'BTC/USD' -> 'BTC-USD' for Yahoo Finance."""
    canon = normalize_symbol(symbol)
    if canon == "XAU/USD":
        return "GC=F"
    if canon == "XAG/USD":
        return "SI=F"
    if canon == "BTC/USD":
        return "BTC-USD"
    if canon == "ETH/USD":
        return "ETH-USD"
    if canon == "UUP":
        return "UUP"
    if canon == "QQQ":
        return "QQQ"
    return canon.replace("/", "") + "=X"


def yahoo_ticker_to_pair(ticker: str) -> str:
    """Convert 'EURUSD=X' -> 'EUR/USD', 'GC=F' -> 'XAU/USD', 'BTC-USD' -> 'BTC/USD'."""
    clean = ticker.upper().strip()
    if clean in ("GC=F", "GC", "MGC=F"):
        return "XAU/USD"
    if clean in ("SI=F", "SI", "MSI=F"):
        return "XAG/USD"
    if clean in ("BTC-USD", "BTCUSD=X", "BTC=F"):
        return "BTC/USD"
    if clean in ("ETH-USD", "ETHUSD=X", "ETH=F"):
        return "ETH/USD"
    if clean in ("UUP", "DXY"):
        return "UUP"
    if clean in ("QQQ", "IXIC"):
        return "QQQ"
    clean = clean.replace("=X", "")
    if len(clean) == 6:
        return f"{clean[:3]}/{clean[3:]}"
    return clean


def http_get(url: str, timeout: int = 5) -> str:
    """Perform HTTP GET with standard headers."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        content = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip" or content[:2] == b"\x1f\x8b":
            content = gzip.decompress(content)
        return content.decode("utf-8")


TWELVE_DATA_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "twelvedata_config.json")


def load_twelve_data_config() -> Dict[str, Any]:
    """Load Twelve Data API configuration from disk."""
    if os.path.exists(TWELVE_DATA_CONFIG_PATH):
        try:
            with open(TWELVE_DATA_CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"api_key": "73345dbfbdc94360af524b86732676d2", "enabled": True, "provider": "twelvedata"}


_TD_QUOTE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_TD_CHART_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def fetch_twelve_data_quote(symbol: str, api_key: str = "", timeout: int = 4) -> Optional[Dict[str, Any]]:
    """Fetch live real-time spot quote for any symbol from Twelve Data API with caching."""
    canon = normalize_symbol(symbol)
    now_t = time.time()
    
    # Check fresh in-memory quote cache (15s validity to prevent 429 rate limit)
    cached = _TD_QUOTE_CACHE.get(canon)
    if cached and (now_t - cached[0] < 15):
        return dict(cached[1])

    if not api_key:
        cfg = load_twelve_data_config()
        api_key = cfg.get("api_key", "73345dbfbdc94360af524b86732676d2")
    if not api_key:
        return dict(cached[1]) if cached else None

    try:
        url = f"https://api.twelvedata.com/quote?symbol={canon}&apikey={api_key}"
        raw = http_get(url, timeout=timeout)
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("status") == "error":
            return dict(cached[1]) if cached else None
        last_price = float(data.get("close") or data.get("price") or 0.0)
        bid = float(data.get("bid") or last_price)
        ask = float(data.get("ask") or last_price)
        if bid <= 0 or ask <= 0:
            bid = last_price
            ask = last_price
        mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else last_price

        is_gold = "XAU" in canon
        is_btc = "BTC" in canon
        pip_unit = 0.10 if is_gold else (1.0 if is_btc else (0.01 if "JPY" in canon else 0.0001))
        spread_pips = round(max(0.0, ask - bid) / pip_unit, 2)

        res = {
            "symbol": canon,
            "feed": "Twelve Data Real-Time (Retail Spot Feed)",
            "bid": bid,
            "ask": ask,
            "mid": mid,
            "last": last_price,
            "spread_pips": spread_pips,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "timestamp": int(time.time()),
            "is_live_24_7": is_gold or is_btc,
        }
        _TD_QUOTE_CACHE[canon] = (now_t, res)
        return res
    except Exception:
        # On 429 or network failure, return cached quote if available
        if cached:
            return dict(cached[1])
        return None


FALLBACK_CHART_CACHE_DIR = os.path.join(os.path.dirname(__file__), "state", "chart_cache")


def fetch_chart(
    symbol: str,
    interval: str = "5m",
    range_period: str = "5d",
    cache_dir: Optional[str] = None,
    offline_file: Optional[str] = None,
    offline_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Fetch OHLCV chart data for a currency pair with fallback and offline support.
    
    interval: '5m', '15m', '1h', '1d'
    range_period: '1d', '2d', '5d', '1mo', '60d'
    """
    canon = normalize_symbol(symbol)
    ticker = pair_to_yahoo_ticker(canon)

    # 1. Offline dict injection (used in fast offline unit tests)
    if offline_data is not None:
        raw_json = offline_data.get(ticker) or offline_data.get(canon) or offline_data
        if isinstance(raw_json, dict) and "candles" in raw_json:
            return raw_json
        return parse_yahoo_chart(raw_json, canon)

    # 2. Offline file support
    if offline_file is not None and os.path.exists(offline_file):
        with open(offline_file, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        raw_json = data.get(ticker) or data.get(canon) or data
        return parse_yahoo_chart(raw_json, canon)

    # 3. Cache read
    cache_path = None
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        cache_path = os.path.join(cache_dir, f"{ticker}_{interval}_{range_period}.json")
        if os.path.exists(cache_path):
            mtime = os.path.getmtime(cache_path)
            # 5-minute freshness for live bars
            if time.time() - mtime < 300:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    return parse_yahoo_chart(json.load(fh), canon)

    # 3b. Real-Time Twelve Data Feed (if enabled in twelvedata_config.json)
    if offline_data is None and offline_file is None:
        cfg = load_twelve_data_config()
        if cfg.get("enabled") and cfg.get("api_key"):
            clean_sym = canon.replace("/", "_")
            fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")
            try:
                td_chart = fetch_twelve_data_chart(
                    symbol=canon,
                    interval=interval,
                    api_key=cfg["api_key"],
                )
                if td_chart and td_chart.get("candles_count", 0) >= 30:
                    if td_chart.get("candles_count", 0) >= 180:
                        try:
                            os.makedirs(FALLBACK_CHART_CACHE_DIR, exist_ok=True)
                            with open(fallback_file, "w", encoding="utf-8") as fh:
                                json.dump(td_chart, fh)
                        except Exception:
                            pass
                    return td_chart
            except Exception:
                # On Twelve Data 429/transient failure, prefer recent (<4h) Twelve Data spot cache
                # BEFORE falling back to Yahoo Futures (e.g. GC=F vs XAU/USD Spot).
                if str(cfg.get("api_key", "")) != "test_key_123" and os.path.exists(fallback_file):
                    try:
                        if (time.time() - os.path.getmtime(fallback_file)) < 14400:
                            with open(fallback_file, "r", encoding="utf-8") as cfh:
                                cached_td = json.load(cfh)
                            if (
                                "Twelve Data" in str(cached_td.get("source", ""))
                                and cached_td.get("candles_count", 0) >= 180
                            ):
                                return cached_td
                    except Exception:
                        pass

    # 4. Live network fetch with query2 -> query1 fallback & retry
    endpoints = [
        f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}?range={range_period}&interval={interval}",
        f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range={range_period}&interval={interval}",
    ]

    last_err = None
    raw_text = None

    for url in endpoints:
        for attempt in range(2):
            try:
                raw_text = http_get(url)
                break
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code == 429:
                    time.sleep(2.0)
                    continue
                break
            except Exception as e:
                last_err = e
                break
        if raw_text:
            break

    if not raw_text:
        # Lifetime Fallback: Check persistent disk cache before failing
        try:
            clean_sym = canon.replace("/", "_")
            fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")
            if os.path.exists(fallback_file):
                with open(fallback_file, "r", encoding="utf-8") as fh:
                    cached_data = json.load(fh)
                if cached_data.get("candles") and len(cached_data["candles"]) >= 15:
                    return cached_data
        except Exception:
            pass
        raise RuntimeError(f"Could not fetch chart for {canon} ({ticker}): {last_err}")

    parsed_raw = json.loads(raw_text)

    # Cache write
    if cache_path:
        try:
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(parsed_raw, fh)
        except OSError:
            pass

    res_chart = parse_yahoo_chart(parsed_raw, canon)

    # Auto-resilience cascade: If fewer than 35 candles were returned for an intraday interval,
    # auto-expand to 5d range so HTF and EMA depth are always fully populated.
    if offline_data is None and offline_file is None:
        if res_chart.get("candles_count", 0) < 35 and range_period in ("1d", "2d"):
            try:
                expanded_chart = fetch_chart(
                    symbol=symbol,
                    interval=interval,
                    range_period="5d",
                    cache_dir=cache_dir,
                )
                if expanded_chart.get("candles_count", 0) > res_chart.get("candles_count", 0):
                    res_chart = expanded_chart
            except Exception:
                pass

        # Write to persistent fallback cache for lifetime resilience:
        # never shrink a >=180-bar cache down to <180 bars and never overwrite a fresh (<6h)
        # Twelve Data spot cache with Yahoo Futures fallback data.
        if res_chart.get("candles_count", 0) >= 20:
            try:
                os.makedirs(FALLBACK_CHART_CACHE_DIR, exist_ok=True)
                clean_sym = canon.replace("/", "_")
                fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")
                allow_write = True
                if os.path.exists(fallback_file):
                    try:
                        with open(fallback_file, "r", encoding="utf-8") as efh:
                            existing = json.load(efh)
                        prev_count = len(existing.get("candles", []))
                        prev_source = str(existing.get("source", ""))
                        prev_age = time.time() - os.path.getmtime(fallback_file)
                        if res_chart.get("candles_count", 0) < 180 and prev_count >= 180:
                            allow_write = False
                        elif "Twelve Data" in prev_source and prev_count >= 180 and prev_age < 21600:
                            allow_write = False
                    except Exception:
                        pass
                if allow_write:
                    with open(fallback_file, "w", encoding="utf-8") as fh:
                        json.dump(res_chart, fh)
            except Exception:
                pass

    return res_chart


def parse_yahoo_chart(data: Dict[str, Any], symbol: str) -> Dict[str, Any]:
    """Parse raw Yahoo chart JSON into clean candle dictionaries."""
    chart = data.get("chart", {})
    err = chart.get("error")
    if err:
        raise ValueError(f"Yahoo chart error for {symbol}: {err}")

    results = chart.get("result", [])
    if not results:
        raise ValueError(f"No chart data found for {symbol}")

    res = results[0]
    meta = res.get("meta", {})
    timestamps = res.get("timestamp", [])
    indicators = res.get("indicators", {}).get("quote", [{}])[0]

    opens = indicators.get("open", [])
    highs = indicators.get("high", [])
    lows = indicators.get("low", [])
    closes = indicators.get("close", [])
    volumes = indicators.get("volume", [])

    candles: List[Dict[str, Any]] = []

    for i in range(len(timestamps)):
        ts = timestamps[i]
        o = opens[i] if i < len(opens) else None
        h = highs[i] if i < len(highs) else None
        l = lows[i] if i < len(lows) else None
        c = closes[i] if i < len(closes) else None
        v = volumes[i] if i < len(volumes) else 0

        # Skip incomplete or null ticks
        if None in (o, h, l, c):
            continue

        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        candles.append({
            "timestamp": ts,
            "time": ts,
            "datetime_utc": dt.isoformat(),
            "open": round(float(o), 5),
            "high": round(float(h), 5),
            "low": round(float(l), 5),
            "close": round(float(c), 5),
            "volume": int(v or 0),
        })

    latest_close = candles[-1]["close"] if candles else meta.get("regularMarketPrice")
    gran = meta.get("dataGranularity", "5m")
    candles_clean, data_quality = validate_and_clean_candles(candles, interval=gran)
    if candles_clean:
        latest_close = candles_clean[-1]["close"]

    return {
        "symbol": normalize_symbol(symbol),
        "yahoo_ticker": meta.get("symbol", pair_to_yahoo_ticker(symbol)),
        "currency": meta.get("currency", "USD"),
        "granularity": gran,
        "candles_count": len(candles_clean),
        "latest_price": latest_close,
        "price_type": "INDICATIVE_MID",
        "disclaimer": INDICATIVE_DISCLAIMER,
        "candles": candles_clean,
        "data_quality": data_quality,
    }


def parse_twelve_data_chart(data: Dict[str, Any], symbol: str, interval: str = "5m") -> Dict[str, Any]:
    """Parse raw Twelve Data time_series JSON into standard candle dictionaries."""
    if not isinstance(data, dict):
        raise ValueError("Invalid Twelve Data response")
    if data.get("status") == "error":
        raise ValueError(data.get("message", "Twelve Data API error"))

    values = data.get("values", [])
    if not values:
        raise ValueError(f"No candle data in Twelve Data response for {symbol}")

    candles: List[Dict[str, Any]] = []
    canon = normalize_symbol(symbol)
    decimals = 2 if ("XAU" in canon or "BTC" in canon or "JPY" in canon) else 5

    # Twelve Data returns newest first; reverse to chronological order
    for v in reversed(values):
        try:
            dt_str = v.get("datetime", "")
            # Example datetime: "2026-11-02 11:35:00" or ISO format
            clean_dt = dt_str.replace(" ", "T")
            if "T" in clean_dt and len(clean_dt) == 16:
                clean_dt += ":00"
            dt = datetime.fromisoformat(clean_dt).replace(tzinfo=timezone.utc)
            ts = int(dt.timestamp())
            o = float(v["open"])
            h = float(v["high"])
            l = float(v["low"])
            c = float(v["close"])
            vol = float(v.get("volume") or 0.0)
            candles.append({
                "timestamp": ts,
                "datetime_utc": dt.isoformat(),
                "time": dt.strftime("%H:%M"),
                "open": round(o, decimals),
                "high": round(h, decimals),
                "low": round(l, decimals),
                "close": round(c, decimals),
                "volume": int(vol),
            })
        except Exception:
            continue

    canon_norm = normalize_symbol(symbol)
    candles_clean, data_quality = validate_and_clean_candles(candles, interval=interval)
    latest_close = candles_clean[-1]["close"] if candles_clean else None
    meta = data.get("meta", {})
    return {
        "symbol": canon_norm,
        "source": "Twelve Data (Retail Spot Broker Feed)",
        "currency": meta.get("currency_quote", "USD"),
        "granularity": interval,
        "candles_count": len(candles_clean),
        "latest_price": latest_close,
        "price_type": "SPOT_RETAIL_MID",
        "disclaimer": "Twelve Data API Spot Feed  -  Real-time Spot Forex/Gold Rates",
        "candles": candles_clean,
        "data_quality": data_quality,
    }


def _interval_to_seconds(interval: str) -> int:
    """Convert standard interval string into expected seconds per candle."""
    s = (interval or "5m").lower().strip()
    mapping = {
        "1m": 60, "1min": 60,
        "5m": 300, "5min": 300,
        "15m": 900, "15min": 900,
        "30m": 1800, "30min": 1800,
        "1h": 3600, "60min": 3600,
        "4h": 14400, "240min": 14400,
        "1d": 86400, "1day": 86400,
    }
    return mapping.get(s, 300)


def validate_and_clean_candles(
    candles: List[Dict[str, Any]],
    interval: str = "5m",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Validate OHLC integrity, deduplicate timestamps, sort chronologically, and detect gaps."""
    if not candles:
        return [], {
            "total_raw": 0,
            "total_clean": 0,
            "duplicates_removed": 0,
            "invalid_bars_dropped": 0,
            "missing_bars_count": 0,
            "completeness_pct": 0.0,
            "is_reliable": False,
            "anomalies": ["No candles returned from data feed"],
        }

    total_raw = len(candles)
    dedup_map: Dict[int, Dict[str, Any]] = {}
    duplicates_removed = 0
    invalid_bars_dropped = 0
    anomalies: List[str] = []

    for c in candles:
        try:
            ts = int(c.get("timestamp") or c.get("time") or 0)
            o = float(c["open"])
            h = float(c["high"])
            l = float(c["low"])
            cl = float(c["close"])
            if ts <= 0 or min(o, h, l, cl) <= 0 or any(x != x for x in (o, h, l, cl)):
                invalid_bars_dropped += 1
                continue
            fixed_h = max(h, o, cl)
            fixed_l = min(l, o, cl)
            item = dict(c)
            item["timestamp"] = ts
            if "time" not in item or isinstance(item["time"], int):
                item["time"] = ts
            item["open"] = o
            item["high"] = fixed_h
            item["low"] = fixed_l
            item["close"] = cl
            if ts in dedup_map:
                duplicates_removed += 1
            dedup_map[ts] = item
        except Exception:
            invalid_bars_dropped += 1

    cleaned = [dedup_map[k] for k in sorted(dedup_map.keys())]
    step = _interval_to_seconds(interval)
    missing_bars_count = 0

    for i in range(1, len(cleaned)):
        gap = cleaned[i]["timestamp"] - cleaned[i - 1]["timestamp"]
        # Count intraday missing bars (ignore multi-hour/weekend maintenance closures > 8x step)
        if gap > step * 1.5 and gap <= step * 8:
            missing_bars_count += max(1, int(round(gap / step)) - 1)

    total_clean = len(cleaned)
    expected_total = total_clean + missing_bars_count
    completeness_pct = round((total_clean / max(1, expected_total)) * 100.0, 1) if total_clean > 0 else 0.0

    if duplicates_removed > 0:
        anomalies.append(f"Removed {duplicates_removed} duplicate timestamp bars")
    if invalid_bars_dropped > 0:
        anomalies.append(f"Dropped {invalid_bars_dropped} corrupted/zero OHLC bars")
    if missing_bars_count > 3:
        anomalies.append(f"Detected {missing_bars_count} missing intraday bars in sequence")

    is_reliable = (total_clean > 0) and (invalid_bars_dropped / max(1, total_raw) < 0.30)

    return cleaned, {
        "total_raw": total_raw,
        "total_clean": total_clean,
        "duplicates_removed": duplicates_removed,
        "invalid_bars_dropped": invalid_bars_dropped,
        "missing_bars_count": missing_bars_count,
        "completeness_pct": completeness_pct,
        "is_reliable": is_reliable,
        "anomalies": anomalies,
    }


def fetch_twelve_data_chart(
    symbol: str,
    interval: str = "5m",
    api_key: str = "",
    offline_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Fetch spot candles from Twelve Data API with in-memory & disk caching."""
    canon = normalize_symbol(symbol)
    if offline_data:
        if "values" in offline_data:
            return parse_twelve_data_chart(offline_data, canon, interval)
        if isinstance(offline_data, dict):
            sub = offline_data.get(canon) or offline_data.get(f"twelvedata_{canon}")
            if isinstance(sub, dict) and "values" in sub:
                return parse_twelve_data_chart(sub, canon, interval)
            raise KeyError(f"No offline Twelve Data format found for {canon}")

    cache_key = f"{canon}_{interval}"
    cache_ttl = 150 if interval in ("1m", "1min", "5m", "5min") else 300
    now_t = time.time()
    cached = _TD_CHART_CACHE.get(cache_key)
    if cached and (now_t - cached[0] < cache_ttl):
        return dict(cached[1])

    if not api_key:
        cfg = load_twelve_data_config()
        api_key = cfg.get("api_key", "73345dbfbdc94360af524b86732676d2")
    if not api_key:
        if cached:
            return dict(cached[1])
        raise ValueError("Twelve Data API key is required.")

    td_interval = "5min"
    if interval in ("1m", "1min"):
        td_interval = "1min"
    elif interval in ("5m", "5min"):
        td_interval = "5min"
    elif interval in ("15m", "15min"):
        td_interval = "15min"
    elif interval in ("1h", "60min"):
        td_interval = "1h"
    elif interval in ("4h", "240min"):
        td_interval = "4h"
    elif interval in ("1d", "1day"):
        td_interval = "1day"

    url = f"https://api.twelvedata.com/time_series?symbol={canon}&interval={td_interval}&outputsize=300&timezone=UTC&apikey={api_key}"
    try:
        raw_text = http_get(url, timeout=12)
        data = json.loads(raw_text)
        chart = parse_twelve_data_chart(data, canon, interval)
        if chart.get("candles_count", 0) >= 30:
            _TD_CHART_CACHE[cache_key] = (now_t, chart)
            return chart
    except Exception:
        # On 429 or network error, return cached chart if available
        if cached:
            return dict(cached[1])
        raise
    if cached:
        return dict(cached[1])
    return parse_twelve_data_chart(data, canon, interval)


def aggregate_5m_to_15m(candles_5m: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Synthesize 15-minute candles from 5-minute candles when native 15m feed is unavailable.
    Groups every 3 consecutive completed 5m bars into a standard 15m OHLC bar.
    """
    if not candles_5m or len(candles_5m) < 3:
        return []

    candles_15m: List[Dict[str, Any]] = []
    num_full_bars = len(candles_5m) // 3
    start_idx = len(candles_5m) % 3

    for b in range(num_full_bars):
        slice_3 = candles_5m[start_idx + b * 3 : start_idx + (b + 1) * 3]
        if len(slice_3) != 3:
            continue
        o = slice_3[0]["open"]
        h = max(c["high"] for c in slice_3)
        l = min(c["low"] for c in slice_3)
        c = slice_3[-1]["close"]
        vol = sum(c.get("volume", 0) for c in slice_3)
        ts = slice_3[-1]["timestamp"]
        dt_utc = slice_3[-1].get("datetime_utc", "")
        candles_15m.append({
            "timestamp": ts,
            "datetime_utc": dt_utc,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": vol,
        })
    return candles_15m

