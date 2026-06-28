from __future__ import annotations

import asyncio

from app.adapters import BalanceResult, get_adapter
from app.config import Settings
from app.database import Database, ModelProbeConfig, Site
from app.model_probe import ModelProbeClient, ModelProbeResult


async def collect_site(db: Database, settings: Settings, site: Site) -> BalanceResult:
    with_secret = db.get_site_with_secret(site.id)
    if not with_secret:
        raise KeyError(f"Site {site.id} not found")

    adapter = get_adapter(site.type, settings.request_timeout_seconds)
    result = await adapter.collect(
        with_secret.site,
        with_secret.api_key,
    )
    db.insert_snapshot(
        site_id=site.id,
        balance_value=result.balance_value,
        balance_unit=result.balance_unit,
        status=result.status,
        raw_summary=result.raw_summary,
        error_message=result.error_message,
    )
    return result


async def collect_due_sites(db: Database, settings: Settings) -> int:
    return await collect_sites(db, settings, list(db.due_sites()))


async def collect_all_enabled_sites(db: Database, settings: Settings) -> int:
    return await collect_sites(db, settings, db.list_sites(include_disabled=False))


async def collect_sites(db: Database, settings: Settings, sites: list[Site]) -> int:
    semaphore = asyncio.Semaphore(settings.refresh_concurrency)

    async def collect_one(site: Site) -> None:
        async with semaphore:
            await collect_site(db, settings, site)

    await asyncio.gather(*(collect_one(site) for site in sites))
    return len(sites)


async def probe_model_config(
    db: Database,
    settings: Settings,
    config: ModelProbeConfig,
) -> ModelProbeResult:
    with_secret = db.get_site_with_secret(config.site_id)
    if not with_secret:
        raise KeyError(f"Site {config.site_id} not found")
    client = ModelProbeClient(settings.request_timeout_seconds)
    api_key = db.get_model_probe_api_key(config) or with_secret.api_key
    result = await client.probe(with_secret.site, api_key, config)
    db.insert_model_probe_snapshot(
        config_id=config.id,
        first_token_latency_ms=result.first_token_latency_ms,
        ping_ms=result.ping_ms,
        status=result.status,
        error_message=result.error_message,
    )
    return result


async def probe_due_model_configs(db: Database, settings: Settings) -> int:
    return await probe_model_configs(db, settings, list(db.due_model_probe_configs()))


async def probe_all_enabled_model_configs(db: Database, settings: Settings) -> int:
    return await probe_model_configs(
        db,
        settings,
        db.list_model_probe_configs(include_disabled=False),
    )


async def probe_model_configs(
    db: Database,
    settings: Settings,
    configs: list[ModelProbeConfig],
) -> int:
    semaphore = asyncio.Semaphore(settings.refresh_concurrency)

    async def probe_one(config: ModelProbeConfig) -> None:
        async with semaphore:
            await probe_model_config(db, settings, config)

    await asyncio.gather(*(probe_one(config) for config in configs))
    return len(configs)
