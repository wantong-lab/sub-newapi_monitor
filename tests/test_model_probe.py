import httpx
import pytest

from app.database import ModelProbeConfig, Site
from app.model_probe import ModelProbeClient

REAL_ASYNC_CLIENT = httpx.AsyncClient


def make_site() -> Site:
    return Site(
        id=1,
        name="site",
        type="newapi",
        base_url="https://example.test",
        api_key_encrypted="encrypted",
        refresh_interval_minutes=30,
        enabled=True,
        notes="",
        created_at="now",
        updated_at="now",
    )


def make_config(model_name: str = "gpt-test") -> ModelProbeConfig:
    return ModelProbeConfig(
        id=1,
        model_name=model_name,
        group_name="default",
        site_id=1,
        rate_label="0.1x",
        api_key_encrypted="",
        enabled=True,
        sort_order=100,
        created_at="now",
        updated_at="now",
    )


class MockAsyncClient:
    def __init__(self, handler, **kwargs):
        self._client = REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    async def __aenter__(self):
        return self._client

    async def __aexit__(self, exc_type, exc, tb):
        await self._client.aclose()


@pytest.mark.asyncio
async def test_model_probe_stream_success(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "gpt-test"}]})
        assert request.url.path == "/v1/chat/completions"
        assert request.method == "POST"
        body = httpx.Response(200, content=request.content).json()
        assert body["model"] == "gpt-test"
        assert body["stream"] is True
        return httpx.Response(200, text="data: {\"choices\":[{\"delta\":{\"content\":\"p\"}}]}\n\n")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: MockAsyncClient(handler, **kwargs))
    result = await ModelProbeClient().probe(make_site(), "sk-test", make_config())
    assert result.status == "ok"
    assert result.first_token_latency_ms is not None
    assert result.ping_ms is not None


@pytest.mark.asyncio
async def test_model_probe_model_missing_skips_chat(monkeypatch):
    called_paths = []

    async def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        return httpx.Response(200, json={"data": [{"id": "other-model"}]})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: MockAsyncClient(handler, **kwargs))
    result = await ModelProbeClient().probe(make_site(), "sk-test", make_config())
    assert result.status == "model_missing"
    assert called_paths == ["/v1/models"]


@pytest.mark.asyncio
async def test_model_probe_auth_failed(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: MockAsyncClient(handler, **kwargs))
    result = await ModelProbeClient().probe(make_site(), "sk-test", make_config())
    assert result.status == "auth_failed"


@pytest.mark.asyncio
async def test_model_probe_invalid_stream_is_error(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "gpt-test"}]})
        return httpx.Response(200, text="\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: MockAsyncClient(handler, **kwargs))
    result = await ModelProbeClient().probe(make_site(), "sk-test", make_config())
    assert result.status == "error"


@pytest.mark.asyncio
async def test_model_probe_unreachable(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: MockAsyncClient(handler, **kwargs))
    result = await ModelProbeClient().probe(make_site(), "sk-test", make_config())
    assert result.status == "unreachable"
