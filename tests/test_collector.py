import asyncio
import time

import pytest

from app.collector import collect_all_enabled_sites, probe_all_enabled_model_configs
from app.config import Settings
from app.database import Database, ModelProbeConfigInput, SiteInput
from app.model_probe import ModelProbeResult
from app.security import SecretBox


@pytest.mark.asyncio
async def test_collect_all_enabled_sites_runs_concurrently(monkeypatch, tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    for index in range(2):
        db.create_site(
            SiteInput(
                name=f"site-{index}",
                type="newapi",
                base_url=f"https://example{index}.com",
                api_key="sk-test",
                refresh_interval_minutes=30,
                enabled=True,
            )
        )
    settings = Settings(
        admin_password="pw",
        app_secret="secret",
        data_dir=tmp_path,
        database_path=tmp_path / "test.sqlite3",
        session_secret="secret",
        refresh_concurrency=2,
    )

    async def fake_collect_site(db, settings, site):
        await asyncio.sleep(0.1)

    monkeypatch.setattr("app.collector.collect_site", fake_collect_site)
    started = time.perf_counter()
    count = await collect_all_enabled_sites(db, settings)
    elapsed = time.perf_counter() - started

    assert count == 2
    assert elapsed < 0.18


@pytest.mark.asyncio
async def test_probe_all_enabled_model_configs_writes_snapshots(monkeypatch, tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    site_id = db.create_site(
        SiteInput(
            name="site",
            type="newapi",
            base_url="https://example.com",
            api_key="sk-test",
            refresh_interval_minutes=30,
            enabled=True,
        )
    )
    db.create_model_probe_config(
        ModelProbeConfigInput(
            model_name="gpt-test",
            group_name="default",
            site_id=site_id,
            rate_label="0.1x",
            enabled=True,
            api_key="sk-model",
        )
    )
    settings = Settings(
        admin_password="pw",
        app_secret="secret",
        data_dir=tmp_path,
        database_path=tmp_path / "test.sqlite3",
        session_secret="secret",
        refresh_concurrency=2,
    )

    seen_api_keys = []

    async def fake_probe(self, site, api_key, config):
        seen_api_keys.append(api_key)
        return ModelProbeResult(123, 8, "ok")

    monkeypatch.setattr("app.model_probe.ModelProbeClient.probe", fake_probe)
    count = await probe_all_enabled_model_configs(db, settings)
    rows = db.list_model_probe_rows()

    assert count == 1
    assert seen_api_keys == ["sk-model"]
    assert rows[0].latest_snapshot is not None
    assert rows[0].latest_snapshot.first_token_latency_ms == 123
    assert rows[0].latest_snapshot.ping_ms == 8
