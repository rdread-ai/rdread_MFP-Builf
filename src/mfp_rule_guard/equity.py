from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any


def to_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if value is None:
        return default
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default


def to_optional_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


@dataclass(frozen=True, slots=True)
class BookQuote:
    provider: str
    coin: str
    best_bid: Decimal
    best_ask: Decimal
    mid: Decimal
    spread_bps: Decimal
    timestamp_ms: int

    @classmethod
    def from_book_event(cls, event: dict[str, Any]) -> BookQuote | None:
        bids = event.get("bids") or []
        asks = event.get("asks") or []
        if not bids or not asks:
            return None
        bid_px = to_optional_decimal(bids[0].get("px"))
        ask_px = to_optional_decimal(asks[0].get("px"))
        if bid_px is None or ask_px is None or bid_px <= 0 or ask_px <= 0:
            return None
        mid = (bid_px + ask_px) / Decimal("2")
        spread_bps = ((ask_px - bid_px) / mid) * Decimal("10000") if mid > 0 else Decimal("0")
        return cls(
            provider=str(event.get("provider", "")),
            coin=str(event.get("symbol", "")),
            best_bid=bid_px,
            best_ask=ask_px,
            mid=mid,
            spread_bps=spread_bps,
            timestamp_ms=int(event.get("time") or 0),
        )


@dataclass(frozen=True, slots=True)
class PositionSnapshot:
    id: str
    account_id: str
    market_id: str
    provider: str
    symbol: str
    coin: str
    side: str  # "long" | "short"
    size: Decimal
    entry_price: Decimal
    leverage: Decimal = Decimal("1")
    margin_mode: str = "isolated"
    funding: Decimal = Decimal("0")

    @property
    def book_key(self) -> tuple[str, str]:
        return (self.provider, self.coin)

    def unrealized_pnl(self, mark_price: Decimal) -> Decimal:
        if self.side == "long":
            return (mark_price - self.entry_price) * self.size
        if self.side == "short":
            return (self.entry_price - mark_price) * self.size
        return Decimal("0")

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> PositionSnapshot:
        return cls(
            id=str(raw["id"]),
            account_id=str(raw.get("account_id", "")),
            market_id=str(raw.get("market_id", "")),
            provider=str(raw.get("provider", "")),
            symbol=str(raw.get("symbol", "")),
            coin=str(raw.get("coin", "")),
            side=str(raw.get("side", "long")).lower(),
            size=to_decimal(raw.get("size")),
            entry_price=to_decimal(raw.get("entry_price")),
            leverage=to_decimal(raw.get("leverage"), Decimal("1")),
            margin_mode=str(raw.get("margin_mode", "isolated")),
            funding=to_decimal(raw.get("funding")),
        )


@dataclass(frozen=True, slots=True)
class AccountState:
    id: str
    account_number: str
    name: str
    stage: str  # "evaluation" | "funded"
    status: str  # "active" | "passed" | "failed" | "closed"
    starting_balance: Decimal
    balance: Decimal
    margin_used: Decimal = Decimal("0")
    available_balance: Decimal = Decimal("0")
    daily_loss_floor: Decimal | None = None
    max_drawdown_floor: Decimal | None = None
    daily_loss_pct: Decimal | None = None
    max_drawdown_pct: Decimal | None = None
    remaining_profit: Decimal | None = None
    locked_out: bool = False
    trader_lockout_expires_at: int | None = None
    rest_equity: Decimal | None = None
    rest_unrealized_pnl: Decimal | None = None

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> AccountState:
        risk = raw.get("risk") or raw.get("risk_limits") or {}
        reqs = risk.get("requirements") or {}
        lockout = raw.get("trader_lockout")
        expires_at = None
        if isinstance(lockout, dict) and lockout.get("expires_at") is not None:
            expires_at = int(lockout["expires_at"])
        return cls(
            id=str(raw["id"]),
            account_number=str(raw.get("account_number") or raw.get("name") or raw["id"]),
            name=str(raw.get("display_name") or raw.get("name") or raw["id"]),
            stage=str(raw.get("stage", "evaluation")),
            status=str(raw.get("status", "active")),
            starting_balance=to_decimal(raw.get("starting_balance")),
            balance=to_decimal(raw.get("balance")),
            margin_used=to_decimal(raw.get("margin_used", risk.get("margin_used"))),
            available_balance=to_decimal(raw.get("available_balance", risk.get("available_balance"))),
            daily_loss_floor=to_optional_decimal(risk.get("daily_loss_floor")),
            max_drawdown_floor=to_optional_decimal(risk.get("max_drawdown_floor")),
            daily_loss_pct=to_optional_decimal(reqs.get("daily_loss_pct")),
            max_drawdown_pct=to_optional_decimal(reqs.get("max_drawdown_pct")),
            remaining_profit=to_optional_decimal(risk.get("remaining_profit")),
            locked_out=bool(raw.get("locked_out", False)),
            trader_lockout_expires_at=expires_at,
            rest_equity=to_optional_decimal(risk.get("equity")),
            rest_unrealized_pnl=to_optional_decimal(risk.get("unrealized_pnl")),
        )


