from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import websockets
from websockets.exceptions import ConnectionClosed

from .equity import AccountState, BookQuote, PositionSnapshot

logger = logging.getLogger(__name__)


@dataclass
class StreamStats:
    account_connected: bool = False
    account_stream_id: str | None = None
    account_snapshot_done: bool = False
    account_frames: int = 0
    account_reconnects: int = 0
    market_connected: bool = False
    market_frames: int = 0
    market_reconnects: int = 0
    last_book_ts_ms: int = 0
    rest_polls_in_loop: int = 0


class AccountStreamClient:
    """Resilient authenticated client for MFP account-stream WebSocket (zero REST polling)."""

    def __init__(
        self,
        *,
        url: str,
        api_key: str,
        account_filter: str | None = None,
        on_update: Callable[[], None] | None = None,
    ) -> None:
        self._url = url
        self._api_key = api_key
        self._account_filter = account_filter
        self._on_update = on_update

        self.accounts: dict[str, AccountState] = {}
        self.positions: dict[str, dict[str, PositionSnapshot]] = {}
        self.orders: dict[str, dict[str, dict[str, Any]]] = {}
        self.stats = StreamStats()
        self._stop_event = asyncio.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def active_positions(self, account_id: str) -> list[PositionSnapshot]:
        return list(self.positions.get(account_id, {}).values())

    def all_open_market_keys(self) -> set[tuple[str, str]]:
        keys: set[tuple[str, str]] = set()
        for pos_map in self.positions.values():
            for pos in pos_map.values():
                if pos.provider and pos.coin:
                    keys.add(pos.book_key)
        return keys

    def _matches_filter(self, account_id: str) -> bool:
        return self._account_filter is None or account_id == self._account_filter

    def _handle_frame(self, frame: dict[str, Any]) -> None:
        self.stats.account_frames += 1
        ftype = frame.get("type")

        if ftype == "hello":
            self.stats.account_stream_id = str(frame.get("stream_id", ""))
            return

        if ftype == "heartbeat":
            return

        if ftype == "snapshot":
            acct_raw = frame.get("account")
            if not isinstance(acct_raw, dict):
                return
            acct = AccountState.from_api(acct_raw)
            if not self._matches_filter(acct.id):
                return
            self.accounts[acct.id] = acct
            pos_map: dict[str, PositionSnapshot] = {}
            for p_raw in frame.get("positions") or []:
                if isinstance(p_raw, dict) and p_raw.get("status", "open") == "open":
                    pos = PositionSnapshot.from_api(p_raw)
                    pos_map[pos.id] = pos
            self.positions[acct.id] = pos_map
            ord_map: dict[str, dict[str, Any]] = {}
            for o_raw in frame.get("orders") or []:
                if isinstance(o_raw, dict) and o_raw.get("id"):
                    ord_map[str(o_raw["id"])] = o_raw
            self.orders[acct.id] = ord_map
            if self._on_update:
                self._on_update()
            return

        if ftype == "snapshot_end":
            self.stats.account_snapshot_done = True
            if self._on_update:
                self._on_update()
            return

        acct_id = str(frame.get("account_id", ""))
        if acct_id and not self._matches_filter(acct_id):
            return

        event = frame.get("event")

        if ftype == "account":
            if event == "removed":
                self.accounts.pop(acct_id, None)
                self.positions.pop(acct_id, None)
                self.orders.pop(acct_id, None)
            else:
                acct_raw = frame.get("account")
                if isinstance(acct_raw, dict):
                    acct = AccountState.from_api(acct_raw)
                    self.accounts[acct.id] = acct
            if self._on_update:
                self._on_update()
            return

        if ftype == "position":
            pos_raw = frame.get("position")
            if isinstance(pos_raw, dict) and pos_raw.get("id"):
                pos = PositionSnapshot.from_api(pos_raw)
                p_acct = pos.account_id or acct_id
                self.positions.setdefault(p_acct, {})
                if event == "closed" or pos_raw.get("status") == "closed" or pos.size <= 0:
                    self.positions[p_acct].pop(pos.id, None)
                else:
                    self.positions[p_acct][pos.id] = pos
                if self._on_update:
                    self._on_update()
            return

        if ftype == "order":
            ord_raw = frame.get("order")
            if isinstance(ord_raw, dict) and ord_raw.get("id"):
                oid = str(ord_raw["id"])
                o_acct = str(ord_raw.get("account_id") or acct_id)
                self.orders.setdefault(o_acct, {})
                if event in ("filled", "canceled", "expired", "rejected"):
                    self.orders[o_acct].pop(oid, None)
                else:
                    self.orders[o_acct][oid] = ord_raw
                if self._on_update:
                    self._on_update()

    async def run(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(
                    self._url,
                    additional_headers={"Authorization": f"Bearer {self._api_key}"},
                    ping_interval=25,
                    ping_timeout=20,
                    close_timeout=5,
                ) as ws:
                    self.stats.account_connected = True
                    backoff = 1.0
                    while not self._stop_event.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="replace")
                        frame = json.loads(raw)
                        if isinstance(frame, dict):
                            self._handle_frame(frame)
            except asyncio.CancelledError:
                break
            except (ConnectionClosed, OSError, Exception) as exc:
                self.stats.account_connected = False
                if self._stop_event.is_set():
                    break
                self.stats.account_reconnects += 1
                delay = min(30.0, backoff) + random.uniform(0.1, 0.5)
                logger.warning("Account stream disconnected (%s); reconnecting in %.1fs", type(exc).__name__, delay)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                backoff = min(30.0, backoff * 2.0)
        self.stats.account_connected = False


