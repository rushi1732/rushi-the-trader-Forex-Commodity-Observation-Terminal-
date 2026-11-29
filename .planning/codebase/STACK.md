---
last_mapped_commit: 4034834f86f2d6cc8a6d98ceb10b64e09ce2a387
last_mapped_at: 2026-11-03
---
# Technology Stack

## Runtime & Core Engine

- **Runtime**: Python 3.8+ (currently running on Python 3.12.14 via `C:\Program Files\LibreOffice\program\python.exe`)
- **Philosophy**: Standard library only where possible (`http.server`, `urllib.request`, `json`, `datetime`, `threading`, `math`)
- **Zero Heavy Dependencies**: Operates without external heavy frameworks (no Flask/Django, no Pandas required for base runtime).

## Web & Dashboard

- **Server**: Native Python `ThreadingHTTPServer` (`forex/dashboard.py`) on port 8765
- **Frontend**: Vanilla JavaScript (ES6+), Modern Responsive CSS, HTML5 Canvas charting and embedded charting UI
- **Live Streaming**: Server-Sent Events (SSE) / Polling endpoints (`/api/tick`, `/api/observe`, `/api/chart`)

## Data Providers & Market Feeds

- **Twelve Data API**: Direct retail spot Gold (`XAU/USD`) with `GOLD_API_KEY` and Bitcoin (`BTC/USD`) with `BTC_API_KEY`. All old fallback providers (Binance, Yahoo, Finnhub, Alpha Vantage, EODHD) are completely removed.
- **SEC EDGAR & House Clerk APIs**: Public data scrapers for US equities/options in `trader-*` skills

## Architecture

- Modular Python packages: `forex` (FX & Gold Paper Observation Engine) and `trader-*` (Day Trading Skill CLI tools)
