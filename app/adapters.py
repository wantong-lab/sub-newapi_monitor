from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from app.database import Site


@dataclass(frozen=True)
class BalanceResult:
    balance_value: float | None
    balance_unit: str
    status: str
    raw_summary: str = ""
    error_message: str = ""


class BaseAdapter:
    def __init__(self, timeout_seconds: float = 12.0):
        self.timeout_seconds = timeout_seconds

    async def collect(
        self,
        site: Site,
        api_key: str,
    ) -> BalanceResult:
        raise NotImplementedError

    def _url(self, site: Site, path: str) -> str:
        return site.base_url.rstrip("/") + path

    def _headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}

    async def _models_health(self, site: Site, api_key: str) -> BalanceResult:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.get(
                    self._url(site, "/v1/models"),
                    headers=self._headers(api_key),
                )
            if response.status_code in {401, 403}:
                return BalanceResult(
                    None,
                    "",
                    "auth_failed",
                    error_message=f"/v1/models 返回 {response.status_code}",
                )
            if response.status_code >= 500:
                return BalanceResult(
                    None,
                    "",
                    "unreachable",
                    error_message=f"/v1/models 返回 {response.status_code}",
                )
            if response.is_success:
                return BalanceResult(
                    None,
                    "",
                    "unknown",
                    raw_summary="/v1/models 可用，但没有可读取的余额字段",
                )
            return BalanceResult(
                None,
                "",
                "error",
                error_message=f"/v1/models 返回 {response.status_code}",
            )
        except httpx.RequestError as exc:
            return BalanceResult(None, "", "unreachable", error_message=str(exc))


class NewApiAdapter(BaseAdapter):
    async def collect(
        self,
        site: Site,
        api_key: str,
    ) -> BalanceResult:
        quota_per_unit = await self._quota_per_unit(site)
        usage = await self._collect_token_usage(site, api_key, quota_per_unit)
        if usage:
            return usage

        user_self = await self._collect_user_self(site, api_key)
        if user_self:
            return user_self

        return await self._models_health(site, api_key)

    async def _collect_user_self(self, site: Site, api_key: str) -> BalanceResult | None:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.get(
                    self._url(site, "/api/user/self"),
                    headers={
                        **self._headers(api_key),
                        "Content-Type": "application/json",
                        "User-Agent": "channel-balance-monitor/1.0",
                    },
                )
        except httpx.RequestError:
            return None

        if response.status_code in {401, 403}:
            return BalanceResult(
                None,
                "",
                "auth_failed",
                error_message=f"/api/user/self 返回 {response.status_code}",
            )
        if not response.is_success:
            return None
        try:
            body = response.json()
        except json.JSONDecodeError:
            return None
        return _parse_user_self_balance(body)

    async def _collect_token_usage(
        self,
        site: Site,
        api_key: str,
        quota_per_unit: float,
    ) -> BalanceResult | None:
        return await self._collect_usage_paths(
            site,
            api_key,
            ("/api/usage/token/", "/api/usage/token"),
            quota_per_unit=quota_per_unit,
        )

    async def _collect_v1_usage(self, site: Site, api_key: str) -> BalanceResult | None:
        return await self._collect_usage_paths(
            site,
            api_key,
            ("/v1/usage",),
            quota_per_unit=None,
        )

    async def _collect_usage_paths(
        self,
        site: Site,
        api_key: str,
        paths: tuple[str, ...],
        *,
        quota_per_unit: float | None,
    ) -> BalanceResult | None:
        last_unknown: BalanceResult | None = None
        for path in paths:
            try:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    response = await client.get(
                        self._url(site, path),
                        headers=self._headers(api_key),
                    )
            except httpx.RequestError:
                continue

            if response.status_code in {401, 403}:
                return BalanceResult(
                    None,
                    "",
                    "auth_failed",
                    error_message=f"{path} 返回 {response.status_code}",
                )
            if response.status_code in {404, 405} or response.status_code >= 500:
                continue

            parsed = self._parse_usage_response(
                response,
                quota_per_unit=quota_per_unit,
            )
            if parsed:
                return parsed
            error_message = _response_error_message(response)
            if error_message:
                return BalanceResult(None, "", "auth_failed", error_message=error_message)
            if response.is_success:
                last_unknown = BalanceResult(
                    None,
                    "",
                    "unknown",
                    raw_summary=f"{path} 可用，但没有可读取的余额字段",
                )
                continue
            return BalanceResult(
                None,
                "",
                "error",
                error_message=f"{path} 返回 {response.status_code}",
            )
        return last_unknown

    async def _quota_per_unit(self, site: Site) -> float:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.get(self._url(site, "/api/status"))
            if not response.is_success:
                return 500000
            body = response.json()
        except (httpx.RequestError, json.JSONDecodeError):
            return 500000
        data = _unwrap_data(body)
        if not isinstance(data, dict):
            return 500000
        value = _first_number(data, ("quota_per_unit",))
        return value if value and value > 0 else 500000

    def _parse_usage_response(
        self,
        response: httpx.Response,
        *,
        quota_per_unit: float | None = None,
    ) -> BalanceResult | None:
        if not response.is_success:
            return None
        try:
            body = response.json()
        except json.JSONDecodeError:
            return None
        data = _unwrap_data(body)
        if not isinstance(data, dict):
            return None

        value = _first_number(
            data,
            (
                "available_quota",
                "remain_quota",
                "remaining_quota",
                "quota_available",
                "total_available",
                "available",
                "balance",
                "quota",
            ),
        )
        used = _first_number(data, ("used_quota", "quota_used", "used", "total_used"))
        granted = _first_number(
            data,
            ("total_quota", "quota_granted", "granted_quota", "total_granted"),
        )
        unlimited = bool(data.get("unlimited_quota") or data.get("unlimited"))

        if value is None and unlimited:
            return BalanceResult(
                None,
                "quota",
                "ok",
                raw_summary="无限额度",
            )
        if value is None:
            return None

        display_value = value / quota_per_unit if quota_per_unit else value
        display_used = used / quota_per_unit if quota_per_unit and used is not None else used
        display_granted = (
            granted / quota_per_unit if quota_per_unit and granted is not None else granted
        )

        prefix = "令牌额度" if quota_per_unit else "剩余"
        parts = [f"{prefix} {display_value:g}"]
        if display_used is not None:
            parts.append(f"已用 {display_used:g}")
        if display_granted is not None:
            parts.append(f"总额 {display_granted:g}")
        if data.get("expires_at") or data.get("expired_time"):
            parts.append(f"过期 {data.get('expires_at') or data.get('expired_time')}")

        return BalanceResult(
            balance_value=display_value,
            balance_unit="",
            status="ok",
            raw_summary="；".join(parts),
        )


