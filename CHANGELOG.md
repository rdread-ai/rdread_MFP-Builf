# Changelog

All notable changes to **MFP Rule Guard** are documented in this file.

## [0.1.0] - 2026-12-25

### Added
- Real-time WebSocket risk monitor combining `account-stream` (balances, positions, orders, risk floors, lockouts) and `api-stream` `books` (live mid-prices & spreads) with **zero REST polling** in the watch loop.
- Pure, decimal-safe live equity and DLL / Max-DD headroom calculator (`equity.py`).
- Funded-account economic calendar & ±2 minute high-impact news window guard (`news_guard.py`) using `GET /v1/economic-calendar`.
- Optional, opt-in auto-protect engine (`--auto-protect`, off by default) supporting `--dry-run`, cancel-all working orders, reduce-only market position closes with live `expected_price` and UUID4 `Idempotency-Key`, and optional Trader Lockout (`POST /v1/trader-lockout`).
- Discord and Telegram webhook alerter with cooldown deduplication (`alerts.py`).
- Terminal CLI (`mfp-rule-guard check | watch | news`) with Rich live dashboard.
- Full `pytest` unit test suite and live sandbox verification.
