from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__
from .alerts import AlertDispatcher
from .config import GuardConfig, VALID_LOCKOUT_DURATIONS
from .equity import AccountState, PositionSnapshot, RiskSnapshot, compute_risk_snapshot
from .news_guard import NewsEvaluation, NewsGuard
from .protector import AutoProtector
from .rest import MFPApiError, MFPRestClient
from .streams import AccountStreamClient, MarketBooksStream

console = Console()


def _fmt_usd(val: Decimal | None) -> str:
    if val is None:
        return "—"
    return f"${val:,.2f}"


def _fmt_pct(val: Decimal | None) -> str:
    if val is None:
        return "—"
    return f"{val:.1f}%"


def _build_accounts_table(
    snapshots: list[RiskSnapshot],
    *,
    env: str,
    title_suffix: str = "",
) -> Table:
    table = Table(
        title=f"MFP Rule Guard v{__version__} [{env.upper()}]{title_suffix}",
        show_header=True,
        header_style="bold cyan",
        expand=True,
    )
    table.add_column("Account", style="bold", min_width=14)
    table.add_column("Stage", min_width=10)
    table.add_column("Live Equity", justify="right", min_width=11)
    table.add_column("uPnL", justify="right", min_width=8)
    table.add_column("DLL Floor / Room", justify="right", min_width=24)
    table.add_column("DD Floor / Room", justify="right", min_width=24)
    table.add_column("Pos", justify="right", width=4)
    table.add_column("Guard", justify="center", width=7)

    for snap in snapshots:
        a = snap.account
        upnl_style = "green" if snap.unrealized_pnl >= 0 else "red"
        dll_str = (
            f"{_fmt_usd(snap.dll.floor)} ({_fmt_usd(snap.dll.room_usd)} / {_fmt_pct(snap.dll.remaining_pct)})"
            if snap.dll.floor is not None
            else "off"
        )
        dd_str = (
            f"{_fmt_usd(snap.dd.floor)} ({_fmt_usd(snap.dd.room_usd)} / {_fmt_pct(snap.dd.remaining_pct)})"
            if snap.dd.floor is not None
            else "off"
        )

        if a.locked_out:
            guard_cell = "[bold magenta]LOCKED[/bold magenta]"
        elif snap.needs_protect:
            guard_cell = "[bold red]BREACH[/bold red]"
        elif snap.dll.triggered_warn_pct is not None or snap.dd.triggered_warn_pct is not None:
            guard_cell = "[bold yellow]WARN[/bold yellow]"
        else:
            guard_cell = "[bold green]OK[/bold green]"

        table.add_row(
            f"{a.account_number} [dim]({a.name})[/dim]",
            f"{a.stage}",
            f"[bold]{_fmt_usd(snap.equity)}[/bold]",
            f"[{upnl_style}]{_fmt_usd(snap.unrealized_pnl)}[/{upnl_style}]",
            dll_str,
            dd_str,
            str(snap.open_positions),
            guard_cell,
        )

    if not snapshots:
        table.add_row("No active accounts found", "—", "—", "—", "—", "—", "0", "—")
    return table


def _build_news_panel(news_eval: NewsEvaluation | None, *, enabled: bool) -> Panel:
    if not enabled:
        return Panel("News Guard disabled (--no-news-guard)", title="Funded News-Window Guard", border_style="dim")
    if news_eval is None:
        return Panel("Loading economic calendar...", title="Funded News-Window Guard", border_style="blue")
    if news_eval.in_restricted_window:
        titles = ", ".join(e.title for e in news_eval.active_restricted)
        return Panel(
            f"[bold red]ACTIVE RESTRICTED WINDOW (±2m funded rule):[/bold red] {titles}",
            title="Funded News-Window Guard",
            border_style="red",
        )
    if news_eval.upcoming_restricted:
        ev = news_eval.upcoming_restricted[0]
        return Panel(
            f"[bold yellow]UPCOMING RESTRICTED WINDOW in {news_eval.minutes_to_next:.1f} min:[/bold yellow] "
            f"{ev.title} ({ev.scope}) @ {ev.window_start_utc.strftime('%Y-%m-%d %H:%M UTC')}",
            title="Funded News-Window Guard",
            border_style="yellow",
        )
    if news_eval.next_restricted is not None:
        ev = news_eval.next_restricted
        hrs = (news_eval.minutes_to_next or 0.0) / 60.0
        return Panel(
            f"[green]CLEAR[/green] — Next restricted event: [bold]{ev.title}[/bold] ({ev.scope}) "
            f"in {hrs:.1f}h ({ev.window_start_utc.strftime('%Y-%m-%d %H:%M UTC')})",
            title="Funded News-Window Guard",
            border_style="green",
        )
    return Panel(
        "[green]CLEAR[/green] — No upcoming payout_restricted events on current calendar.",
        title="Funded News-Window Guard",
        border_style="green",
    )