@dataclass(frozen=True, slots=True)
class FloorStatus:
    name: str  # "DLL" | "DD"
    floor: Decimal | None
    room_usd: Decimal | None
    allowance_usd: Decimal | None
    remaining_pct: Decimal | None
    breached_buffer: bool
    triggered_warn_pct: float | None


@dataclass(frozen=True, slots=True)
class RiskSnapshot:
    account: AccountState
    equity: Decimal
    unrealized_pnl: Decimal
    marks_complete: bool
    missing_markets: tuple[str, ...]
    open_positions: int
    dll: FloorStatus
    dd: FloorStatus
    breach_reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def needs_protect(self) -> bool:
        return bool(self.breach_reasons)


def _evaluate_floor(
    *,
    name: str,
    equity: Decimal,
    floor: Decimal | None,
    starting_balance: Decimal,
    rule_pct: Decimal | None,
    buffer_pct: float,
    warn_pcts: tuple[float, ...],
) -> FloorStatus:
    if floor is None:
        return FloorStatus(
            name=name,
            floor=None,
            room_usd=None,
            allowance_usd=None,
            remaining_pct=None,
            breached_buffer=False,
            triggered_warn_pct=None,
        )

    room_usd = equity - floor
    allowance_usd: Decimal | None = None
    if rule_pct is not None and rule_pct > 0 and starting_balance > 0:
        allowance_usd = (starting_balance * rule_pct) / Decimal("100")
    elif starting_balance > floor:
        allowance_usd = starting_balance - floor

    remaining_pct: Decimal | None = None
    breached = room_usd <= 0
    triggered_warn: float | None = None

    if allowance_usd is not None and allowance_usd > 0:
        remaining_pct = (room_usd / allowance_usd) * Decimal("100")
        if remaining_pct <= Decimal(str(buffer_pct)):
            breached = True
        # Pick the lowest (most severe) warning threshold that remaining_pct has crossed
        for wp in sorted(warn_pcts):
            if remaining_pct <= Decimal(str(wp)):
                triggered_warn = wp
                break

    return FloorStatus(
        name=name,
        floor=floor,
        room_usd=room_usd,
        allowance_usd=allowance_usd,
        remaining_pct=remaining_pct,
        breached_buffer=breached,
        triggered_warn_pct=triggered_warn,
    )


def compute_risk_snapshot(
    account: AccountState,
    positions: list[PositionSnapshot],
    quotes: dict[tuple[str, str], BookQuote],
    *,
    dll_buffer_pct: float = 10.0,
    dd_buffer_pct: float = 10.0,
    warn_pcts: tuple[float, ...] = (50.0, 25.0),
) -> RiskSnapshot:
    """Compute live equity, unrealized PnL, and DLL/DD floor headroom."""
    total_upnl = Decimal("0")
    missing: list[str] = []

    if not positions:
        marks_complete = True
    else:
        for pos in positions:
            quote = quotes.get(pos.book_key)
            if quote is None:
                missing.append(f"{pos.provider}:{pos.coin}")
                continue
            total_upnl += pos.unrealized_pnl(quote.mid)
        marks_complete = len(missing) == 0

    if not positions and account.rest_equity is not None:
        equity = account.rest_equity
        total_upnl = account.rest_unrealized_pnl or Decimal("0")
    elif not marks_complete and account.rest_equity is not None and len(missing) == len(positions):
        # Fallback to REST snapshot equity only if zero live quotes have arrived yet
        equity = account.rest_equity
        total_upnl = account.rest_unrealized_pnl or Decimal("0")
    else:
        equity = account.balance + total_upnl

    dll = _evaluate_floor(
        name="DLL",
        equity=equity,
        floor=account.daily_loss_floor,
        starting_balance=account.starting_balance,
        rule_pct=account.daily_loss_pct,
        buffer_pct=dll_buffer_pct,
        warn_pcts=warn_pcts,
    )
    dd = _evaluate_floor(
        name="DD",
        equity=equity,
        floor=account.max_drawdown_floor,
        starting_balance=account.starting_balance,
        rule_pct=account.max_drawdown_pct,
        buffer_pct=dd_buffer_pct,
        warn_pcts=warn_pcts,
    )

    reasons: list[str] = []
    if dll.breached_buffer:
        pct_str = f"{dll.remaining_pct:.1f}%" if dll.remaining_pct is not None else "n/a"
        reasons.append(f"DLL buffer breached (room ${dll.room_usd:.2f}, {pct_str} <= {dll_buffer_pct:.1f}%)")
    if dd.breached_buffer:
        pct_str = f"{dd.remaining_pct:.1f}%" if dd.remaining_pct is not None else "n/a"
        reasons.append(f"DD buffer breached (room ${dd.room_usd:.2f}, {pct_str} <= {dd_buffer_pct:.1f}%)")

    return RiskSnapshot(
        account=account,
        equity=equity,
        unrealized_pnl=total_upnl,
        marks_complete=marks_complete,
        missing_markets=tuple(missing),
        open_positions=len(positions),
        dll=dll,
        dd=dd,
        breach_reasons=tuple(reasons),
    )
