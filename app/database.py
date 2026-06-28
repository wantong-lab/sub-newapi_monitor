from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from app.security import SecretBox


SITE_TYPES = {"newapi", "sub2"}
SNAPSHOT_STATUSES = {"ok", "unknown", "auth_failed", "unreachable", "error"}
MODEL_PROBE_STATUSES = {
    "ok",
    "degraded",
    "model_missing",
    "auth_failed",
    "unreachable",
    "error",
}
DEFAULT_REFRESH_INTERVAL_MINUTES = 30
DEFAULT_MODEL_PROBE_INTERVAL_SECONDS = 60
MODEL_PROBE_HISTORY_LIMIT = 60


@dataclass(frozen=True)
class Site:
    id: int
    name: str
    type: str
    base_url: str
    api_key_encrypted: str
    refresh_interval_minutes: int
    enabled: bool
    notes: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class SiteWithSecret:
    site: Site
    api_key: str


@dataclass(frozen=True)
class Snapshot:
    id: int
    site_id: int
    balance_value: float | None
    balance_unit: str
    status: str
    raw_summary: str
    error_message: str
    checked_at: str


@dataclass(frozen=True)
class SiteRow:
    site: Site
    latest_snapshot: Snapshot | None


@dataclass(frozen=True)
class SiteInput:
    name: str
    type: str
    base_url: str
    api_key: str
    refresh_interval_minutes: int
    enabled: bool
    notes: str = ""


@dataclass(frozen=True)
class NotificationSettings:
    provider: str
    enabled: bool
    webhook_url: str
    secret: str
    extra: str


@dataclass(frozen=True)
class ModelProbeConfig:
    id: int
    model_name: str
    group_name: str
    site_id: int
    rate_label: str
    api_key_encrypted: str
    enabled: bool
    sort_order: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ModelProbeConfigInput:
    model_name: str
    group_name: str
    site_id: int
    rate_label: str
    enabled: bool
    sort_order: int = 100
    api_key: str = ""


@dataclass(frozen=True)
class ModelProbeSnapshot:
    id: int
    config_id: int
    first_token_latency_ms: int | None
    ping_ms: int | None
    status: str
    error_message: str
    checked_at: str


@dataclass(frozen=True)
class ModelProbeRow:
    config: ModelProbeConfig
    site: Site
    latest_snapshot: ModelProbeSnapshot | None
    recent_snapshots: list[ModelProbeSnapshot]
    availability: float | None
    status: str


class ValidationError(ValueError):
    pass


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_base_url(value: str) -> str:
    raw = value.strip()
    if not raw:
        raise ValidationError("站点地址不能为空")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValidationError("站点地址格式不正确")
    path = parsed.path.rstrip("/")
    return parsed._replace(path=path, params="", query="", fragment="").geturl()


def validate_site_input(site_input: SiteInput) -> SiteInput:
    name = site_input.name.strip()
    if not name:
        raise ValidationError("站点名称不能为空")
    site_type = site_input.type.strip().lower()
    if site_type not in SITE_TYPES:
        raise ValidationError("站点类型必须是 newapi 或 sub2")
    api_key = site_input.api_key.strip()
    if not api_key:
        raise ValidationError("API Key 不能为空")
    interval = validate_refresh_interval(site_input.refresh_interval_minutes)
    return SiteInput(
        name=name,
        type=site_type,
        base_url=normalize_base_url(site_input.base_url),
        api_key=api_key,
        refresh_interval_minutes=interval,
        enabled=bool(site_input.enabled),
        notes=site_input.notes.strip(),
    )


def validate_refresh_interval(value: int) -> int:
    interval = int(value)
    if interval < 1 or interval > 1440:
        raise ValidationError("刷新间隔必须在 1 到 1440 分钟之间")
    return interval


def validate_probe_interval_seconds(value: int) -> int:
    interval = int(value)
    if interval < 10 or interval > 86400:
        raise ValidationError("模型探测间隔必须在 10 到 86400 秒之间")
    return interval


def validate_model_probe_config(config_input: ModelProbeConfigInput) -> ModelProbeConfigInput:
    model_name = config_input.model_name.strip()
    if not model_name:
        raise ValidationError("模型名称不能为空")
    group_name = config_input.group_name.strip() or "默认分组"
    site_id = int(config_input.site_id)
    if site_id < 1:
        raise ValidationError("请选择站点")
    rate_label = config_input.rate_label.strip()
    if not rate_label:
        raise ValidationError("倍率不能为空")
    return ModelProbeConfigInput(
        model_name=model_name,
        group_name=group_name,
        site_id=site_id,
        rate_label=rate_label,
        enabled=bool(config_input.enabled),
        sort_order=int(config_input.sort_order),
        api_key=config_input.api_key.strip(),
    )


