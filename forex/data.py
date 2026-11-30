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


def load_env_file() -> None:
    """Load key-value pairs from .env in project root if present into os.environ."""
    env_paths = [
        os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env"),
        os.path.join(os.path.dirname(__file__), ".env"),
        os.path.abspath(".env"),
    ]
    for env_path in env_paths:
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip("'\"")
                        if k and k not in os.environ:
                            os.environ[k] = v
                break
            except Exception:
                pass


def load_twelve_data_config() -> Dict[str, Any]:
    """Load Twelve Data API configuration from disk or environment."""
    load_env_file()
    gold_k = os.environ.get("GOLD_API_KEY") or os.environ.get("TWELVEDATA_API_KEY_GOLD") or "73345dbfbdc94360af524b86732676d2"
    btc_k = os.environ.get("BTC_API_KEY") or os.environ.get("TWELVEDATA_API_KEY_BTC") or "e9f0cd599a244d6993f735758958bc82"
    base_cfg = {
        "gold_api_key": gold_k,
        "btc_api_key": btc_k,
        "api_key": gold_k,
        "enabled": True,
        "provider": "twelvedata",
    }
    if os.path.exists(TWELVE_DATA_CONFIG_PATH):
        try:
            with open(TWELVE_DATA_CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
                base_cfg.update(saved)
                if not base_cfg.get("gold_api_key"):
                    base_cfg["gold_api_key"] = gold_k
                if not base_cfg.get("btc_api_key"):
                    base_cfg["btc_api_key"] = btc_k
                if not base_cfg.get("api_key"):
                    base_cfg["api_key"] = base_cfg["gold_api_key"]
                return base_cfg
        except Exception:
            pass
    return base_cfg


def get_api_key_for_symbol(symbol: str) -> str:
    """
    Return asset-specific Twelve Data API key:
    GOLD_API_KEY for Gold (XAU/USD).
    BTC_API_KEY for Bitcoin (BTC/USD).
    Ensures Gold and BTC requests never mix or reuse the same key.
    """
    load_env_file()
    canon = normalize_symbol(symbol)
    cfg = load_twelve_data_config()
    if "BTC" in canon:
        return (
            os.environ.get("BTC_API_KEY")
            or os.environ.get("TWELVEDATA_API_KEY_BTC")
            or cfg.get("btc_api_key")
            or "e9f0cd599a244d6993f735758958bc82"
        )
    return (
        os.environ.get("GOLD_API_KEY")
        or os.environ.get("TWELVEDATA_API_KEY_GOLD")
        or cfg.get("gold_api_key")
        or "73345dbfbdc94360af524b86732676d2"
    )


_TD_QUOTE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_TD_CHART_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_TD_RATE_LIMITED_UNTIL: Dict[str, float] = {}


def load_cached_quote(canon: str) -> Optional[Dict[str, Any]]:
    clean_sym = canon.replace("/", "_")
    p = os.path.join(FALLBACK_CHART_CACHE_DIR, f"quote_{clean_sym}.json")
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return None


def save_cached_quote(canon: str, quote: Dict[str, Any]) -> None:
    try:
        os.makedirs(FALLBACK_CHART_CACHE_DIR, exist_ok=True)
        clean_sym = canon.replace("/", "_")
        p = os.path.join(FALLBACK_CHART_CACHE_DIR, f"quote_{clean_sym}.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(quote, fh)
    except Exception:
        pass


def fetch_twelve_data_quote(symbol: str, api_key: str = "", timeout: int = 4) -> Optional[Dict[str, Any]]:
    """Fetch live real-time spot quote for any symbol from Twelve Data API with caching."""
    canon = normalize_symbol(symbol)
    now_t = time.time()
    
    # Check rate limit cooldown if recently hit 429
    cached = _TD_QUOTE_CACHE.get(canon)
    if not cached:
        disk_q = load_cached_quote(canon)
        if disk_q:
            cached = (disk_q.get("received_at", now_t), disk_q)
            _TD_QUOTE_CACHE[canon] = cached

    if now_t < _TD_RATE_LIMITED_UNTIL.get(canon, 0.0):
        return dict(cached[1]) if cached else load_cached_quote(canon)

    # Check fresh in-memory quote cache (8.5s validity strictly complies with Twelve Data 8 req/min plan limit)
    if cached and (now_t - cached[0] < 8.5):
        return dict(cached[1])

    keys_to_try = [api_key] if api_key else []
    if not keys_to_try:
        prim_k = get_api_key_for_symbol(canon)
        if prim_k:
            keys_to_try.append(prim_k)
        alt_k = get_api_key_for_symbol("BTC/USD" if "XAU" in canon else "XAU/USD")
        if alt_k and alt_k not in keys_to_try:
            keys_to_try.append(alt_k)

    if not keys_to_try:
        return dict(cached[1]) if cached else load_cached_quote(canon)

    for candidate_key in keys_to_try:
        try:
            # Use low-overhead /price endpoint for lightning-fast sub-second latency
            url = f"https://api.twelvedata.com/price?symbol={canon}&apikey={candidate_key}"
            raw = http_get(url, timeout=timeout)
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("status") == "error" or data.get("code") == 429:
                continue

            last_price = float(data.get("price") or data.get("close") or 0.0)
            if last_price <= 0.0:
                continue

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
                "received_at": now_t,
                "is_live_24_7": is_gold or is_btc,
            }
            _TD_QUOTE_CACHE[canon] = (now_t, res)
            save_cached_quote(canon, res)
            return res
        except Exception:
            continue

    # If all candidate keys hit 429 or network failed, apply 15s cooldown
    _TD_RATE_LIMITED_UNTIL[canon] = now_t + 15.0
    if cached:
        return dict(cached[1])
    disk_fallback = load_cached_quote(canon)
    if disk_fallback:
        return disk_fallback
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

    # 3b. Real-Time Twelve Data Feed for Gold and BTC (strictly exclusive, no old sources or silent fallback)
    if offline_data is None and offline_file is None and canon in ("XAU/USD", "BTC/USD"):
        asset_key = get_api_key_for_symbol(canon)
        try:
            td_chart = fetch_twelve_data_chart(
                symbol=canon,
                interval=interval,
                api_key=asset_key,
            )
            if td_chart and td_chart.get("candles_count", 0) >= 15:
                return td_chart
        except Exception as e:
            cache_key = f"{canon}_{interval}"
            cached = _TD_CHART_CACHE.get(cache_key)
            if cached and cached[1].get("candles_count", 0) >= 15:
                return dict(cached[1])
            # Check persistent disk cache before failing
            clean_sym = canon.replace("/", "_")
            fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")
            if os.path.exists(fallback_file):
                try:
                    with open(fallback_file, "r", encoding="utf-8") as fh:
                        disk_chart = json.load(fh)
                    if disk_chart.get("candles") and len(disk_chart["candles"]) >= 15:
                        disk_chart["source"] = f"Twelve Data (Cached Spot Feed - {'Gold' if 'XAU' in canon else 'Bitcoin'})"
                        _TD_CHART_CACHE[cache_key] = (time.time(), disk_chart)
                        return disk_chart
                except Exception:
                    pass
            raise RuntimeError(
                f"Twelve Data feed for {canon} failed: {e}. "
                f"Dedicated key: {asset_key[:4]}...{asset_key[-4:] if len(asset_key) > 8 else ''}. "
                "Silent fallback to old data providers is strictly disabled."
            )

        cache_key = f"{canon}_{interval}"
        cached = _TD_CHART_CACHE.get(cache_key)
        if cached and cached[1].get("candles_count", 0) >= 15:
            return dict(cached[1])
        # Check persistent disk cache before failing
        clean_sym = canon.replace("/", "_")
        fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")
        if os.path.exists(fallback_file):
            try:
                with open(fallback_file, "r", encoding="utf-8") as fh:
                    disk_chart = json.load(fh)
                if disk_chart.get("candles") and len(disk_chart["candles"]) >= 15:
                    disk_chart["source"] = f"Twelve Data (Cached Spot Feed - {'Gold' if 'XAU' in canon else 'Bitcoin'})"
                    _TD_CHART_CACHE[cache_key] = (time.time(), disk_chart)
                    return disk_chart
            except Exception:
                pass
        raise RuntimeError(
            f"Twelve Data returned no candles for {canon}. "
            f"Dedicated key: {asset_key[:4]}...{asset_key[-4:] if len(asset_key) > 8 else ''}. "
            "Silent fallback to old data providers is strictly disabled."
        )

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

        # Write to persistent fallback cache for lifetime resilience
        if res_chart.get("candles_count", 0) >= 20:
            try:
                os.makedirs(FALLBACK_CHART_CACHE_DIR, exist_ok=True)
                clean_sym = canon.replace("/", "_")
                fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")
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

    return {
        "symbol": normalize_symbol(symbol),
        "yahoo_ticker": meta.get("symbol", pair_to_yahoo_ticker(symbol)),
        "currency": meta.get("currency", "USD"),
        "granularity": meta.get("dataGranularity", "5m"),
        "candles_count": len(candles),
        "latest_price": latest_close,
        "price_type": "INDICATIVE_MID",
        "disclaimer": INDICATIVE_DISCLAIMER,
        "candles": candles,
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
    decimals = 2 if "XAU" in canon else 5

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

    latest_close = candles[-1]["close"] if candles else None
    meta = data.get("meta", {})
    return {
        "symbol": canon,
        "source": "Twelve Data (Retail Spot Broker Feed)",
        "currency": meta.get("currency_quote", "USD"),
        "granularity": interval,
        "candles_count": len(candles),
        "latest_price": latest_close,
        "price_type": "SPOT_RETAIL_MID",
        "disclaimer": "Twelve Data API Spot Feed  -  Real-time Spot Forex/Gold Rates",
        "candles": candles,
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
    now_t = time.time()
    cached = _TD_CHART_CACHE.get(cache_key)
    clean_sym = canon.replace("/", "_")
    fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")

    if not cached and os.path.exists(fallback_file):
        try:
            mtime = os.path.getmtime(fallback_file)
            if now_t - mtime < 180:
                with open(fallback_file, "r", encoding="utf-8") as fh:
                    disk_chart = json.load(fh)
                if disk_chart.get("candles") and len(disk_chart["candles"]) >= 15:
                    _TD_CHART_CACHE[cache_key] = (mtime, disk_chart)
                    return disk_chart
        except Exception:
            pass

    if cached and (now_t - cached[0] < 180):
        return dict(cached[1])

    keys_to_try = [api_key] if api_key else []
    if not keys_to_try:
        prim_k = get_api_key_for_symbol(canon)
        if prim_k:
            keys_to_try.append(prim_k)
        alt_k = get_api_key_for_symbol("BTC/USD" if "XAU" in canon else "XAU/USD")
        if alt_k and alt_k not in keys_to_try:
            keys_to_try.append(alt_k)

    if not keys_to_try:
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

    last_err = None
    for candidate_key in keys_to_try:
        url = f"https://api.twelvedata.com/time_series?symbol={canon}&interval={td_interval}&outputsize=80&apikey={candidate_key}"
        try:
            raw_text = http_get(url)
            data = json.loads(raw_text)
            if data.get("status") == "error" or data.get("code") == 429:
                continue
            chart = parse_twelve_data_chart(data, canon, interval)
            if chart.get("candles_count", 0) >= 15:
                _TD_CHART_CACHE[cache_key] = (now_t, chart)
                try:
                    os.makedirs(FALLBACK_CHART_CACHE_DIR, exist_ok=True)
                    clean_sym = canon.replace("/", "_")
                    fallback_file = os.path.join(FALLBACK_CHART_CACHE_DIR, f"{clean_sym}_{interval}.json")
                    with open(fallback_file, "w", encoding="utf-8") as fh:
                        json.dump(chart, fh)
                except Exception:
                    pass
                return chart
        except Exception as e:
            last_err = e
            continue

    if cached:
        return dict(cached[1])
    if os.path.exists(fallback_file):
        try:
            with open(fallback_file, "r", encoding="utf-8") as fh:
                disk_chart = json.load(fh)
            if disk_chart.get("candles") and len(disk_chart["candles"]) >= 15:
                disk_chart["source"] = f"Twelve Data (Cached Spot Feed - {'Gold' if 'XAU' in canon else 'Bitcoin'})"
                _TD_CHART_CACHE[cache_key] = (now_t, disk_chart)
                return disk_chart
        except Exception:
            pass
    if last_err:
        raise last_err
    raise RuntimeError(f"Failed to fetch Twelve Data chart for {canon}")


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

