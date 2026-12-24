from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal

Environment = Literal["sandbox", "live"]

REST_BASE_URLS: dict[Environment, str] = {
    "live": "https://developers.myfundedperpetuals.com",
    "sandbox": "https://sandbox.myfundedperpetuals.com",
}

ACCOUNT_STREAM_URLS: dict[Environment, str] = {
    "live": "wss://account-stream.myfundedperpetuals.com/v1/stream",
    "sandbox": "wss://account-stream.myfundedperpetuals.com/v1/sandbox/stream",
}

MARKET_STREAM_URL = "wss://api-stream.myfundedperpetuals.com/v1/market-data"

VALID_LOCKOUT_DURATIONS = (
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "8h",
    "12h",
    "24h",
    "next_midnight_et",
)


def infer_env_from_key(api_key: str) -> Environment | None:
    if api_key.startswith("fp_test_"):
        return "sandbox"
    if api_key.startswith("fp_live_"):
        return "live"
    return None


@dataclass(slots=True)
class GuardConfig:
    api_key: str = field(repr=False)
    env: Environment = "sandbox"
    account_id: str | None = None
    auto_protect: bool = False
    dry_run: bool = False
    dll_buffer_pct: float = 10.0
    dd_buffer_pct: float = 10.0
    warn_pcts: tuple[float, ...] = (50.0, 25.0)
    lockout_on_flatten: bool = False
    lockout_duration: str = "next_midnight_et"
    news_guard: bool = True
    news_lead_min: int = 10
    news_flatten: bool = False
    webhook_url: str | None = None
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = None
    alert_cooldown_sec: float = 300.0
    duration_sec: float | None = None
    once: bool = False

    def __post_init__(self) -> None:
        if not self.api_key or not self.api_key.strip():
            raise ValueError("MFP_API_KEY is required (set environment variable MFP_API_KEY).")
        self.api_key = self.api_key.strip()
        inferred = infer_env_from_key(self.api_key)
        if inferred and inferred != self.env:
            raise ValueError(
                f"API key prefix matches {inferred!r}, but env is set to {self.env!r}."
            )
        if not (0.0 < self.dll_buffer_pct < 100.0):
            raise ValueError("dll_buffer_pct must be between 0 and 100.")
        if not (0.0 < self.dd_buffer_pct < 100.0):
            raise ValueError("dd_buffer_pct must be between 0 and 100.")
        if self.lockout_duration not in VALID_LOCKOUT_DURATIONS:
            raise ValueError(
                f"lockout_duration must be one of {VALID_LOCKOUT_DURATIONS}."
            )
        self.warn_pcts = tuple(sorted({float(p) for p in self.warn_pcts}, reverse=True))

    @property
    def rest_base_url(self) -> str:
        return REST_BASE_URLS[self.env]

    @property
    def account_stream_url(self) -> str:
        return ACCOUNT_STREAM_URLS[self.env]

    @property
    def market_stream_url(self) -> str:
        return MARKET_STREAM_URL

    @classmethod
    def from_env(
        cls,
        *,
        env: str | None = None,
        account_id: str | None = None,
        auto_protect: bool = False,
        dry_run: bool = False,
        dll_buffer_pct: float = 10.0,
        dd_buffer_pct: float = 10.0,
        warn_pcts: tuple[float, ...] = (50.0, 25.0),
        lockout_on_flatten: bool = False,
        lockout_duration: str = "next_midnight_et",
        news_guard: bool = True,
        news_lead_min: int = 10,
        news_flatten: bool = False,
        webhook_url: str | None = None,
        duration_sec: float | None = None,
        once: bool = False,
    ) -> GuardConfig:
        api_key = os.environ.get("MFP_API_KEY", "").strip()
        raw_env = (env or os.environ.get("MFP_ENV", "")).strip().lower()
        if not raw_env:
            inferred = infer_env_from_key(api_key)
            raw_env = inferred or "sandbox"
        if raw_env not in ("sandbox", "live"):
            raise ValueError(f"MFP_ENV must be 'sandbox' or 'live', got {raw_env!r}.")
        return cls(
            api_key=api_key,
            env=raw_env,  # type: ignore[arg-type]
            account_id=account_id or os.environ.get("MFP_ACCOUNT_ID") or None,
            auto_protect=auto_protect,
            dry_run=dry_run,
            dll_buffer_pct=dll_buffer_pct,
            dd_buffer_pct=dd_buffer_pct,
            warn_pcts=warn_pcts,
            lockout_on_flatten=lockout_on_flatten,
            lockout_duration=lockout_duration,
            news_guard=news_guard,
            news_lead_min=news_lead_min,
            news_flatten=news_flatten,
            webhook_url=webhook_url or os.environ.get("MFP_WEBHOOK_URL") or None,
            telegram_bot_token=os.environ.get("MFP_TELEGRAM_BOT_TOKEN") or None,
            telegram_chat_id=os.environ.get("MFP_TELEGRAM_CHAT_ID") or None,
            duration_sec=duration_sec,
            once=once,
        )
