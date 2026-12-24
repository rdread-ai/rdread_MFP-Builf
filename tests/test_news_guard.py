from mfp_rule_guard.news_guard import NewsGuard


def _sample_calendar(now_ms: int) -> dict:
    return {
        "generated_at": now_ms,
        "truncated": False,
        "sources": [],
        "events": [
            {
                "id": "ev_non_restricted",
                "source": "investing.com",
                "title": "Minor Speech",
                "scope": "macro_us",
                "impact": "high",
                "payout_restricted": False,
                "scheduled_at": now_ms + 60_000,
                "window_start": now_ms - 60_000,
                "window_end": now_ms + 180_000,
                "precision": "exact",
            },
            {
                "id": "ev_upcoming",
                "source": "investing.com",
                "title": "Nonfarm Payrolls",
                "scope": "macro_us",
                "impact": "high",
                "payout_restricted": True,
                "scheduled_at": now_ms + 7 * 60_000,
                "window_start": now_ms + 5 * 60_000,
                "window_end": now_ms + 9 * 60_000,
                "precision": "exact",
            },
            {
                "id": "ev_later",
                "source": "eia.gov",
                "title": "Crude Oil Inventories",
                "scope": "eia_petroleum",
                "impact": "high",
                "payout_restricted": True,
                "scheduled_at": now_ms + 120 * 60_000,
                "window_start": now_ms + 118 * 60_000,
                "window_end": now_ms + 122 * 60_000,
                "precision": "exact",
            },
        ],
    }


def test_news_guard_upcoming_and_ignores_non_restricted():
    now_ms = 1_766_600_000_000
    guard = NewsGuard(lead_minutes=10)
    count = guard.load_calendar(_sample_calendar(now_ms), now_monotonic=100.0)
    assert count == 3
    assert len(guard.restricted_events) == 2

    ev = guard.evaluate(now_ms=now_ms)
    assert ev.in_restricted_window is False
    assert ev.warning_active is True
    assert [e.id for e in ev.upcoming_restricted] == ["ev_upcoming"]
    assert ev.next_restricted is not None
    assert ev.next_restricted.id == "ev_upcoming"
    assert ev.minutes_to_next == 5.0


def test_news_guard_active_window_detection():
    now_ms = 1_766_600_000_000
    guard = NewsGuard(lead_minutes=10)
    guard.load_calendar(_sample_calendar(now_ms), now_monotonic=100.0)

    ev_active = guard.evaluate(now_ms=now_ms + 6 * 60_000)
    assert ev_active.in_restricted_window is True
    assert [e.id for e in ev_active.active_restricted] == ["ev_upcoming"]
    assert ev_active.minutes_to_next == 0.0


def test_news_guard_refresh_interval():
    guard = NewsGuard(lead_minutes=10, refresh_interval_sec=1800.0)
    assert guard.needs_refresh(now_monotonic=0.0) is True
    guard.load_calendar({"events": []}, now_monotonic=100.0)
    assert guard.needs_refresh(now_monotonic=1000.0) is False
    assert guard.needs_refresh(now_monotonic=1950.0) is True