async def cmd_check(cfg: GuardConfig) -> int:
    async with MFPRestClient(base_url=cfg.rest_base_url, api_key=cfg.api_key) as rest:
        if cfg.account_id:
            raw_accounts = [await rest.get_account(cfg.account_id)]
        else:
            raw_accounts = await rest.list_accounts()

        snapshots: list[RiskSnapshot] = []
        for raw in raw_accounts:
            if raw.get("status") != "active" and not cfg.account_id:
                continue
            if raw.get("risk") is None and raw.get("id"):
                raw = await rest.get_account(str(raw["id"]))
            acct = AccountState.from_api(raw)
            raw_pos = await rest.list_positions(acct.id)
            positions = [PositionSnapshot.from_api(p) for p in raw_pos if p.get("status", "open") == "open"]
            snap = compute_risk_snapshot(
                acct,
                positions,
                {},
                dll_buffer_pct=cfg.dll_buffer_pct,
                dd_buffer_pct=cfg.dd_buffer_pct,
                warn_pcts=cfg.warn_pcts,
            )
            snapshots.append(snap)

        console.print(_build_accounts_table(snapshots, env=cfg.env, title_suffix=" — Snapshot"))
    return 0


async def cmd_news(cfg: GuardConfig, *, limit: int = 15, show_all: bool = False) -> int:
    async with MFPRestClient(base_url=cfg.rest_base_url, api_key=cfg.api_key) as rest:
        cal = await rest.get_economic_calendar()

    guard = NewsGuard(lead_minutes=cfg.news_lead_min)
    total = guard.load_calendar(cal)
    events = guard.upcoming_restricted_list(limit=limit, include_all=show_all)

    table = Table(
        title=f"MFP Economic Calendar [{cfg.env.upper()}] — {len(guard.restricted_events)} restricted / {total} total events",
        show_header=True,
        header_style="bold cyan",
        expand=True,
    )
    table.add_column("Window (UTC)")
    table.add_column("Title", style="bold")
    table.add_column("Scope")
    table.add_column("Impact")
    table.add_column("Restricted", justify="center")

    for ev in events:
        win = f"{ev.window_start_utc.strftime('%Y-%m-%d %H:%M')} – {ev.window_end_utc.strftime('%H:%M')}"
        restr = "[bold red]YES[/bold red]" if ev.payout_restricted else "[dim]no[/dim]"
        table.add_row(win, ev.title, ev.scope, ev.impact or "—", restr)

    if not events:
        table.add_row("—", "No upcoming matching events on current calendar", "—", "—", "—")

    console.print(table)
    return 0