class Database:
    def __init__(self, path: Path, secret_box: SecretBox):
        self.path = path
        self.secret_box = secret_box

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def init(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sites (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL CHECK (type IN ('newapi', 'sub2')),
                    base_url TEXT NOT NULL,
                    api_key_encrypted TEXT NOT NULL,
                    refresh_interval_minutes INTEGER NOT NULL DEFAULT 30,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS balance_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
                    balance_value REAL,
                    balance_unit TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL CHECK (
                        status IN ('ok', 'unknown', 'auth_failed', 'unreachable', 'error')
                    ),
                    raw_summary TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    checked_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_snapshots_site_checked
                ON balance_snapshots(site_id, checked_at DESC);

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notification_settings (
                    provider TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    webhook_url TEXT NOT NULL DEFAULT '',
                    secret TEXT NOT NULL DEFAULT '',
                    extra TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS model_probe_configs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    model_name TEXT NOT NULL,
                    group_name TEXT NOT NULL,
                    site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
                    rate_label TEXT NOT NULL,
                    api_key_encrypted TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 100,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_model_probe_configs_site
                ON model_probe_configs(site_id);

                CREATE TABLE IF NOT EXISTS model_probe_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    config_id INTEGER NOT NULL REFERENCES model_probe_configs(id) ON DELETE CASCADE,
                    first_token_latency_ms INTEGER,
                    ping_ms INTEGER,
                    status TEXT NOT NULL CHECK (
                        status IN (
                            'ok', 'degraded', 'model_missing',
                            'auth_failed', 'unreachable', 'error'
                        )
                    ),
                    error_message TEXT NOT NULL DEFAULT '',
                    checked_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_model_probe_snapshots_config_checked
                ON model_probe_snapshots(config_id, checked_at DESC);
                """
            )
            self._ensure_column(
                conn,
                "model_probe_configs",
                "api_key_encrypted",
                "TEXT NOT NULL DEFAULT ''",
            )

    def _ensure_column(
        self,
        conn: sqlite3.Connection,
        table_name: str,
        column_name: str,
        definition: str,
    ) -> None:
        columns = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        if any(row["name"] == column_name for row in columns):
            return
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")

    def create_site(self, site_input: SiteInput) -> int:
        valid = validate_site_input(site_input)
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO sites
                (name, type, base_url, api_key_encrypted, refresh_interval_minutes,
                 enabled, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    valid.name,
                    valid.type,
                    valid.base_url,
                    self.secret_box.encrypt(valid.api_key),
                    valid.refresh_interval_minutes,
                    1 if valid.enabled else 0,
                    valid.notes,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def update_site(self, site_id: int, site_input: SiteInput) -> None:
        valid = validate_site_input(site_input)
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE sites
                SET name = ?, type = ?, base_url = ?, api_key_encrypted = ?,
                    refresh_interval_minutes = ?, enabled = ?, notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    valid.name,
                    valid.type,
                    valid.base_url,
                    self.secret_box.encrypt(valid.api_key),
                    valid.refresh_interval_minutes,
                    1 if valid.enabled else 0,
                    valid.notes,
                    now,
                    site_id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Site {site_id} not found")

    def delete_site(self, site_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sites WHERE id = ?", (site_id,))

    def get_global_refresh_interval(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                ("global_refresh_interval_minutes",),
            ).fetchone()
        if not row:
            return DEFAULT_REFRESH_INTERVAL_MINUTES
        try:
            return validate_refresh_interval(int(row["value"]))
        except (TypeError, ValueError, ValidationError):
            return DEFAULT_REFRESH_INTERVAL_MINUTES

    def update_global_refresh_interval(self, refresh_interval_minutes: int) -> None:
        interval = validate_refresh_interval(refresh_interval_minutes)
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                ("global_refresh_interval_minutes", str(interval), now),
            )
            conn.execute(
                """
                UPDATE sites
                SET refresh_interval_minutes = ?, updated_at = ?
                """,
                (interval, now),
            )

    def get_notification_settings(self) -> NotificationSettings:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM notification_settings WHERE provider = ?",
                ("dingtalk",),
            ).fetchone()
        if not row:
            return NotificationSettings(
                provider="dingtalk",
                enabled=False,
                webhook_url="",
                secret="",
                extra="",
            )
        return NotificationSettings(
            provider=row["provider"],
            enabled=bool(row["enabled"]),
            webhook_url=row["webhook_url"],
            secret=row["secret"],
            extra=row["extra"],
        )

    def update_notification_settings(self, settings: NotificationSettings) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO notification_settings
                (provider, enabled, webhook_url, secret, extra, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    enabled = excluded.enabled,
                    webhook_url = excluded.webhook_url,
                    secret = excluded.secret,
                    extra = excluded.extra,
                    updated_at = excluded.updated_at
                """,
                (
                    settings.provider,
                    1 if settings.enabled else 0,
                    settings.webhook_url.strip(),
                    settings.secret.strip(),
                    settings.extra.strip(),
                    now,
                ),
            )

    def get_model_probe_interval(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                ("model_probe_interval_seconds",),
            ).fetchone()
        if not row:
            return DEFAULT_MODEL_PROBE_INTERVAL_SECONDS
        try:
            return validate_probe_interval_seconds(int(row["value"]))
        except (TypeError, ValueError, ValidationError):
            return DEFAULT_MODEL_PROBE_INTERVAL_SECONDS

    def update_model_probe_interval(self, refresh_interval_seconds: int) -> None:
        interval = validate_probe_interval_seconds(refresh_interval_seconds)
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                ("model_probe_interval_seconds", str(interval), now),
            )

    def create_model_probe_config(self, config_input: ModelProbeConfigInput) -> int:
        valid = validate_model_probe_config(config_input)
        now = utc_now_iso()
        with self.connect() as conn:
            if not conn.execute("SELECT 1 FROM sites WHERE id = ?", (valid.site_id,)).fetchone():
                raise ValidationError("站点不存在")
            cur = conn.execute(
                """
                INSERT INTO model_probe_configs
                (model_name, group_name, site_id, rate_label, api_key_encrypted, enabled, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    valid.model_name,
                    valid.group_name,
                    valid.site_id,
                    valid.rate_label,
                    self.secret_box.encrypt(valid.api_key) if valid.api_key else "",
                    1 if valid.enabled else 0,
                    valid.sort_order,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def update_model_probe_config(
        self,
        config_id: int,
        config_input: ModelProbeConfigInput,
    ) -> None:
        valid = validate_model_probe_config(config_input)
        now = utc_now_iso()
        with self.connect() as conn:
            if not conn.execute("SELECT 1 FROM sites WHERE id = ?", (valid.site_id,)).fetchone():
                raise ValidationError("站点不存在")
            existing = conn.execute(
                "SELECT api_key_encrypted FROM model_probe_configs WHERE id = ?",
                (config_id,),
            ).fetchone()
            if not existing:
                raise KeyError(f"Model probe config {config_id} not found")
            api_key_encrypted = (
                self.secret_box.encrypt(valid.api_key)
                if valid.api_key
                else existing["api_key_encrypted"]
            )
            cur = conn.execute(
                """
                UPDATE model_probe_configs
                SET model_name = ?, group_name = ?, site_id = ?, rate_label = ?,
                    api_key_encrypted = ?, enabled = ?, sort_order = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    valid.model_name,
                    valid.group_name,
                    valid.site_id,
                    valid.rate_label,
                    api_key_encrypted,
                    1 if valid.enabled else 0,
                    valid.sort_order,
                    now,
                    config_id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Model probe config {config_id} not found")

    def delete_model_probe_config(self, config_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM model_probe_configs WHERE id = ?", (config_id,))

    def get_model_probe_config(self, config_id: int) -> ModelProbeConfig | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM model_probe_configs WHERE id = ?",
                (config_id,),
            ).fetchone()
        return _model_probe_config_from_row(row) if row else None

    def list_model_probe_configs(self, *, include_disabled: bool = True) -> list[ModelProbeConfig]:
        sql = "SELECT * FROM model_probe_configs"
        if not include_disabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY sort_order ASC, model_name ASC, group_name ASC, id ASC"
        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [_model_probe_config_from_row(row) for row in rows]

    def get_model_probe_api_key(self, config: ModelProbeConfig) -> str | None:
        if not config.api_key_encrypted:
            return None
        return self.secret_box.decrypt(config.api_key_encrypted)

    def insert_model_probe_snapshot(
        self,
        *,
        config_id: int,
        first_token_latency_ms: int | None,
        ping_ms: int | None,
        status: str,
        error_message: str = "",
        checked_at: str | None = None,
    ) -> int:
        if status not in MODEL_PROBE_STATUSES:
            raise ValidationError("模型探测状态不合法")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO model_probe_snapshots
                (config_id, first_token_latency_ms, ping_ms, status, error_message, checked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    config_id,
                    first_token_latency_ms,
                    ping_ms,
                    status,
                    error_message.strip(),
                    checked_at or utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def list_model_probe_rows(self) -> list[ModelProbeRow]:
        configs = self.list_model_probe_configs()
        if not configs:
            return []
        with self.connect() as conn:
            rows: list[ModelProbeRow] = []
            for config in configs:
                site_row = conn.execute("SELECT * FROM sites WHERE id = ?", (config.site_id,)).fetchone()
                if not site_row:
                    continue
                snapshot_rows = conn.execute(
                    """
                    SELECT * FROM model_probe_snapshots
                    WHERE config_id = ?
                    ORDER BY checked_at DESC, id DESC
                    LIMIT ?
                    """,
                    (config.id, MODEL_PROBE_HISTORY_LIMIT),
                ).fetchall()
                snapshots = [_model_probe_snapshot_from_row(row) for row in snapshot_rows]
                latest = snapshots[0] if snapshots else None
                availability = _model_probe_availability(snapshots)
                rows.append(
                    ModelProbeRow(
                        config=config,
                        site=_site_from_row(site_row),
                        latest_snapshot=latest,
                        recent_snapshots=list(reversed(snapshots)),
                        availability=availability,
                        status=_model_probe_status(availability, latest),
                    )
                )
        return rows

    def unconfigured_sites(self) -> list[Site]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*
                FROM sites s
                LEFT JOIN model_probe_configs c ON c.site_id = s.id
                WHERE c.id IS NULL
                ORDER BY s.id ASC
                """
            ).fetchall()
        return [_site_from_row(row) for row in rows]

    def due_model_probe_configs(self, now_iso: str | None = None) -> Iterable[ModelProbeConfig]:
        now = now_iso or utc_now_iso()
        interval = self.get_model_probe_interval()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*
                FROM model_probe_configs c
                LEFT JOIN model_probe_snapshots latest ON latest.id = (
                    SELECT id FROM model_probe_snapshots ps
                    WHERE ps.config_id = c.id
                    ORDER BY ps.checked_at DESC, ps.id DESC
                    LIMIT 1
                )
                WHERE c.enabled = 1
                  AND (
                    latest.checked_at IS NULL
                    OR datetime(latest.checked_at) <= datetime(?, '-' || ? || ' seconds')
                  )
                ORDER BY c.sort_order ASC, c.id ASC
                """,
                (now, interval),
            ).fetchall()
        return [_model_probe_config_from_row(row) for row in rows]

    def get_site(self, site_id: int) -> Site | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
        return _site_from_row(row) if row else None

    def get_site_with_secret(self, site_id: int) -> SiteWithSecret | None:
        site = self.get_site(site_id)
        if not site:
            return None
        return SiteWithSecret(
            site=site,
            api_key=self.secret_box.decrypt(site.api_key_encrypted),
        )

    def list_sites(self, *, include_disabled: bool = True) -> list[Site]:
        sql = "SELECT * FROM sites"
        if not include_disabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id DESC"
        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [_site_from_row(row) for row in rows]

    def list_sites_with_latest(
        self, *, type_filter: str = "", status_filter: str = ""
    ) -> list[SiteRow]:
        where = []
        params: list[str] = []
        if type_filter:
            where.append("s.type = ?")
            params.append(type_filter)
        if status_filter:
            where.append("latest.status = ?")
            params.append(status_filter)
        sql = """
            SELECT
                s.*,
                latest.id AS snapshot_id,
                latest.site_id AS snapshot_site_id,
                latest.balance_value AS snapshot_balance_value,
                latest.balance_unit AS snapshot_balance_unit,
                latest.status AS snapshot_status,
                latest.raw_summary AS snapshot_raw_summary,
                latest.error_message AS snapshot_error_message,
                latest.checked_at AS snapshot_checked_at
            FROM sites s
            LEFT JOIN balance_snapshots latest ON latest.id = (
                SELECT id FROM balance_snapshots bs
                WHERE bs.site_id = s.id
                ORDER BY bs.checked_at DESC, bs.id DESC
                LIMIT 1
            )
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY s.id DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_site_row_from_joined(row) for row in rows]

    def insert_snapshot(
        self,
        *,
        site_id: int,
        balance_value: float | None,
        balance_unit: str,
        status: str,
        raw_summary: str = "",
        error_message: str = "",
        checked_at: str | None = None,
    ) -> int:
        if status not in SNAPSHOT_STATUSES:
            raise ValidationError("快照状态不合法")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO balance_snapshots
                (site_id, balance_value, balance_unit, status, raw_summary, error_message, checked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    site_id,
                    balance_value,
                    balance_unit,
                    status,
                    raw_summary,
                    error_message,
                    checked_at or utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def latest_snapshot(self, site_id: int) -> Snapshot | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM balance_snapshots
                WHERE site_id = ?
                ORDER BY checked_at DESC, id DESC
                LIMIT 1
                """,
                (site_id,),
            ).fetchone()
        return _snapshot_from_row(row) if row else None

    def due_sites(self, now_iso: str | None = None) -> Iterable[Site]:
        now = now_iso or utc_now_iso()
        interval = self.get_global_refresh_interval()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*
                FROM sites s
                LEFT JOIN balance_snapshots latest ON latest.id = (
                    SELECT id FROM balance_snapshots bs
                    WHERE bs.site_id = s.id
                    ORDER BY bs.checked_at DESC, bs.id DESC
                    LIMIT 1
                )
                WHERE s.enabled = 1
                  AND (
                    latest.checked_at IS NULL
                    OR datetime(latest.checked_at) <= datetime(?, '-' || ? || ' minutes')
                  )
                ORDER BY s.id ASC
                """,
                (now, interval),
            ).fetchall()
        return [_site_from_row(row) for row in rows]


def _site_from_row(row: sqlite3.Row) -> Site:
    return Site(
        id=int(row["id"]),
        name=row["name"],
        type=row["type"],
        base_url=row["base_url"],
        api_key_encrypted=row["api_key_encrypted"],
        refresh_interval_minutes=int(row["refresh_interval_minutes"]),
        enabled=bool(row["enabled"]),
        notes=row["notes"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _snapshot_from_row(row: sqlite3.Row) -> Snapshot:
    return Snapshot(
        id=int(row["id"]),
        site_id=int(row["site_id"]),
        balance_value=row["balance_value"],
        balance_unit=row["balance_unit"],
        status=row["status"],
        raw_summary=row["raw_summary"],
        error_message=row["error_message"],
        checked_at=row["checked_at"],
    )


def _site_row_from_joined(row: sqlite3.Row) -> SiteRow:
    site = _site_from_row(row)
    snapshot = None
    if row["snapshot_id"] is not None:
        snapshot = Snapshot(
            id=int(row["snapshot_id"]),
            site_id=int(row["snapshot_site_id"]),
            balance_value=row["snapshot_balance_value"],
            balance_unit=row["snapshot_balance_unit"],
            status=row["snapshot_status"],
            raw_summary=row["snapshot_raw_summary"],
            error_message=row["snapshot_error_message"],
            checked_at=row["snapshot_checked_at"],
        )
    return SiteRow(site=site, latest_snapshot=snapshot)


def _model_probe_config_from_row(row: sqlite3.Row) -> ModelProbeConfig:
    return ModelProbeConfig(
        id=int(row["id"]),
        model_name=row["model_name"],
        group_name=row["group_name"],
        site_id=int(row["site_id"]),
        rate_label=row["rate_label"],
        api_key_encrypted=row["api_key_encrypted"],
        enabled=bool(row["enabled"]),
        sort_order=int(row["sort_order"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _model_probe_snapshot_from_row(row: sqlite3.Row) -> ModelProbeSnapshot:
    return ModelProbeSnapshot(
        id=int(row["id"]),
        config_id=int(row["config_id"]),
        first_token_latency_ms=row["first_token_latency_ms"],
        ping_ms=row["ping_ms"],
        status=row["status"],
        error_message=row["error_message"],
        checked_at=row["checked_at"],
    )


def _model_probe_availability(snapshots: list[ModelProbeSnapshot]) -> float | None:
    if not snapshots:
        return None
    ok_count = sum(1 for snapshot in snapshots if snapshot.status == "ok")
    return ok_count / len(snapshots) * 100


def _model_probe_status(
    availability: float | None,
    latest: ModelProbeSnapshot | None,
) -> str:
    if latest and latest.status in {"auth_failed", "model_missing", "unreachable", "error"}:
        if availability is None:
            return latest.status
    if availability is None:
        return "unknown"
    if availability >= 90:
        return "ok"
    if availability >= 80:
        return "degraded"
    return "error"
