# MFP Rule Guard

**Real-time WebSocket drawdown, daily-loss, and funded news-window guard for [MyFundedPerpetuals](https://myfundedperpetuals.com).**

MyFundedPerpetuals fails challenge and funded accounts on any momentary equity touch of the Daily Loss Limit (DLL) or Max Drawdown (DD) floor, and flags funded-account fills executed within ±2 minutes of high-impact restricted economic releases. **MFP Rule Guard** runs locally on your machine, streams your account state and live order books over MFP's official WebSockets (with **zero REST polling**), tracks your exact headroom to both floors in real time, alerts you before you get close, and optionally flattens positions and triggers Trader Lockout before a breach occurs.

## Architecture

```mermaid
flowchart LR
    subgraph MFP["MyFundedPerpetuals APIs"]
        AS["account-stream WS<br/>(snapshots, fills, positions, risk_limits)"]
        MS["api-stream WS (books)<br/>(permessage-deflate live mid prices)"]
        EC["GET /v1/economic-calendar<br/>(startup + low-freq refresh)"]
        EX["REST v1 Execution<br/>(cancel-all, close, trader-lockout)"]
    end

    subgraph Guard["MFP Rule Guard (Local Process)"]
        EQ["Equity & Headroom Engine<br/>(Decimal uPnL + DLL/DD floor distance)"]
        NG["News-Window Guard<br/>(payout_restricted ±2m windows)"]
        AL["Alert Dispatcher<br/>(Discord / Telegram w/ dedupe)"]
        PR["Auto-Protector (opt-in)<br/>(--auto-protect / --dry-run)"]
        UI["Rich Live Terminal Dashboard"]
    end

    AS --> EQ
    MS --> EQ
    EC --> NG
    EQ --> UI
    NG --> UI
    EQ --> AL
    NG --> AL
    EQ -->|buffer breach| PR
    NG -->|restricted window| PR
    PR -->|Idempotency-Key + expected_price| EX
```

## Security Model

- **Local-only keys:** Your `MFP_API_KEY` is read strictly from environment variables and never embedded in code, committed to disk, or logged (including in error traces).
- **Read-only by default:** Watching accounts, checking risk headroom, monitoring news windows, and sending Discord/Telegram alerts only require a **Read-Only** API key.
- **Explicit opt-in for writes:** Auto-protection (`cancel-all-orders`, reduce-only market `close`, and `trader-lockout`) is **disabled by default** and only runs when you explicitly pass `--auto-protect`. Always validate your thresholds with `--auto-protect --dry-run` on a sandbox key (`fp_test_`) first.
- **Zero REST polling:** The `watch` loop relies exclusively on `account-stream` and `api-stream` WebSockets, respecting MFP's live REST GET budget (`120/hr`). The economic calendar is fetched once on startup and refreshed at most every 30 minutes (edge-cached for 5 minutes).

## Quickstart

```bash
# 1. Clone and install
git clone <your-repo-url> mfp-rule-guard
cd mfp-rule-guard
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# 2. Export your Sandbox key (never commit real keys)
export MFP_API_KEY="fp_test_..."
export MFP_ENV="sandbox"

# 3. One-shot risk snapshot
mfp-rule-guard check

# 4. Upcoming restricted high-impact news windows
mfp-rule-guard news

# 5. Live WebSocket monitor (read-only by default)
mfp-rule-guard watch

# 6. Sandbox dry-run of auto-protect thresholds
mfp-rule-guard watch --auto-protect --dry-run --dll-buffer-pct 15 --dd-buffer-pct 15 --duration 30
```

## CLI Reference

| Command | Description |
| --- | --- |
| `mfp-rule-guard check` | Fetches current account state, open positions, and DLL/DD headroom once and exits. |
| `mfp-rule-guard watch` | Connects to `account-stream` + `api-stream` (`books`) WebSockets for zero-polling real-time monitoring. |
| `mfp-rule-guard news` | Lists upcoming `payout_restricted` economic calendar windows from `/v1/economic-calendar`. |

### Key Flags (`watch`)

- `--env sandbox|live` (or `MFP_ENV`, auto-detected from `fp_test_` / `fp_live_` prefix if omitted)
- `--account-id <id>` — monitor one specific account (default: all active accounts on key)
- `--warn-pcts 50,25` — remaining DLL/DD headroom percentages that trigger warning alerts
- `--dll-buffer-pct 10` / `--dd-buffer-pct 10` — trigger auto-protect when remaining headroom drops to or below this % of total allowance
- `--auto-protect` — **opt-in** flag to cancel working orders and market-close open positions on buffer breach
- `--dry-run` — log and alert what auto-protect *would* do without sending any write requests
- `--lockout-on-flatten` — also call `POST /v1/trader-lockout` after flattening (`--lockout-duration next_midnight_et` by default)
- `--news-guard` — monitor upcoming `payout_restricted` events and warn `--news-lead-min 10` minutes ahead (optional `--news-flatten` to flatten open positions before the restricted window starts)
- `--webhook-url <url>` — Discord webhook URL (or set `MFP_TELEGRAM_BOT_TOKEN` + `MFP_TELEGRAM_CHAT_ID`)
- `--duration <seconds>` — exit cleanly after N seconds (useful for CI, demos, and verification)

## Testing

```bash
pytest -v
```

## Disclaimer

**MFP Rule Guard** is an independent, open-source community tool and is **not** official MyFundedPerpetuals software, nor is it endorsed or guaranteed by MyFundedPerpetuals. Automated risk protection depends on network connectivity, exchange liquidity, slippage, and API availability and cannot guarantee prevention of an account breach or loss. This software makes no profit promises and is provided "as is" under the MIT License.