class MarketBooksStream:
    """Resilient authenticated client for MFP api-stream books channel (permessage-deflate enabled)."""

    def __init__(
        self,
        *,
        url: str,
        api_key: str,
        stats: StreamStats,
        default_markets: tuple[tuple[str, str], ...] = (("binance", "BTCUSDT"),),
        on_quote: Callable[[BookQuote], None] | None = None,
    ) -> None:
        self._url = url
        self._api_key = api_key
        self._stats = stats
        self._default_markets = set(default_markets)
        self._desired_markets: set[tuple[str, str]] = set(default_markets)
        self._subscribed_markets: set[tuple[str, str]] = set()
        self._on_quote = on_quote
        self.quotes: dict[tuple[str, str], BookQuote] = {}
        self._stop_event = asyncio.Event()
        self._next_id = 1

    def stop(self) -> None:
        self._stop_event.set()

    def set_position_markets(self, markets: set[tuple[str, str]]) -> None:
        self._desired_markets = set(self._default_markets) | set(markets)

    async def _sync_subscriptions(self, ws: Any) -> None:
        missing = self._desired_markets - self._subscribed_markets
        if not missing:
            return
        by_provider: dict[str, list[str]] = {}
        for provider, coin in sorted(missing):
            by_provider.setdefault(provider, []).append(coin)
        for provider, coins in by_provider.items():
            # Respect 32-symbol subscription bound
            for i in range(0, len(coins), 32):
                batch = coins[i : i + 32]
                sub_id = self._next_id
                self._next_id += 1
                await ws.send(
                    json.dumps(
                        {
                            "op": "sub",
                            "id": sub_id,
                            "channel": "books",
                            "payload": {"symbols": batch, "providers": [provider]},
                        }
                    )
                )
                for c in batch:
                    self._subscribed_markets.add((provider, c))

    def _handle_frame(self, frame: dict[str, Any]) -> None:
        op = frame.get("op")
        if op == "events":
            for ev in frame.get("events") or []:
                if not isinstance(ev, dict):
                    continue
                if ev.get("bids") is not None and ev.get("asks") is not None:
                    quote = BookQuote.from_book_event(ev)
                    if quote is not None:
                        self.quotes[(quote.provider, quote.coin)] = quote
                        self._stats.market_frames += 1
                        self._stats.last_book_ts_ms = quote.timestamp_ms
                        if self._on_quote:
                            self._on_quote(quote)
        elif op in ("sub_err", "err"):
            logger.warning("Market stream error frame: %s", frame.get("error"))

    async def run(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                # permessage-deflate is enabled by default in websockets (required by MFP)
                async with websockets.connect(
                    self._url,
                    additional_headers={"Authorization": f"Bearer {self._api_key}"},
                    ping_interval=25,
                    ping_timeout=20,
                    close_timeout=5,
                ) as ws:
                    self._stats.market_connected = True
                    self._subscribed_markets.clear()
                    backoff = 1.0
                    last_app_ping = time.monotonic()

                    await self._sync_subscriptions(ws)

                    while not self._stop_event.is_set():
                        await self._sync_subscriptions(ws)
                        now_m = time.monotonic()
                        if now_m - last_app_ping >= 30.0:
                            ping_id = self._next_id
                            self._next_id += 1
                            await ws.send(json.dumps({"op": "req", "id": ping_id, "method": "ping"}))
                            last_app_ping = now_m

                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="replace")
                        frame = json.loads(raw)
                        if isinstance(frame, dict):
                            if frame.get("op") == "draining":
                                logger.info("Market stream draining; rotating socket.")
                                break
                            self._handle_frame(frame)
            except asyncio.CancelledError:
                break
            except (ConnectionClosed, OSError, Exception) as exc:
                self._stats.market_connected = False
                if self._stop_event.is_set():
                    break
                self._stats.market_reconnects += 1
                delay = min(30.0, backoff) + random.uniform(0.1, 0.5)
                logger.warning("Market stream disconnected (%s); reconnecting in %.1fs", type(exc).__name__, delay)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                backoff = min(30.0, backoff * 2.0)
        self._stats.market_connected = False
