from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True, slots=True)
class NewsEvent:
    id: str
    source: str
    title: str
    scope: str
    impact: str | None
    payout_restricted: bool
    scheduled_at_ms: int | None
    window_start_ms: int
    window_end_ms: int
    precision: str = "exact"
    symbol: str | None = None

    @property
    def effective_time_ms(self) -> int:
        return self.scheduled_at_ms if self.scheduled_at_ms is not None else self.window_start_ms

    @property
    def window_start_utc(self) -> datetime:
        return datetime.fromtimestamp(self.window_start_ms / 1000.0, tz=timezone.utc)

    @property
    def window_end_utc(self) -> datetime:
        return datetime.fromtimestamp(self.window_end_ms / 1000.0, tz=timezone.utc)

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> NewsEvent:
        sched = raw.get("scheduled_at")
        return cls(
            id=str(raw["id"]),
            source=str(raw.get("source", "")),
            title=str(raw.get("title", "")),
            scope=str(raw.get("scope", "")),
            impact=str(raw["impact"]) if raw.get("impact") is not None else None,
            payout_restricted=bool(raw.get("payout_restricted", False)),
            scheduled_at_ms=int(sched) if sched is not None else None,
            window_start_ms=int(raw["window_start"]),
            window_end_ms=int(raw["window_end"]),
            precision=str(raw.get("precision", "exact")),
            symbol=str(raw["symbol"]) if raw.get("symbol") is not None else None,
        )


@dataclass(frozen=True, slots=True)
class NewsEvaluation:
    active_restricted: tuple[NewsEvent, ...]
    upcoming_restricted: tuple[NewsEvent, ...]
    next_restricted: NewsEvent | None
    minutes_to_next: float | None

    @property
    def in_restricted_window(self) -> bool:
        return len(self.active_restricted) > 0

    @property
    def warning_active(self) -> bool:
        return len(self.active_restricted) > 0 or len(self.upcoming_restricted) > 0


class NewsGuard:
    """Tracks MFP economic calendar payout_restricted (±2 min funded) windows."""

    def __init__(self, *, lead_minutes: int = 10, refresh_interval_sec: float = 1800.0) -> None:
        self._lead_ms = max(0, lead_minutes) * 60_000
        self._refresh_interval_sec = max(300.0, refresh_interval_sec)
        self._events: list[NewsEvent] = []
        self._last_refresh_monotonic: float = 0.0
        self._generated_at_ms: int | None = None

    @property
    def events(self) -> list[NewsEvent]:
        return list(self._events)

    @property
    def restricted_events(self) -> list[NewsEvent]:
        return [e for e in self._events if e.payout_restricted]

    def needs_refresh(self, now_monotonic: float | None = None) -> bool:
        if self._last_refresh_monotonic == 0.0:
            return True
        now_m = now_monotonic if now_monotonic is not None else time.monotonic()
        return (now_m - self._last_refresh_monotonic) >= self._refresh_interval_sec

    def load_calendar(self, calendar_payload: dict[str, Any], *, now_monotonic: float | None = None) -> int:
        raw_events = calendar_payload.get("events") or []
        parsed = [NewsEvent.from_api(e) for e in raw_events]
        parsed.sort(key=lambda e: e.window_start_ms)
        self._events = parsed
        gen = calendar_payload.get("generated_at")
        self._generated_at_ms = int(gen) if gen is not None else None
        self._last_refresh_monotonic = now_monotonic if now_monotonic is not None else time.monotonic()
        return len(self._events)

    def evaluate(self, *, now_ms: int | None = None) -> NewsEvaluation:
        ts = now_ms if now_ms is not None else int(time.time() * 1000)
        active: list[NewsEvent] = []
        upcoming: list[NewsEvent] = []
        next_event: NewsEvent | None = None

        for ev in self._events:
            if not ev.payout_restricted:
                continue
            if ev.window_start_ms <= ts <= ev.window_end_ms:
                active.append(ev)
            elif ev.window_start_ms > ts:
                if next_event is None:
                    next_event = ev
                if (ev.window_start_ms - ts) <= self._lead_ms:
                    upcoming.append(ev)

        minutes_to_next: float | None = None
        if active:
            minutes_to_next = 0.0
        elif next_event is not None:
            minutes_to_next = (next_event.window_start_ms - ts) / 60_000.0

        return NewsEvaluation(
            active_restricted=tuple(active),
            upcoming_restricted=tuple(upcoming),
            next_restricted=next_event,
            minutes_to_next=minutes_to_next,
        )

    def upcoming_restricted_list(
        self, *, now_ms: int | None = None, limit: int = 15, include_all: bool = False
    ) -> list[NewsEvent]:
        ts = now_ms if now_ms is not None else int(time.time() * 1000)
        items = [
            ev
            for ev in self._events
            if ev.window_end_ms >= ts and (include_all or ev.payout_restricted)
        ]
        return items[:limit]
