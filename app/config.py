from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    admin_password: str
    app_secret: str
    data_dir: Path
    database_path: Path
    session_secret: str
    request_timeout_seconds: float = 12.0
    refresh_concurrency: int = 6


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def get_settings() -> Settings:
    data_dir = Path(os.getenv("DATA_DIR", "./data")).expanduser().resolve()
    database_path = Path(
        os.getenv("DATABASE_PATH", str(data_dir / "balances.sqlite3"))
    ).expanduser().resolve()
    app_secret = _required_env("APP_SECRET")
    session_secret = os.getenv("SESSION_SECRET", app_secret).strip()
    if not session_secret:
        raise RuntimeError("SESSION_SECRET cannot be empty")

    return Settings(
        admin_password=_required_env("ADMIN_PASSWORD"),
        app_secret=app_secret,
        data_dir=data_dir,
        database_path=database_path,
        session_secret=session_secret,
        refresh_concurrency=max(1, int(os.getenv("REFRESH_CONCURRENCY", "6"))),
    )
