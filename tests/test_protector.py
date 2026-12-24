import json
from decimal import Decimal

import httpx
import pytest

from mfp_rule_guard.equity import AccountState, BookQuote, PositionSnapshot, compute_risk_snapshot
from mfp_rule_guard.protector import AutoProtector
from mfp_rule_guard.rest import MFPRestClient


def _make_breached_state():
    acct = AccountState.from_api(
        {
            "id": "acct_42",
            "account_number": "FP-42",
            "name": "Test",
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
    )
    pos = PositionSnapshot.from_api(
        {
            "id": "pos_99",
            "account_id": "acct_42",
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
            "binance", "BTCUSDT", Decimal("99760"), Decimal("99762"), Decimal("99761"), Decimal("0.2"), 1
        )
    }
    snap = compute_risk_snapshot(acct, [pos], quotes, dll_buffer_pct=10.0)
    return snap, [pos], quotes


@pytest.mark.asyncio
async def test_protector_disabled_by_default():
    calls = []
    transport = httpx.MockTransport(lambda req: (calls.append(req), httpx.Response(200, json={}))[1])
    async with MFPRestClient(base_url="https://sandbox.myfundedperpetuals.com", api_key="fp_test_abc", transport=transport) as rest:
        prot = AutoProtector(rest, enabled=False)
        snap, positions, quotes = _make_breached_state()
        res = await prot.protect_account(snap, positions, quotes, reason="DLL breach")
        assert res is None
        assert calls == []


@pytest.mark.asyncio
async def test_protector_dry_run_makes_no_http_calls():
    calls = []
    transport = httpx.MockTransport(lambda req: (calls.append(req), httpx.Response(200, json={}))[1])
    async with MFPRestClient(base_url="https://sandbox.myfundedperpetuals.com", api_key="fp_test_abc", transport=transport) as rest:
        prot = AutoProtector(rest, enabled=True, dry_run=True, lockout_on_flatten=True, lockout_duration="4h")
        snap, positions, quotes = _make_breached_state()
        res = await prot.protect_account(snap, positions, quotes, reason="DLL breach")
        assert res is not None
        assert res.dry_run is True
        assert res.closed_position_ids == ("pos_99",)
        assert res.lockout_called is True
        assert res.lockout_duration == "4h"
        assert calls == []


@pytest.mark.asyncio
async def test_protector_live_executes_cancel_market_close_and_lockout():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "method": req.method,
                "path": req.url.path,
                "idem": req.headers.get("Idempotency-Key"),
                "body": json.loads(req.content.decode()) if req.content else None,
            }
        )
        return httpx.Response(201, json={"data": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    async with MFPRestClient(base_url="https://sandbox.myfundedperpetuals.com", api_key="fp_test_abc", transport=transport) as rest:
        prot = AutoProtector(
            rest, enabled=True, dry_run=False, lockout_on_flatten=True, lockout_duration="next_midnight_et"
        )
        snap, positions, quotes = _make_breached_state()
        res = await prot.protect_account(snap, positions, quotes, reason="DLL breach")
        assert res is not None
        assert res.ok is True
        assert res.canceled_orders_called is True
        assert res.closed_position_ids == ("pos_99",)
        assert res.lockout_called is True

        assert len(seen) == 3
        assert seen[0]["path"] == "/v1/accounts/acct_42/cancel-all-orders"
        assert seen[0]["idem"] is not None

        assert seen[1]["path"] == "/v1/positions/pos_99/close"
        assert seen[1]["idem"] is not None
        assert seen[1]["body"] == {"type": "market", "expected_price": 99761.0}

        assert seen[2]["path"] == "/v1/trader-lockout"
        assert seen[2]["body"] == {
            "account_ids": ["acct_42"],
            "duration": "next_midnight_et",
            "acknowledged": True,
            "close_trades_first": False,
        }

        # Second call for same account is suppressed until reset
        res2 = await prot.protect_account(snap, positions, quotes, reason="DLL breach")
        assert res2 is None
        assert len(seen) == 3
