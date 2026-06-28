import httpx
import pytest

from app.adapters import NewApiAdapter, Sub2Adapter
from app.database import Site

REAL_ASYNC_CLIENT = httpx.AsyncClient


def make_site(site_type: str = "newapi") -> Site:
    return Site(
        id=1,
        name="test",
        type=site_type,
        base_url="https://example.test",
        api_key_encrypted="encrypted",
        refresh_interval_minutes=30,
        enabled=True,
        notes="",
        created_at="now",
        updated_at="now",
    )


class MockAsyncClient:
    def __init__(self, handler):
        self._client = REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler))

    async def __aenter__(self):
        return self._client

    async def __aexit__(self, exc_type, exc, tb):
        await self._client.aclose()


@pytest.mark.asyncio
async def test_newapi_parses_usage_token(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"success": True, "data": {"quota_per_unit": 500000}})
        assert request.url.path == "/api/usage/token/"
        return httpx.Response(
            200,
            json={
                "code": True,
                "data": {
                    "expires_at": 0,
                    "name": "低价渠道",
                    "object": "token_usage",
                    "total_available": -17162453,
                    "total_granted": 735910,
                    "total_used": 17898363,
                    "unlimited_quota": True,
                },
                "message": "ok",
            },
        )

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: MockAsyncClient(handler))
    result = await NewApiAdapter().collect(make_site(), "sk-test")
    assert result.status == "ok"
    assert result.balance_value == -17162453 / 500000
    assert result.balance_unit == ""


@pytest.mark.asyncio
async def test_newapi_falls_back_to_models(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path in {"/api/usage/token", "/api/usage/token/", "/api/user/self"}:
            return httpx.Response(404, json={"message": "not found"})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(500)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: MockAsyncClient(handler))
    result = await NewApiAdapter().collect(make_site(), "sk-test")
    assert result.status == "unknown"
    assert "可用" in result.raw_summary


@pytest.mark.asyncio
async def test_sub2_parses_v1_usage(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/usage"
        return httpx.Response(
            200,
            json={
                "code": True,
                "data": {
                    "total_available": 22.96,
                    "total_granted": 29.0,
                    "total_used": 6.04,
                    "name": "default",
                },
                "message": "ok",
            },
        )

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: MockAsyncClient(handler))
    result = await Sub2Adapter().collect(make_site("sub2"), "sk-test")
    assert result.status == "ok"
    assert result.balance_value == 22.96
    assert result.balance_unit == ""


@pytest.mark.asyncio
async def test_sub2_parses_api_usage_balance(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/usage":
            return httpx.Response(
                200,
                json={"balance": 12.41256222, "daily_usage": []},
            )
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: MockAsyncClient(handler))
    result = await Sub2Adapter().collect(make_site("sub2"), "sk-test")
    assert result.status == "ok"
    assert result.balance_value == 12.41256222
    assert result.balance_unit == ""