class Sub2Adapter(BaseAdapter):
    async def collect(
        self,
        site: Site,
        api_key: str,
    ) -> BalanceResult:
        usage = await NewApiAdapter(self.timeout_seconds)._collect_v1_usage(site, api_key)
        if usage:
            return usage

        api_usage = await self._collect_api_usage(site, api_key)
        if api_usage:
            return api_usage

        health = await self._models_health(site, api_key)
        if health.status == "unknown":
            return BalanceResult(
                None,
                "",
                "unknown",
                raw_summary="API Key 可用；已尝试 /v1/usage 和 /api/usage 但未返回可解析余额",
            )
        return health

    async def _collect_api_usage(self, site: Site, api_key: str) -> BalanceResult | None:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    self._url(site, "/api/usage"),
                    headers={
                        **self._headers(api_key),
                        "Content-Type": "application/json",
                        "User-Agent": "channel-balance-monitor/1.0",
                    },
                )
        except httpx.RequestError:
            return None

        if response.status_code in {401, 403}:
            return BalanceResult(
                None,
                "",
                "auth_failed",
                error_message=f"/api/usage 返回 {response.status_code}",
            )
        if response.status_code in {404, 405} or response.status_code >= 500:
            return None

        parsed = NewApiAdapter(self.timeout_seconds)._parse_usage_response(response)
        if parsed:
            return parsed
        if response.is_success:
            return BalanceResult(
                None,
                "",
                "unknown",
                raw_summary="/api/usage 可用，但没有可读取的余额字段",
            )
        return BalanceResult(
            None,
            "",
            "error",
            error_message=f"/api/usage 返回 {response.status_code}",
        )


def get_adapter(site_type: str, timeout_seconds: float = 12.0) -> BaseAdapter:
    if site_type == "newapi":
        return NewApiAdapter(timeout_seconds)
    if site_type == "sub2":
        return Sub2Adapter(timeout_seconds)
    raise ValueError(f"Unsupported site type: {site_type}")


def _unwrap_data(body: Any) -> Any:
    if isinstance(body, dict):
        if body.get("success") is False:
            return None
        if body.get("code") is False:
            return None
        if "data" in body:
            return body["data"]
    return body


def _response_error_message(response: httpx.Response) -> str:
    if not response.is_success:
        return ""
    try:
        body = response.json()
    except json.JSONDecodeError:
        return ""
    if not isinstance(body, dict):
        return ""
    failed = body.get("success") is False or body.get("code") is False
    if not failed:
        return ""
    message = body.get("message") or body.get("error") or body.get("msg")
    if isinstance(message, dict):
        message = message.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    return "接口返回失败"


def _first_number(data: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                continue
    return None


def _parse_user_self_balance(
    body: Any,
    *,
    quota_per_unit: float = 500000,
) -> BalanceResult | None:
    data = _unwrap_data(body)
    if not isinstance(data, dict):
        return None

    quota = _first_number(data, ("quota", "remain_quota", "remaining_quota", "balance"))
    used = _first_number(data, ("used_quota", "quota_used", "used"))
    group = data.get("group")

    if quota is None:
        return None

    # New API / Sub2API-compatible deployments commonly store quota in internal
    # units where 500000 equals 1 USD. This matches CC Switch's NewAPI usage
    # template and keeps the displayed value aligned with those clients.
    remaining_usd = quota / quota_per_unit
    used_usd = used / quota_per_unit if used is not None else None
    total_usd = remaining_usd + used_usd if used_usd is not None else None

    parts = [f"账户余额 {remaining_usd:g}"]
    if used_usd is not None:
        parts.append(f"历史消耗 {used_usd:g}")
    if total_usd is not None:
        parts.append(f"总额 {total_usd:g}")
    if isinstance(group, str) and group.strip():
        parts.append(f"分组 {group.strip()}")

    return BalanceResult(
        balance_value=remaining_usd,
        balance_unit="",
        status="ok",
        raw_summary="；".join(parts),
    )
