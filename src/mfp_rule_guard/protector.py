from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from .equity import BookQuote, PositionSnapshot, RiskSnapshot
from .rest import MFPRestClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProtectActionResult:
    account_id: str
    reason: str
    dry_run: bool
    canceled_orders_called: bool
    closed_position_ids: tuple[str, ...]
    lockout_called: bool
    lockout_duration: str | None
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


class AutoProtector:
    """Opt-in emergency flatten + optional Trader Lockout engine."""

    def __init__(
        self,
        rest: MFPRestClient,
        *,
        enabled: bool = False,
        dry_run: bool = False,
        lockout_on_flatten: bool = False,
        lockout_duration: str = "next_midnight_et",
    ) -> None:
        self._rest = rest
        self._enabled = enabled
        self._dry_run = dry_run
        self._lockout_on_flatten = lockout_on_flatten
        self._lockout_duration = lockout_duration
        self._protected_accounts: set[str] = set()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def has_protected(self, account_id: str) -> bool:
        return account_id in self._protected_accounts

    def reset_account(self, account_id: str) -> None:
        self._protected_accounts.discard(account_id)

    async def protect_account(
        self,
        snapshot: RiskSnapshot,
        positions: list[PositionSnapshot],
        quotes: dict[tuple[str, str], BookQuote],
        *,
        reason: str,
    ) -> ProtectActionResult | None:
        if not self._enabled:
            return None
        acct_id = snapshot.account.id
        if acct_id in self._protected_accounts:
            return None
        self._protected_accounts.add(acct_id)

        closed_ids: list[str] = []
        errors: list[str] = []
        canceled = False
        locked = False

        if self._dry_run:
            logger.warning(
                "[DRY-RUN] Auto-protect triggered for %s (%s): would cancel all orders, "
                "market-close %d position(s)%s",
                snapshot.account.account_number,
                reason,
                len(positions),
                f", and start Trader Lockout ({self._lockout_duration})"
                if self._lockout_on_flatten
                else "",
            )
            return ProtectActionResult(
                account_id=acct_id,
                reason=reason,
                dry_run=True,
                canceled_orders_called=True,
                closed_position_ids=tuple(p.id for p in positions),
                lockout_called=self._lockout_on_flatten,
                lockout_duration=self._lockout_duration if self._lockout_on_flatten else None,
            )

        # 1. Cancel all working orders first so no resting entry fills during flatten
        try:
            await self._rest.cancel_all_orders(acct_id, idempotency_key=str(uuid.uuid4()))
            canceled = True
        except Exception as exc:
            errors.append(f"cancel_all_orders failed: {exc}")

        # 2. Reduce-only market close each open position with live expected_price + UUID4 Idempotency-Key
        for pos in positions:
            quote = quotes.get(pos.book_key)
            expected_px = float(quote.mid) if quote is not None else float(pos.entry_price)
            try:
                await self._rest.close_position_market(
                    pos.id,
                    expected_price=expected_px,
                    idempotency_key=str(uuid.uuid4()),
                )
                closed_ids.append(pos.id)
            except Exception as exc:
                errors.append(f"close position {pos.id} ({pos.symbol}) failed: {exc}")

        # 3. Optional Trader Lockout (cannot be reversed early; only runs when explicitly enabled)
        if self._lockout_on_flatten:
            try:
                await self._rest.start_trader_lockout(
                    [acct_id],
                    duration=self._lockout_duration,
                    close_trades_first=False,
                )
                locked = True
            except Exception as exc:
                errors.append(f"start_trader_lockout failed: {exc}")

        return ProtectActionResult(
            account_id=acct_id,
            reason=reason,
            dry_run=False,
            canceled_orders_called=canceled,
            closed_position_ids=tuple(closed_ids),
            lockout_called=locked,
            lockout_duration=self._lockout_duration if locked else None,
            errors=tuple(errors),
        )
