# Current State

- **Current Milestone**: Milestone 8 - Master Trading Engine Upgrade (Dual Trend/Reversal Strategies, Instrument Profiles, Non-Clamped Structural SL, Smart Exit, BUY/SELL Rejection Diagnostics, Old-vs-New Walk-Forward Backtest)
- **Status**: Complete through Phases 1-7 across `forex/profiles.py`, `forex/fibonacci.py`, `forex/divergence.py`, `forex/liquidity.py`, `forex/exit.py`, `forex/mtf.py`, `forex/confluence.py`, `forex/signals.py`, `forex/observe.py`, `forex/backtest.py`, `forex/dashboard.py`, `index.html`, `public/index.html`, and `forex/tests/test_master_upgrade.py`.
- **Verification**: Full test suite (`unittest discover -s forex/tests`) + Phase 6 Old-vs-New chronological walk-forward comparison across `BTC/USD`, `EUR/USD`, `GBP/USD`, `USD/JPY`, `XAU/USD` completed with byte-identical triple HTML parity and `node --check` passing (`0` em dashes).
- **Preserved Core Systems**: Existing UI layout/theme/charts preserved; Twelve Data real-time integration, Supabase sync, Indian Voice & Mobile Alerts, Risk Settings, and strict paper-only observation mode (`paper_mode=True`) preserved.
