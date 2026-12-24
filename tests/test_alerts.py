import httpx
import pytest

from mfp_rule_guard.alerts import AlertDispatcher


@pytest.mark.asyncio
async def test_alert_deduplication_and_cooldown():
    posted = []

    def handler(req: httpx.Request) -> httpx.Response:
        posted.append(req.url.host)
        return httpx.Response(204)

    transport = httpx.MockTransport(handler)
    disp = AlertDispatcher(
        webhook_url="https://discord.com/api/webhooks/123/abc",
        cooldown_sec=60.0,
        transport=transport,
    )
    try:
        # First send goes through
        ok1 = await disp.send(key="warn:a1:DLL:50", severity="warn", title="DLL 50%", message="msg1", now=100.0)
        assert ok1 is True
        # Duplicate within cooldown is suppressed
        ok2 = await disp.send(key="warn:a1:DLL:50", severity="warn", title="DLL 50%", message="msg2", now=120.0)
        assert ok2 is False
        # Different key goes through
        ok3 = await disp.send(key="warn:a1:DLL:25", severity="warn", title="DLL 25%", message="msg3", now=125.0)
        assert ok3 is True
        # Same key after cooldown goes through
        ok4 = await disp.send(key="warn:a1:DLL:50", severity="warn", title="DLL 50%", message="msg4", now=170.0)
        assert ok4 is True
        # Force bypasses cooldown
        ok5 = await disp.send(key="warn:a1:DLL:50", severity="critical", title="Breach", message="msg5", force=True, now=171.0)
        assert ok5 is True
        assert len(posted) == 4
    finally:
        await disp.aclose()
