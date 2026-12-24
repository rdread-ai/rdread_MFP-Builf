from decimal import Decimal

from mfp_rule_guard.equity import (
    AccountState,
    BookQuote,
    PositionSnapshot,
    compute_risk_snapshot,
)


def _sample_account(**overrides) -> AccountState:
    base = {
        "id": "acct_1",
        "account_number": "FP-5000-TEST",
        "name": "5K Eval",
        "stage": "evaluation",
        "status": "active",
        "starting_balance": 5000,
        "balance": 5000,
        "risk_limits": {
            "daily_loss_floor": 4750,
            "max_drawdown_floor": 4500,
            "requirements": {"daily_loss_pct": 5, "max_drawdown_pct": 10},
        },
    }
    base.update(overrides)
    return AccountState.from_api(base)


def test_book_quote_from_event():
    ev = {
        "provider": "binance",
        "symbol": "BTCUSDT",
        "time": 1735000000000,
        "bids": [{"px": "100000.0", "sz": "2.5", "n": 3}],
        "asks": [{"px": "100010.0", "sz": "1.2", "n": 2}],
    }
    q = BookQuote.from_book_event(ev)
    assert q is not None
    assert q.mid == Decimal("100005.0")
    assert q.spread_bps.quantize(Decimal("0.01")) == Decimal("1.00")


def test_long_and_short_unrealized_pnl_and_warnings():
    acct = _sample_account()
    long_pos = PositionSnapshot.from_api(
        {
            "id": "p1",
            "account_id": "acct_1",
            "market_id": "binance|BTCUSDT",
            "provider": "binance",
            "symbol": "BTC",
            "coin": "BTCUSDT",
            "side": "long",
            "size": 0.1,
            "entry_price": 100000,
        }
    )
    short_pos = PositionSnapshot.from_api(
        {
            "id": "p2",
            "account_id": "acct_1",
            "market_id": "hyperliquid|xyz:SP500",
            "provider": "hyperliquid",
            "symbol": "SP500",
            "coin": "xyz:SP500",
            "side": "short",
            "size": 10,
            "entry_price": 7400,
        }
    )
    quotes = {
        ("binance", "BTCUSDT"): BookQuote(
            "binance", "BTCUSDT", Decimal("98500"), Decimal("98500"), Decimal("98500"), Decimal("0"), 1
        ),  # -150 uPnL
        ("hyperliquid", "xyz:SP500"): BookQuote(
            "hyperliquid", "xyz:SP500", Decimal("7405"), Decimal("7405"), Decimal("7405"), Decimal("0"), 1
        ),  # -50 uPnL
    }
    snap = compute_risk_snapshot(
        acct, [long_pos, short_pos], quotes, dll_buffer_pct=10.0, dd_buffer_pct=10.0, warn_pcts=(50.0, 25.0)
    )
    assert snap.marks_complete is True
    assert snap.unrealized_pnl == Decimal("-200")
    assert snap.equity == Decimal("4800")
    # DLL allowance = 250, room = 50 -> 20% remaining -> triggers 25% warn, NOT 10% breach
    assert snap.dll.room_usd == Decimal("50")
    assert snap.dll.remaining_pct == Decimal("20")
    assert snap.dll.triggered_warn_pct == 25.0
    assert snap.dll.breached_buffer is False
    assert snap.needs_protect is False


def test_buffer_breach_triggers_protect():
    acct = _sample_account()
    pos = PositionSnapshot.from_api(
        {
            "id": "p1",
            "account_id": "acct_1",
            "market_id": "binance|BTCUSDT",
            "provider": "binance",
            "symbol": "BTC",
            "coin": "BTCUSDT",
            "side": "long",
            "size": 1.0,
            "entry_price": 100000,
        }
    )
    quotes = {
        ("binance", "BTCUSDT"): BookQuote(
            "binance", "BTCUSDT", Decimal("99770"), Decimal("99770"), Decimal("99770"), Decimal("0"), 1
        )  # -230 uPnL -> equity 4770 -> DLL room 20 / 250 = 8% <= 10%
    }
    snap = compute_risk_snapshot(acct, [pos], quotes, dll_buffer_pct=10.0, dd_buffer_pct=10.0)
    assert snap.dll.breached_buffer is True
    assert snap.needs_protect is True
    assert any("DLL buffer breached" in r for r in snap.breach_reasons)


def test_missing_quotes_tracked_and_null_floors_safe():
    acct = _sample_account(risk_limits={"daily_loss_floor": None, "max_drawdown_floor": None, "requirements": {}})
    pos = PositionSnapshot.from_api(
        {
            "id": "p1",
            "account_id": "acct_1",
            "market_id": "binance|ETHUSDT",
            "provider": "binance",
            "symbol": "ETH",
            "coin": "ETHUSDT",
            "side": "long",
            "size": 1,
            "entry_price": 3000,
        }
    )
    snap = compute_risk_snapshot(acct, [pos], {})
    assert snap.marks_complete is False
    assert snap.missing_markets == ("binance:ETHUSDT",)
    assert snap.dll.floor is None
    assert snap.dd.floor is None
    assert snap.needs_protect is False
