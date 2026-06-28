from pathlib import Path

import pytest

from app.database import (
    Database,
    ModelProbeConfigInput,
    NotificationSettings,
    SiteInput,
    ValidationError,
    normalize_base_url,
)
from app.security import SecretBox


def test_normalize_base_url_adds_https_and_strips_path_slash():
    assert normalize_base_url("example.com/api/") == "https://example.com/api"


def test_site_validation_requires_known_type():
    db = Database(Path(":memory:"), SecretBox("secret"))
    with pytest.raises(ValidationError):
        db.create_site(
            SiteInput(
                name="bad",
                type="other",
                base_url="https://example.com",
                api_key="sk-test",
                refresh_interval_minutes=30,
                enabled=True,
            )
        )


def test_api_key_is_encrypted_round_trip(tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    site_id = db.create_site(
        SiteInput(
            name="site",
            type="newapi",
            base_url="example.com",
            api_key="sk-secret",
            refresh_interval_minutes=30,
            enabled=True,
        )
    )

    site = db.get_site(site_id)
    assert site is not None
    assert "sk-secret" not in site.api_key_encrypted
    with_secret = db.get_site_with_secret(site_id)
    assert with_secret is not None
    assert with_secret.api_key == "sk-secret"


def test_due_sites_uses_global_refresh_interval(tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    site_id = db.create_site(
        SiteInput(
            name="site",
            type="newapi",
            base_url="example.com",
            api_key="sk-secret",
            refresh_interval_minutes=120,
            enabled=True,
        )
    )
    db.insert_snapshot(
        site_id=site_id,
        balance_value=1,
        balance_unit="",
        status="ok",
        checked_at="2026-06-28T04:00:00+00:00",
    )

    db.update_global_refresh_interval(5)
    due = list(db.due_sites("2026-06-28T04:10:00+00:00"))
    assert [site.id for site in due] == [site_id]

    db.update_global_refresh_interval(30)
    assert list(db.due_sites("2026-06-28T04:10:00+00:00")) == []


def test_notification_settings_round_trip(tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    db.update_notification_settings(
        NotificationSettings(
            provider="dingtalk",
            enabled=True,
            webhook_url="https://example.com",
            secret="abc",
            extra="note",
        )
    )
    settings = db.get_notification_settings()
    assert settings.enabled is True
    assert settings.webhook_url == "https://example.com"
    assert settings.secret == "abc"
    assert settings.extra == "note"


def test_model_probe_config_crud_and_unconfigured_sites(tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    site_id = db.create_site(
        SiteInput(
            name="site",
            type="newapi",
            base_url="example.com",
            api_key="sk-secret",
            refresh_interval_minutes=30,
            enabled=True,
        )
    )

    assert [site.id for site in db.unconfigured_sites()] == [site_id]
    config_id = db.create_model_probe_config(
        ModelProbeConfigInput(
            model_name="gpt-test",
            group_name="福利分组",
            site_id=site_id,
            rate_label="0.1x",
            enabled=True,
            sort_order=10,
            api_key="sk-model",
        )
    )
    assert db.unconfigured_sites() == []

    config = db.get_model_probe_config(config_id)
    assert config is not None
    assert config.model_name == "gpt-test"
    assert config.rate_label == "0.1x"
    assert "sk-model" not in config.api_key_encrypted
    assert db.get_model_probe_api_key(config) == "sk-model"

    db.update_model_probe_config(
        config_id,
        ModelProbeConfigInput(
            model_name="gpt-next",
            group_name="PRO分组",
            site_id=site_id,
            rate_label="0.2x",
            enabled=False,
            sort_order=20,
        ),
    )
    updated = db.get_model_probe_config(config_id)
    assert updated is not None
    assert updated.model_name == "gpt-next"
    assert updated.enabled is False
    assert db.get_model_probe_api_key(updated) == "sk-model"

    db.delete_model_probe_config(config_id)
    assert db.get_model_probe_config(config_id) is None


def test_model_probe_snapshots_availability_and_cascade(tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    site_id = db.create_site(
        SiteInput(
            name="site",
            type="newapi",
            base_url="example.com",
            api_key="sk-secret",
            refresh_interval_minutes=30,
            enabled=True,
        )
    )
    config_id = db.create_model_probe_config(
        ModelProbeConfigInput(
            model_name="gpt-test",
            group_name="default",
            site_id=site_id,
            rate_label="0.1x",
            enabled=True,
        )
    )
    for index in range(60):
        db.insert_model_probe_snapshot(
            config_id=config_id,
            first_token_latency_ms=100 + index,
            ping_ms=8,
            status="ok" if index < 54 else "error",
            checked_at=f"2026-06-28T04:{index % 60:02d}:00+00:00",
        )
    db.insert_model_probe_snapshot(
        config_id=config_id,
        first_token_latency_ms=None,
        ping_ms=None,
        status="error",
        checked_at="2026-06-28T05:30:00+00:00",
    )

    rows = db.list_model_probe_rows()
    assert len(rows) == 1
    assert rows[0].availability == 53 / 60 * 100
    assert rows[0].status == "degraded"
    assert rows[0].latest_snapshot is not None
    assert rows[0].latest_snapshot.status == "error"
    assert len(rows[0].recent_snapshots) == 60

    db.delete_site(site_id)
    assert db.list_model_probe_configs() == []
    assert db.list_model_probe_rows() == []


def test_model_probe_due_configs_use_seconds_interval(tmp_path):
    db = Database(tmp_path / "test.sqlite3", SecretBox("secret"))
    db.init()
    site_id = db.create_site(
        SiteInput(
            name="site",
            type="newapi",
            base_url="example.com",
            api_key="sk-secret",
            refresh_interval_minutes=30,
            enabled=True,
        )
    )
    config_id = db.create_model_probe_config(
        ModelProbeConfigInput(
            model_name="gpt-test",
            group_name="default",
            site_id=site_id,
            rate_label="0.1x",
            enabled=True,
        )
    )
    db.insert_model_probe_snapshot(
        config_id=config_id,
        first_token_latency_ms=100,
        ping_ms=8,
        status="ok",
        checked_at="2026-06-28T04:00:00+00:00",
    )

    assert db.get_model_probe_interval() == 60
    assert list(db.due_model_probe_configs("2026-06-28T04:00:59+00:00")) == []
    assert [config.id for config in db.due_model_probe_configs("2026-06-28T04:01:00+00:00")] == [config_id]

    db.update_model_probe_interval(120)
    assert list(db.due_model_probe_configs("2026-06-28T04:01:00+00:00")) == []
