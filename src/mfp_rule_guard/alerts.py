from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AlertRecord:
    key: str
    severity: str
    title: str
    message: str
    sent_at: float
    dispatched: bool


class AlertDispatcher:
    """Discord & Telegram webhook notifier with cooldown-based deduplication."""

    def __init__(
        self,
        *,
        webhook_url: str | None = None,
        telegram_bot_token: str | None = None,
        telegram_chat_id: str | None = None,
        cooldown_sec: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._webhook_url = webhook_url
        self._tg_token = telegram_bot_token
        self._tg_chat_id = telegram_chat_id
        self._cooldown_sec = max(0.0, cooldown_sec)
        self._last_sent: dict[str, float] = {}
        self._history: list[AlertRecord] = []
        self._client = httpx.AsyncClient(timeout=10.0, transport=transport)

    @property
    def history(self) -> list[AlertRecord]:
        return list(self._history)

    @property
    def has_remote_target(self) -> bool:
        return bool(self._webhook_url or (self._tg_token and self._tg_chat_id))

    async def aclose(self) -> None:
        await self._client.aclose()

    def should_send(self, key: str, *, now: float | None = None) -> bool:
        ts = now if now is not None else time.monotonic()
        last = self._last_sent.get(key)
        if last is None:
            return True
        return (ts - last) >= self._cooldown_sec

    async def send(
        self,
        *,
        key: str,
        severity: str,
        title: str,
        message: str,
        force: bool = False,
        now: float | None = None,
    ) -> bool:
        ts = now if now is not None else time.monotonic()
        if not force and not self.should_send(key, now=ts):
            return False

        self._last_sent[key] = ts
        dispatched = False
        formatted = f"[{severity.upper()}] {title}\n{message}"

        if self._webhook_url:
            try:
                resp = await self._client.post(
                    self._webhook_url,
                    json={"content": formatted},
                )
                if resp.status_code < 400:
                    dispatched = True
                else:
                    logger.warning("Webhook returned HTTP %s", resp.status_code)
            except Exception as exc:
                logger.warning("Webhook dispatch failed: %s", type(exc).__name__)

        if self._tg_token and self._tg_chat_id:
            try:
                url = f"https://api.telegram.org/bot{self._tg_token}/sendMessage"
                resp = await self._client.post(
                    url,
                    json={"chat_id": self._tg_chat_id, "text": formatted},
                )
                if resp.status_code < 400:
                    dispatched = True
                else:
                    logger.warning("Telegram returned HTTP %s", resp.status_code)
            except Exception as exc:
                logger.warning("Telegram dispatch failed: %s", type(exc).__name__)

        self._history.append(
            AlertRecord(
                key=key,
                severity=severity,
                title=title,
                message=message,
                sent_at=ts,
                dispatched=dispatched,
            )
        )
        return True
