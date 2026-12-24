from __future__ import annotations

import asyncio
import logging
import random
import uuid
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class MFPApiError(RuntimeError):
    """Structured error from the MyFundedPerpetuals REST API."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        request_id: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.request_id = request_id
        super().__init__(f"MFP API {status_code} ({code}): {message} [req={request_id}]")


class MFPRestClient:
    """Async REST v1 client with 429/503 exponential backoff + jitter and UUID4 idempotency."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_sec: float = 15.0,
        max_retries: int = 4,
        base_backoff_sec: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._base_backoff_sec = base_backoff_sec
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout_sec,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "User-Agent": "mfp-rule-guard/0.1.0",
            },
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> MFPRestClient:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    def _compute_delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                parsed = float(retry_after)
                if parsed > 0:
                    return min(parsed, 60.0) + random.uniform(0.05, 0.25)
            except ValueError:
                pass
        cap = min(30.0, self._base_backoff_sec * (2**attempt))
        return random.uniform(cap * 0.5, cap)

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotent: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        idem_key = idempotency_key or (str(uuid.uuid4()) if idempotent else None)
        if idem_key:
            headers["Idempotency-Key"] = idem_key
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                resp = await self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise
                delay = self._compute_delay(attempt, None)
                logger.warning("REST transport error on %s %s; retrying in %.2fs", method, path, delay)
                await asyncio.sleep(delay)
                continue

            # 202 Accepted on bounded cancel-all / close-all: resume with SAME idempotency key
            if resp.status_code == 202 and idem_key and attempt < self._max_retries:
                delay = self._compute_delay(attempt, resp.headers.get("Retry-After"))
                logger.info("REST 202 partial slice on %s %s; resuming in %.2fs", method, path, delay)
                await asyncio.sleep(delay)
                continue

            if resp.status_code in (429, 500, 503) and attempt < self._max_retries:
                delay = self._compute_delay(attempt, resp.headers.get("Retry-After"))
                logger.warning(
                    "REST %s on %s %s; backing off %.2fs (attempt %d/%d)",
                    resp.status_code,
                    method,
                    path,
                    delay,
                    attempt + 1,
                    self._max_retries,
                )
                await asyncio.sleep(delay)
                continue

            if resp.status_code >= 400:
                code = "http_error"
                msg = resp.text[:300]
                req_id = resp.headers.get("X-Request-Id")
                try:
                    payload = resp.json()
                    err = payload.get("error") or {}
                    code = str(err.get("code", code))
                    msg = str(err.get("message", msg))
                    req_id = err.get("request_id") or req_id
                except Exception:
                    pass
                raise MFPApiError(resp.status_code, code, msg, req_id)

            return resp.json() if resp.content else {}

        if last_exc:
            raise last_exc
        raise RuntimeError(f"Exhausted retries for {method} {path}")

    # --- Read endpoints ---

    async def list_accounts(self) -> list[dict[str, Any]]:
        payload = await self.request("GET", "/v1/accounts")
        data = payload.get("data", payload)
        return list(data) if isinstance(data, list) else []

    async def get_account(self, account_id: str) -> dict[str, Any]:
        payload = await self.request("GET", f"/v1/accounts/{account_id}")
        return dict(payload.get("data", payload))

    async def list_positions(self, account_id: str | None = None) -> list[dict[str, Any]]:
        params = {"account_id": account_id} if account_id else None
        payload = await self.request("GET", "/v1/positions", params=params)
        data = payload.get("data", payload)
        return list(data) if isinstance(data, list) else []

    async def list_orders(self, account_id: str | None = None) -> list[dict[str, Any]]:
        params = {"account_id": account_id} if account_id else None
        payload = await self.request("GET", "/v1/orders", params=params)
        data = payload.get("data", payload)
        return list(data) if isinstance(data, list) else []

    async def get_economic_calendar(self, earnings_symbol: str | None = None) -> dict[str, Any]:
        params = {"earnings_symbol": earnings_symbol} if earnings_symbol else None
        payload = await self.request("GET", "/v1/economic-calendar", params=params)
        return dict(payload.get("data", payload))

    async def list_trader_lockouts(self) -> list[dict[str, Any]]:
        payload = await self.request("GET", "/v1/trader-lockout")
        data = payload.get("data", payload)
        return list(data) if isinstance(data, list) else []

    # --- Write endpoints (trade scope required) ---

    async def cancel_all_orders(
        self, account_id: str, *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/v1/accounts/{account_id}/cancel-all-orders",
            idempotent=True,
            idempotency_key=idempotency_key,
        )

    async def close_position_market(
        self,
        position_id: str,
        *,
        expected_price: float,
        size: float | None = None,
        slippage_tolerance_bps: float | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "type": "market",
            "expected_price": expected_price,
        }
        if size is not None:
            body["size"] = size
        if slippage_tolerance_bps is not None:
            body["slippage_tolerance_bps"] = slippage_tolerance_bps
        return await self.request(
            "POST",
            f"/v1/positions/{position_id}/close",
            json_body=body,
            idempotent=True,
            idempotency_key=idempotency_key,
        )

    async def close_all_positions(
        self, account_id: str, *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/v1/accounts/{account_id}/close-all-positions",
            idempotent=True,
            idempotency_key=idempotency_key,
        )

    async def start_trader_lockout(
        self,
        account_ids: list[str],
        *,
        duration: str = "next_midnight_et",
        close_trades_first: bool = False,
    ) -> dict[str, Any]:
        body = {
            "account_ids": account_ids,
            "duration": duration,
            "acknowledged": True,
            "close_trades_first": close_trades_first,
        }
        return await self.request("POST", "/v1/trader-lockout", json_body=body)