async def cmd_watch(cfg: GuardConfig, *, no_live: bool = False) -> int:
    alerts = AlertDispatcher(
        webhook_url=cfg.webhook_url,
        telegram_bot_token=cfg.telegram_bot_token,
        telegram_chat_id=cfg.telegram_chat_id,
        cooldown_sec=cfg.alert_cooldown_sec,
    )
    news_guard = NewsGuard(lead_minutes=cfg.news_lead_min)
    news_eval: NewsEvaluation | None = None

    async with MFPRestClient(base_url=cfg.rest_base_url, api_key=cfg.api_key) as rest:
        if cfg.news_guard:
            try:
                cal = await rest.get_economic_calendar()
                news_guard.load_calendar(cal)
                news_eval = news_guard.evaluate()
            except MFPApiError as exc:
                console.print(f"[yellow]Calendar fetch skipped ({exc.code}): {exc.message}[/yellow]")

        protector = AutoProtector(
            rest,
            enabled=cfg.auto_protect,
            dry_run=cfg.dry_run,
            lockout_on_flatten=cfg.lockout_on_flatten,
            lockout_duration=cfg.lockout_duration,
        )

        acct_stream = AccountStreamClient(
            url=cfg.account_stream_url,
            api_key=cfg.api_key,
            account_filter=cfg.account_id,
        )
        mkt_stream = MarketBooksStream(
            url=cfg.market_stream_url,
            api_key=cfg.api_key,
            stats=acct_stream.stats,
        )

        acct_task = asyncio.create_task(acct_stream.run(), name="account-stream")
        mkt_task = asyncio.create_task(mkt_stream.run(), name="market-stream")

        start_time = time.monotonic()
        mode_label = (
            "AUTO-PROTECT (DRY-RUN)"
            if (cfg.auto_protect and cfg.dry_run)
            else ("AUTO-PROTECT LIVE" if cfg.auto_protect else "MONITOR-ONLY (READ-ONLY SAFE)")
        )

        def render_dashboard() -> Panel:
            nonlocal news_eval
            if cfg.news_guard and news_guard.events:
                news_eval = news_guard.evaluate()

            snapshots: list[RiskSnapshot] = []
            for acct_id, acct in sorted(acct_stream.accounts.items()):
                if acct.status != "active" and not cfg.account_id:
                    continue
                pos_list = acct_stream.active_positions(acct_id)
                snap = compute_risk_snapshot(
                    acct,
                    pos_list,
                    mkt_stream.quotes,
                    dll_buffer_pct=cfg.dll_buffer_pct,
                    dd_buffer_pct=cfg.dd_buffer_pct,
                    warn_pcts=cfg.warn_pcts,
                )
                snapshots.append(snap)

            st = acct_stream.stats
            btc_q = mkt_stream.quotes.get(("binance", "BTCUSDT"))
            book_str = (
                f"BTCUSDT mid=${btc_q.mid:,.2f} (spread {btc_q.spread_bps:.2f} bps)"
                if btc_q
                else "awaiting books..."
            )
            elapsed = time.monotonic() - start_time
            footer = Text.from_markup(
                f"[bold]Mode:[/bold] {mode_label}  |  "
                f"[bold]Account WS:[/bold] {'[green]UP[/green]' if st.account_connected else '[red]DOWN[/red]'} ({st.account_frames} frames)  |  "
                f"[bold]Books WS:[/bold] {'[green]UP[/green]' if st.market_connected else '[red]DOWN[/red]'} ({st.market_frames} frames)  |  "
                f"[bold]REST polls:[/bold] [green]{st.rest_polls_in_loop}[/green]  |  "
                f"[bold]Feed:[/bold] {book_str}  |  [dim]{elapsed:.0f}s[/dim]"
            )

            grid = Table.grid(expand=True)
            grid.add_row(_build_accounts_table(snapshots, env=cfg.env, title_suffix=" — Live WS"))
            grid.add_row(_build_news_panel(news_eval, enabled=cfg.news_guard))
            grid.add_row(Panel(footer, border_style="cyan"))
            return Panel(grid, border_style="bright_blue", padding=(0, 1))

        async def evaluate_guards() -> None:
            mkt_stream.set_position_markets(acct_stream.all_open_market_keys())

            for acct_id, acct in list(acct_stream.accounts.items()):
                if acct.status != "active":
                    continue
                pos_list = acct_stream.active_positions(acct_id)
                snap = compute_risk_snapshot(
                    acct,
                    pos_list,
                    mkt_stream.quotes,
                    dll_buffer_pct=cfg.dll_buffer_pct,
                    dd_buffer_pct=cfg.dd_buffer_pct,
                    warn_pcts=cfg.warn_pcts,
                )

                # Warning alerts
                for floor_st in (snap.dll, snap.dd):
                    if floor_st.triggered_warn_pct is not None:
                        await alerts.send(
                            key=f"warn:{acct.id}:{floor_st.name}:{floor_st.triggered_warn_pct}",
                            severity="warn",
                            title=f"{acct.account_number} {floor_st.name} Warning (<= {floor_st.triggered_warn_pct:.0f}%)",
                            message=(
                                f"Equity {_fmt_usd(snap.equity)} | Floor {_fmt_usd(floor_st.floor)} | "
                                f"Room {_fmt_usd(floor_st.room_usd)} ({_fmt_pct(floor_st.remaining_pct)})"
                            ),
                        )

                # Auto-protect on DLL/DD buffer breach
                if snap.needs_protect:
                    reason = "; ".join(snap.breach_reasons)
                    await alerts.send(
                        key=f"breach:{acct.id}",
                        severity="critical",
                        title=f"{acct.account_number} Risk Buffer Breached",
                        message=reason,
                    )
                    if protector.enabled:
                        res = await protector.protect_account(snap, pos_list, mkt_stream.quotes, reason=reason)
                        if res is not None:
                            await alerts.send(
                                key=f"protect:{acct.id}",
                                severity="critical",
                                title=f"{acct.account_number} Auto-Protect {'DRY-RUN' if res.dry_run else 'EXECUTED'}",
                                message=(
                                    f"Reason: {res.reason} | Closed: {len(res.closed_position_ids)} | "
                                    f"Lockout: {res.lockout_called} ({res.lockout_duration})"
                                ),
                                force=True,
                            )

                # News-window warnings / optional flatten on funded accounts
                if cfg.news_guard and news_eval is not None and news_eval.warning_active:
                    ev = (news_eval.active_restricted or news_eval.upcoming_restricted)[0]
                    await alerts.send(
                        key=f"news:{ev.id}:{acct.id}",
                        severity="warn",
                        title=f"Restricted News Window: {ev.title}",
                        message=(
                            f"Account {acct.account_number} ({acct.stage}) | "
                            f"Window {ev.window_start_utc.strftime('%H:%M')}–{ev.window_end_utc.strftime('%H:%M UTC')}"
                        ),
                    )
                    if cfg.news_flatten and protector.enabled and acct.stage == "funded" and pos_list:
                        await protector.protect_account(
                            snap,
                            pos_list,
                            mkt_stream.quotes,
                            reason=f"Funded news-window guard: {ev.title}",
                        )

        try:
            use_live = (not no_live) and console.is_terminal
            if use_live:
                with Live(render_dashboard(), console=console, refresh_per_second=4) as live:
                    while True:
                        await evaluate_guards()
                        live.update(render_dashboard())
                        if cfg.duration_sec is not None and (time.monotonic() - start_time) >= cfg.duration_sec:
                            break
                        await asyncio.sleep(0.25)
            else:
                while True:
                    await evaluate_guards()
                    if cfg.duration_sec is not None and (time.monotonic() - start_time) >= cfg.duration_sec:
                        break
                    await asyncio.sleep(0.25)
                console.print(render_dashboard())
        finally:
            acct_stream.stop()
            mkt_stream.stop()
            for task in (acct_task, mkt_task):
                task.cancel()
            await asyncio.gather(acct_task, mkt_task, return_exceptions=True)
            await alerts.aclose()

    st = acct_stream.stats
    console.print(
        f"[bold green]Session complete:[/bold green] env={cfg.env} "
        f"account_ws_frames={st.account_frames} book_ws_frames={st.market_frames} "
        f"rest_polls_in_loop={st.rest_polls_in_loop} accounts={len(acct_stream.accounts)}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mfp-rule-guard",
        description="Real-time WebSocket drawdown, daily-loss, and funded news-window guard for MyFundedPerpetuals.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--env", choices=["sandbox", "live"], default=None, help="Override MFP_ENV (sandbox|live)")
    parser.add_argument("--account-id", default=None, help="Pin to a single account ID")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging")

    sub = parser.add_subparsers(dest="command", required=True)

    # check
    p_check = sub.add_parser("check", help="One-shot account risk & floor headroom snapshot")
    p_check.add_argument("--dll-buffer-pct", type=float, default=10.0)
    p_check.add_argument("--dd-buffer-pct", type=float, default=10.0)

    # news
    p_news = sub.add_parser("news", help="Show upcoming restricted economic calendar news windows")
    p_news.add_argument("--limit", type=int, default=15)
    p_news.add_argument("--all", action="store_true", dest="show_all", help="Include non-restricted events")

    # watch
    p_watch = sub.add_parser("watch", help="Live zero-polling WebSocket monitor & optional auto-protector")
    p_watch.add_argument("--auto-protect", action="store_true", help="Opt-in: cancel orders & close positions on breach")
    p_watch.add_argument("--dry-run", action="store_true", help="Simulate auto-protect actions without sending writes")
    p_watch.add_argument("--dll-buffer-pct", type=float, default=10.0, help="DLL remaining % threshold (default: 10)")
    p_watch.add_argument("--dd-buffer-pct", type=float, default=10.0, help="DD remaining % threshold (default: 10)")
    p_watch.add_argument("--warn-pcts", default="50,25", help="Comma-separated warning headroom %s (default: 50,25)")
    p_watch.add_argument("--lockout-on-flatten", action="store_true", help="Start Trader Lockout after flattening")
    p_watch.add_argument(
        "--lockout-duration",
        choices=list(VALID_LOCKOUT_DURATIONS),
        default="next_midnight_et",
        help="Trader Lockout duration (default: next_midnight_et)",
    )
    p_watch.add_argument("--no-news-guard", action="store_true", help="Disable economic calendar news-window checks")
    p_watch.add_argument("--news-lead-min", type=int, default=10, help="Minutes before restricted window to warn")
    p_watch.add_argument("--news-flatten", action="store_true", help="Flatten funded positions before restricted news")
    p_watch.add_argument("--webhook-url", default=None, help="Discord webhook URL for alerts")
    p_watch.add_argument("--duration", type=float, default=None, help="Exit cleanly after N seconds")
    p_watch.add_argument("--no-live", action="store_true", help="Render final snapshot instead of live TTY screen")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        if args.command == "check":
            cfg = GuardConfig.from_env(
                env=args.env,
                account_id=args.account_id,
                dll_buffer_pct=args.dll_buffer_pct,
                dd_buffer_pct=args.dd_buffer_pct,
            )
            return asyncio.run(cmd_check(cfg))

        if args.command == "news":
            cfg = GuardConfig.from_env(env=args.env, account_id=args.account_id)
            return asyncio.run(cmd_news(cfg, limit=args.limit, show_all=args.show_all))

        if args.command == "watch":
            warn_pcts = tuple(float(x.strip()) for x in args.warn_pcts.split(",") if x.strip())
            cfg = GuardConfig.from_env(
                env=args.env,
                account_id=args.account_id,
                auto_protect=args.auto_protect,
                dry_run=args.dry_run,
                dll_buffer_pct=args.dll_buffer_pct,
                dd_buffer_pct=args.dd_buffer_pct,
                warn_pcts=warn_pcts,
                lockout_on_flatten=args.lockout_on_flatten,
                lockout_duration=args.lockout_duration,
                news_guard=not args.no_news_guard,
                news_lead_min=args.news_lead_min,
                news_flatten=args.news_flatten,
                webhook_url=args.webhook_url,
                duration_sec=args.duration,
            )
            return asyncio.run(cmd_watch(cfg, no_live=args.no_live))

    except ValueError as exc:
        console.print(f"[bold red]Config error:[/bold red] {exc}")
        return 2
    except MFPApiError as exc:
        console.print(f"[bold red]API error:[/bold red] {exc}")
        return 1
    except KeyboardInterrupt:
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
