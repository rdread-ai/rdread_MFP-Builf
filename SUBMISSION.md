# MyFundedPerpetuals Builders Submission — MFP Rule Guard

Ready-to-paste application copy for **https://myfundedperpetuals.com/builders**.

---

## Application Form Fields

### Project Name
**MFP Rule Guard**

### What does it do?
MFP Rule Guard is an open-source Python CLI and local risk-monitoring daemon for MyFundedPerpetuals traders. It streams live account balances, positions, working orders, and risk floors from `account-stream` alongside live order-book mid-prices from `api-stream` (`books` channel, `permessage-deflate` enabled) with **zero REST polling** in the monitoring loop. It calculates real-time Decimal unrealized PnL and exact headroom to both the Daily Loss Limit (DLL) and Max Drawdown (DD) floors, tracks upcoming `payout_restricted` high-impact economic calendar windows (±2 min funded rule), dispatches deduplicated Discord/Telegram buffer alerts, and offers an opt-in `--auto-protect` engine (with `--dry-run` support) that cancels working orders, reduces-only market-closes open positions with live `expected_price` and UUID4 `Idempotency-Key`, and can optionally trigger Trader Lockout.

### What problem does it solve?
Challenge and funded accounts fail immediately on any momentary equity touch of the DLL or Max DD floor, and funded-account fills executed within ±2 minutes of high-impact restricted releases risk payout flags. Traders running manual or semi-automated workflows often miss intraday drawdown spikes or upcoming restricted releases, or hit REST rate limits (`120` GET/hr live) by polling. MFP Rule Guard solves both with a zero-polling, local-only WebSocket guard that stays read-only by default and only takes protective action if the trader explicitly opts in.

### Which MyFundedPerpetuals pieces does it use?
- **Account Stream WebSocket** (`wss://account-stream.myfundedperpetuals.com/v1/stream` & `/v1/sandbox/stream`): snapshots, real-time account/position/order/fill updates, `risk_limits`, and `trader_lockout` state.
- **Market Data WebSocket** (`wss://api-stream.myfundedperpetuals.com/v1/market-data`, `books` channel with `permessage-deflate`): live bid/ask/mid prices and spreads for real-time unrealized PnL and `expected_price`.
- **Economic Calendar REST v1** (`GET /v1/economic-calendar`): startup fetch + low-frequency refresh for `payout_restricted` news windows.
- **Accounts & Positions REST v1** (`GET /v1/accounts`, `GET /v1/accounts/{account_id}`, `GET /v1/positions`, `POST /v1/accounts/{account_id}/cancel-all-orders`, `POST /v1/positions/{position_id}/close` with `type: "market"`, `expected_price`, and UUID4 `Idempotency-Key`).
- **Trader Lockout REST v1** (`POST /v1/trader-lockout` with `acknowledged: true`) for optional post-flatten lockout.
- **Rate-Limit & Security Hygiene**: exponential backoff + jitter on `429`/`503`, `202` idempotent slice replay, local env-var keys only (never client-side or logged), read-only safe default.

### Demo & Verification Notes
- **Screenshot attached:** `demo_sandbox.png` (captured directly from a live sandbox run of `MFP_ENV=sandbox mfp-rule-guard watch --duration 10 --auto-protect --dry-run`).
- **Live Sandbox Verification:** Connected simultaneously to `account-stream` sandbox WS (9 frames across 7 sandbox accounts / 5 active) and `api-stream` `books` WS (49 frames, live BTCUSDT mid & 0.02 bps spread) with **0 REST polls** in the monitoring loop, plus live `/v1/economic-calendar` parsing (11 `payout_restricted` / 99 total events).
- **Automated Tests:** 14/14 `pytest` unit tests passing (Decimal equity/headroom math, news-window evaluation, opt-in protector dry-run & live idempotency/lockout, REST 429/503/202 backoff, alert cooldown dedupe).
- **Repo URL:** *(Insert public GitHub repo URL once pushed)*

---

## X Launch Post Draft

Built **MFP Rule Guard** — an open-source, zero-polling Python WebSocket risk & news-window guard for @MyFundedPerps accounts.

What it runs locally:
- Live `account-stream` + `api-stream` (`books`) WebSockets (0 REST polls in the watch loop)
- Real-time DLL & Max DD floor headroom + Discord/Telegram buffer alerts
- Funded ±2m `payout_restricted` economic calendar guard
- Read-only by default; opt-in `--auto-protect` (`--dry-run` tested) to cancel orders, market-close with live `expected_price`, and trigger Trader Lockout

MIT-licensed, sandbox-tested, keys stay local in env vars.
Repo: <GITHUB_URL>

*(Attach `demo_sandbox.png`)*
