from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.database import ModelProbeConfig, Site


@dataclass(frozen=True)
class ModelProbeResult:
    first_token_latency_ms: int | None
    ping_ms: int | None
    status: str
    error_message: str = ""


class ModelProbeClient:
    def __init__(self, timeout_seconds: float = 12.0):
        self.timeout_seconds = timeout_seconds

    async def probe(
        self,
        site: Site,
        api_key: str,
        config: ModelProbeConfig,
    ) -> ModelProbeResult:
        models_start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=True) as client:
                models_response = await client.get(
                    self._url(site, "/v1/models"),
                    headers=self._headers(api_key),
                )
                ping_ms = _elapsed_ms(models_start)
                model_status = self._check_models_response(models_response, config.model_name)
                if model_status:
                    return ModelProbeResult(
                        None,
                        ping_ms,
                        model_status[0],
                        model_status[1],
                    )
                return await self._probe_chat_stream(client, site, api_key, config, ping_ms)
        except httpx.TimeoutException as exc:
            return ModelProbeResult(None, None, "unreachable", str(exc))
        except httpx.RequestError as exc:
            return ModelProbeResult(None, None, "unreachable", str(exc))

    def _check_models_response(
        self,
        response: httpx.Response,
        model_name: str,
    ) -> tuple[str, str] | None:
        if response.status_code in {401, 403}:
            return ("auth_failed", f"/v1/models 返回 {response.status_code}")
        if response.status_code >= 500:
            return ("unreachable", f"/v1/models 返回 {response.status_code}")
        if not response.is_success:
            return ("error", f"/v1/models 返回 {response.status_code}")
        try:
            body = response.json()
        except json.JSONDecodeError:
            return ("error", "/v1/models 返回无法解析的 JSON")
        model_ids = _extract_model_ids(body)
        if model_ids and model_name not in model_ids:
            return ("model_missing", f"/v1/models 未包含 {model_name}")
        return None

    async def _probe_chat_stream(
        self,
        client: httpx.AsyncClient,
        site: Site,
        api_key: str,
        config: ModelProbeConfig,
        ping_ms: int,
    ) -> ModelProbeResult:
        started = time.perf_counter()
        try:
            async with client.stream(
                "POST",
                self._url(site, "/v1/chat/completions"),
                headers={**self._headers(api_key), "Content-Type": "application/json"},
                json={
                    "model": config.model_name,
                    "messages": [{"role": "user", "content": "ping"}],
                    "stream": True,
                    "max_tokens": 1,
                },
            ) as response:
                if response.status_code in {401, 403}:
                    return ModelProbeResult(None, ping_ms, "auth_failed", f"/v1/chat/completions 返回 {response.status_code}")
                if response.status_code >= 500:
                    return ModelProbeResult(None, ping_ms, "unreachable", f"/v1/chat/completions 返回 {response.status_code}")
                if not response.is_success:
                    return ModelProbeResult(None, ping_ms, "error", f"/v1/chat/completions 返回 {response.status_code}")
                async for line in response.aiter_lines():
                    if _is_useful_stream_line(line):
                        return ModelProbeResult(_elapsed_ms(started), ping_ms, "ok")
        except httpx.TimeoutException as exc:
            return ModelProbeResult(None, ping_ms, "unreachable", str(exc))
        except httpx.RequestError as exc:
            return ModelProbeResult(None, ping_ms, "unreachable", str(exc))
        return ModelProbeResult(None, ping_ms, "error", "stream 未返回有效内容")

    def _url(self, site: Site, path: str) -> str:
        return site.base_url.rstrip("/") + path

    def _headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}


def _elapsed_ms(started: float) -> int:
    return max(0, round((time.perf_counter() - started) * 1000))


def _extract_model_ids(body: Any) -> set[str]:
    data = body.get("data") if isinstance(body, dict) else body
    if not isinstance(data, list):
        return set()
    ids: set[str] = set()
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            ids.add(item["id"])
        elif isinstance(item, str):
            ids.add(item)
    return ids


def _is_useful_stream_line(line: str) -> bool:
    value = line.strip()
    if not value:
        return False
    if value.startswith(":"):
        return False
    if value.startswith("data:"):
        payload = value[5:].strip()
        return bool(payload and payload != "[DONE]")
    return True
