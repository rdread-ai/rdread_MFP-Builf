import httpx
import pytest

from mfp_rule_guard.rest import MFPApiError, MFPRestClient


@pytest.mark.asyncio
async def test_rest_retries_on_429_and_503():
    attempts = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert req.headers["Authorization"] == "Bearer fp_test_secret_value"
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"error": {"code": "rate_limited", "message": "slow down"}})
        if attempts == 2:
            return httpx.Response(503, json={"error": {"code": "unavailable", "message": "busy"}})
        return httpx.Response(200, json={"data": [{"id": "acct_1"}]})

    transport = httpx.MockTransport(handler)
    async with MFPRestClient(
        base_url="https://sandbox.myfundedperpetuals.com",
        api_key="fp_test_secret_value",
        base_backoff_sec=0.01,
        transport=transport,
    ) as client:
        accts = await client.list_accounts()
        assert accts == [{"id": "acct_1"}]
        assert attempts == 3


@pytest.mark.asyncio
async def test_rest_202_reuses_same_idempotency_key():
    idem_keys = []

    def handler(req: httpx.Request) -> httpx.Response:
        idem_keys.append(req.headers.get("Idempotency-Key"))
        if len(idem_keys) == 1:
            return httpx.Response(202, headers={"Retry-After": "0.01"}, json={"data": {"status": "partial"}})
        return httpx.Response(201, json={"data": {"status": "completed"}})

    transport = httpx.MockTransport(handler)
    async with MFPRestClient(
        base_url="https://sandbox.myfundedperpetuals.com",
        api_key="fp_test_secret_value",
        base_backoff_sec=0.01,
        transport=transport,
    ) as client:
        res = await client.cancel_all_orders("acct_1")
        assert res["data"]["status"] == "completed"
        assert len(idem_keys) == 2
        assert idem_keys[0] is not None
        assert idem_keys[0] == idem_keys[1]


@pytest.mark.asyncio
async def test_rest_error_envelope_does_not_leak_api_key():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-Request-Id": "req-123"},
            json={"error": {"code": "insufficient_scope", "message": "Read-only key cannot trade."}},
        )

    transport = httpx.MockTransport(handler)
    async with MFPRestClient(
        base_url="https://sandbox.myfundedperpetuals.com",
        api_key="fp_test_super_secret",
        transport=transport,
    ) as client:
        with pytest.raises(MFPApiError) as exc_info:
            await client.cancel_all_orders("acct_1")
        assert exc_info.value.status_code == 403
        assert exc_info.value.code == "insufficient_scope"
        assert "fp_test_super_secret" not in str(exc_info.value)
