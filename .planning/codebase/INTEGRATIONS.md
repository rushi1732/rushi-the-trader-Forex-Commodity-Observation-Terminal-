---
last_mapped_commit: 4034834f86f2d6cc8a6d98ceb10b64e09ce2a387
last_mapped_at: 2026-11-03
---
# Integrations

## External Market Feeds

1. **Twelve Data REST API**:
   - URL: `https://api.twelvedata.com/quote` & `https://api.twelvedata.com/time_series`
   - Config file: `forex/twelvedata_config.json` and `.env`
   - Supplies real-time tick and candlestick data for Gold (XAU/USD) and Bitcoin (BTC/USD).
   - Dedicated separate keys: `GOLD_API_KEY` for Gold, `BTC_API_KEY` for Bitcoin.
   - All old fallback sources (Binance, Yahoo, Finnhub, Alpha Vantage, EODHD) are completely removed.

## Local Services

- Embedded HTTP web dashboard running on `http://127.0.0.1:8765/`.
