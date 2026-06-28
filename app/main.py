from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from app.collector import (
    collect_all_enabled_sites,
    collect_site,
    probe_all_enabled_model_configs,
    probe_model_config,
)
from app.config import Settings, get_settings
from app.database import (
    Database,
    ModelProbeConfigInput,
    ModelProbeRow,
    NotificationSettings,
    SiteInput,
    ValidationError,
)
from app.scheduler import create_scheduler
from app.security import SecretBox, mask_secret, password_matches


BASE_DIR = Path(__file__).resolve().parent.parent
DISPLAY_TIMEZONE = timezone(timedelta(hours=8))
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals["format_checked_at"] = lambda value: format_checked_at(value)
MODEL_REFRESH_TASKS: dict[str, dict[str, str]] = {}


def create_app() -> FastAPI:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.database_path, SecretBox(settings.app_secret))
    db.init()
    scheduler = create_scheduler(db, settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        scheduler.start()
        try:
            yield
        finally:
            scheduler.shutdown(wait=False)

    app = FastAPI(title="渠道余额监控", lifespan=lifespan)
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret)
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.state.db = db
    app.state.settings = settings

    return app


app = create_app()


def db_dep(request: Request) -> Database:
    return request.app.state.db


def settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def require_login(request: Request) -> None:
    if not request.session.get("authenticated"):
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


def is_async_request(request: Request) -> bool:
    return request.headers.get("x-requested-with") == "fetch"


def start_model_refresh_task(
    background_tasks: BackgroundTasks,
    label: str,
    work: Callable[[], Awaitable[object]],
) -> str:
    task_id = uuid.uuid4().hex
    MODEL_REFRESH_TASKS[task_id] = {"status": "running", "label": label, "error": ""}

    async def run() -> None:
        try:
            await work()
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI as task failure
            MODEL_REFRESH_TASKS[task_id] = {
                "status": "failed",
                "label": label,
                "error": str(exc),
            }
        else:
            MODEL_REFRESH_TASKS[task_id] = {
                "status": "done",
                "label": label,
                "error": "",
            }

    background_tasks.add_task(run)
    return task_id


def format_checked_at(value: str | None) -> str:
    if not value:
        return "-"
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(DISPLAY_TIMEZONE)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def build_model_groups(rows: list[ModelProbeRow]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for row in rows:
        model = grouped.setdefault(
            row.config.model_name,
            {
                "model": row.config.model_name,
                "status": "unknown",
                "availability": None,
                "latency_ms": None,
                "ping_ms": None,
                "history": "",
                "channel_count": 0,
                "channel_groups": {},
            },
        )
        group = model["channel_groups"].setdefault(
            row.config.group_name,
            {"name": row.config.group_name, "channels": []},
        )
        history = "".join(_probe_history_marker(snapshot.status) for snapshot in row.recent_snapshots)
        latest = row.latest_snapshot
        group["channels"].append(
            {
                "config_id": row.config.id,
                "site": row.site.base_url.replace("https://", "").replace("http://", ""),
                "site_name": row.site.name,
                "rate": row.config.rate_label,
                "status": row.status,
                "latency_ms": latest.first_token_latency_ms if latest else None,
                "ping_ms": latest.ping_ms if latest else None,
                "availability": row.availability,
                "error_message": latest.error_message if latest else "",
                "checked_at": latest.checked_at if latest else "",
                "history": history,
            }
        )
        model["channel_count"] += 1

    result = []
    for model in grouped.values():
        channels = [
            channel
            for group in model["channel_groups"].values()
            for channel in group["channels"]
        ]
        ok_availabilities = [
            channel["availability"] for channel in channels if channel["availability"] is not None
        ]
        latencies = [channel["latency_ms"] for channel in channels if channel["latency_ms"] is not None]
        pings = [channel["ping_ms"] for channel in channels if channel["ping_ms"] is not None]
        model["availability"] = (
            sum(ok_availabilities) / len(ok_availabilities) if ok_availabilities else None
        )
        model["latency_ms"] = round(sum(latencies) / len(latencies)) if latencies else None
        model["ping_ms"] = round(sum(pings) / len(pings)) if pings else None
        model["status"] = _aggregate_model_status(channels)
        model["history"] = channels[0]["history"] if channels else ""
        model["channel_groups"] = list(model["channel_groups"].values())
        result.append(model)
    return result


def model_config_context(db: Database) -> dict:
    configs = []
    sites = {site.id: site for site in db.list_sites()}
    for config in db.list_model_probe_configs():
        site = sites.get(config.site_id)
        configs.append({"config": config, "site": site})
    return {
        "configs": configs,
        "sites": list(sites.values()),
        "unconfigured_sites": db.unconfigured_sites(),
        "probe_interval": db.get_model_probe_interval(),
    }


def model_config_form_context(
    db: Database,
    *,
    mode: str,
    config=None,
    form=None,
    error: str = "",
) -> dict:
    return {
        "mode": mode,
        "config": config,
        "form": form,
        "sites": db.list_sites(),
        "error": error,
    }


def _probe_history_marker(status: str) -> str:
    if status == "ok":
        return "g"
    if status == "degraded":
        return "o"
    return "r"


def _aggregate_model_status(channels: list[dict]) -> str:
    if not channels:
        return "unknown"
    statuses = {channel["status"] for channel in channels}
    if "error" in statuses or "auth_failed" in statuses or "unreachable" in statuses:
        return "error"
    if "degraded" in statuses or "model_missing" in statuses:
        return "degraded"
    if statuses == {"ok"}:
        return "ok"
    return "unknown"


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if request.session.get("authenticated"):
        return redirect("/")
    return templates.TemplateResponse(request, "login.html", {"error": ""})


@app.post("/login")
async def login(
    request: Request,
    password: str = Form(...),
    settings: Settings = Depends(settings_dep),
):
    if password_matches(password, settings.admin_password):
        request.session["authenticated"] = True
        return redirect("/")
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": "密码不正确"},
        status_code=401,
    )


@app.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@app.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    type: str = "",
    status: str = "",
):
    rows = db.list_sites_with_latest(type_filter=type, status_filter=status)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "rows": rows,
            "type_filter": type,
            "status_filter": status,
            "global_refresh_interval": db.get_global_refresh_interval(),
        },
    )


@app.get("/notifications", response_class=HTMLResponse)
async def notifications_page(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    return templates.TemplateResponse(
        request,
        "notifications.html",
        {
            "settings": db.get_notification_settings(),
            "error": "",
        },
    )


@app.get("/models", response_class=HTMLResponse)
async def models_page(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    model_groups = build_model_groups(db.list_model_probe_rows())
    channel_count = sum(model["channel_count"] for model in model_groups)
    availabilities = [
        model["availability"] for model in model_groups if model["availability"] is not None
    ]
    avg_availability = (
        sum(availabilities) / len(availabilities) if availabilities else None
    )
    return templates.TemplateResponse(
        request,
        "models.html",
        {
            "model_groups": model_groups,
            "channel_count": channel_count,
            "probe_interval": db.get_model_probe_interval(),
            "avg_availability": avg_availability,
        },
    )


@app.post("/models/refresh-all")
async def refresh_all_models(
    request: Request,
    background_tasks: BackgroundTasks,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    settings: Settings = Depends(settings_dep),
):
    task_id = start_model_refresh_task(
        background_tasks,
        "全部模型",
        lambda: probe_all_enabled_model_configs(db, settings),
    )
    if is_async_request(request):
        return JSONResponse({"task_id": task_id, "status": "running"}, status_code=202)
    return redirect("/models")


@app.post("/models/{config_id}/refresh")
async def refresh_model_config(
    request: Request,
    config_id: int,
    background_tasks: BackgroundTasks,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    settings: Settings = Depends(settings_dep),
):
    config = db.get_model_probe_config(config_id)
    if not config:
        raise HTTPException(status_code=404)
    task_id = start_model_refresh_task(
        background_tasks,
        config.model_name,
        lambda: probe_model_config(db, settings, config),
    )
    if is_async_request(request):
        return JSONResponse({"task_id": task_id, "status": "running"}, status_code=202)
    return redirect("/models")


@app.get("/models/refresh-tasks/{task_id}")
async def model_refresh_task_status(
    task_id: str,
    _: None = Depends(require_login),
):
    task = MODEL_REFRESH_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404)
    return task


@app.get("/model-configs", response_class=HTMLResponse)
async def model_configs_page(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    return templates.TemplateResponse(
        request,
        "model_configs.html",
        model_config_context(db),
    )


@app.get("/model-configs/new", response_class=HTMLResponse)
async def new_model_config_page(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    return templates.TemplateResponse(
        request,
        "model_config_form.html",
        model_config_form_context(db, mode="new"),
    )


@app.post("/model-configs")
async def create_model_config(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    model_name: str = Form(...),
    group_name: str = Form(""),
    site_id: int = Form(...),
    rate_label: str = Form(...),
    api_key: str = Form(""),
    sort_order: int = Form(100),
    enabled: str | None = Form(None),
):
    form = {
        "model_name": model_name,
        "group_name": group_name,
        "site_id": site_id,
        "rate_label": rate_label,
        "api_key": api_key,
        "sort_order": sort_order,
        "enabled": enabled == "on",
    }
    try:
        db.create_model_probe_config(
            ModelProbeConfigInput(
                model_name=model_name,
                group_name=group_name,
                site_id=site_id,
                rate_label=rate_label,
                api_key=api_key,
                sort_order=sort_order,
                enabled=enabled == "on",
            )
        )
    except ValidationError as exc:
        return templates.TemplateResponse(
            request,
            "model_config_form.html",
            model_config_form_context(db, mode="new", form=form, error=str(exc)),
            status_code=400,
        )
    return redirect("/model-configs")


@app.get("/model-configs/{config_id}/edit", response_class=HTMLResponse)
async def edit_model_config_page(
    request: Request,
    config_id: int,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    config = db.get_model_probe_config(config_id)
    if not config:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request,
        "model_config_form.html",
        model_config_form_context(db, mode="edit", config=config),
    )


@app.post("/model-configs/{config_id}")
async def update_model_config(
    request: Request,
    config_id: int,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    model_name: str = Form(...),
    group_name: str = Form(""),
    site_id: int = Form(...),
    rate_label: str = Form(...),
    api_key: str = Form(""),
    sort_order: int = Form(100),
    enabled: str | None = Form(None),
):
    form = {
        "id": config_id,
        "model_name": model_name,
        "group_name": group_name,
        "site_id": site_id,
        "rate_label": rate_label,
        "api_key": api_key,
        "sort_order": sort_order,
        "enabled": enabled == "on",
    }
    try:
        db.update_model_probe_config(
            config_id,
            ModelProbeConfigInput(
                model_name=model_name,
                group_name=group_name,
                site_id=site_id,
                rate_label=rate_label,
                api_key=api_key,
                sort_order=sort_order,
                enabled=enabled == "on",
            ),
        )
    except ValidationError as exc:
        return templates.TemplateResponse(
            request,
            "model_config_form.html",
            model_config_form_context(db, mode="edit", config=form, error=str(exc)),
            status_code=400,
        )
    except KeyError:
        raise HTTPException(status_code=404)
    return redirect("/model-configs")


@app.post("/model-configs/{config_id}/delete")
async def delete_model_config(
    config_id: int,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    db.delete_model_probe_config(config_id)
    return redirect("/model-configs")


@app.post("/settings/model-probe-interval")
async def update_model_probe_interval(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    refresh_interval_seconds: int | None = Form(None),
    refresh_interval_minutes: int | None = Form(None),
):
    interval = (
        refresh_interval_seconds
        if refresh_interval_seconds is not None
        else refresh_interval_minutes
    )
    if interval is None:
        raise HTTPException(status_code=400, detail="模型探测间隔不能为空")
    try:
        db.update_model_probe_interval(interval)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if is_async_request(request):
        return Response(status_code=204)
    return redirect("/model-configs")


@app.post("/notifications")
async def update_notifications(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    enabled: str = Form("0"),
    webhook_url: str = Form(""),
    secret: str = Form(""),
    extra: str = Form(""),
):
    db.update_notification_settings(
        NotificationSettings(
            provider="dingtalk",
            enabled=enabled == "1",
            webhook_url=webhook_url,
            secret=secret,
            extra=extra,
        )
    )
    if is_async_request(request):
        return Response(status_code=204)
    return redirect("/notifications")


@app.get("/dashboard/rows", response_class=HTMLResponse)
async def dashboard_rows(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    type: str = "",
    status: str = "",
):
    rows = db.list_sites_with_latest(type_filter=type, status_filter=status)
    return templates.TemplateResponse(
        request,
        "_dashboard_rows.html",
        {
            "rows": rows,
        },
    )


@app.get("/sites", response_class=HTMLResponse)
async def sites_page(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    sites = db.list_sites()
    api_key_masks = {
        site.id: mask_secret(db.secret_box.decrypt(site.api_key_encrypted)) for site in sites
    }
    return templates.TemplateResponse(
        request,
        "sites.html",
        {"sites": sites, "api_key_masks": api_key_masks},
    )


@app.get("/sites/new", response_class=HTMLResponse)
async def new_site_page(request: Request, _: None = Depends(require_login)):
    return templates.TemplateResponse(
        request,
        "site_form.html",
        {
            "mode": "new",
            "site": None,
            "error": "",
            "api_key_mask": "",
        },
    )


@app.post("/sites")
async def create_site(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    name: str = Form(...),
    type: str = Form(...),
    base_url: str = Form(...),
    api_key: str = Form(...),
    refresh_interval_minutes: int = Form(30),
    enabled: str | None = Form(None),
    notes: str = Form(""),
):
    try:
        db.create_site(
            SiteInput(
                name=name,
                type=type,
                base_url=base_url,
                api_key=api_key,
                refresh_interval_minutes=db.get_global_refresh_interval(),
                enabled=enabled == "on",
                notes=notes,
            )
        )
    except ValidationError as exc:
        return templates.TemplateResponse(
            request,
            "site_form.html",
            {
                "mode": "new",
                "site": None,
                "error": str(exc),
                "form": {
                    "name": name,
                    "type": type,
                    "base_url": base_url,
                    "refresh_interval_minutes": db.get_global_refresh_interval(),
                    "enabled": enabled == "on",
                    "notes": notes,
                },
                "api_key_mask": "",
            },
            status_code=400,
        )
    return redirect("/sites")


@app.get("/sites/{site_id}/edit", response_class=HTMLResponse)
async def edit_site_page(
    request: Request,
    site_id: int,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    site = db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request,
        "site_form.html",
        {
            "mode": "edit",
            "site": site,
            "error": "",
            "api_key_mask": mask_secret(db.secret_box.decrypt(site.api_key_encrypted)),
        },
    )


@app.post("/sites/{site_id}")
async def update_site(
    request: Request,
    site_id: int,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    name: str = Form(...),
    type: str = Form(...),
    base_url: str = Form(...),
    api_key: str = Form(...),
    refresh_interval_minutes: int = Form(30),
    enabled: str | None = Form(None),
    notes: str = Form(""),
):
    existing = db.get_site(site_id)
    if not existing:
        raise HTTPException(status_code=404)
    effective_api_key = (
        api_key
        if api_key.strip()
        else db.secret_box.decrypt(existing.api_key_encrypted)
    )
    try:
        db.update_site(
            site_id,
            SiteInput(
                name=name,
                type=type,
                base_url=base_url,
                api_key=effective_api_key,
                refresh_interval_minutes=db.get_global_refresh_interval(),
                enabled=enabled == "on",
                notes=notes,
            ),
        )
    except ValidationError as exc:
        site = db.get_site(site_id)
        return templates.TemplateResponse(
            request,
            "site_form.html",
            {
                "mode": "edit",
                "site": site,
                "error": str(exc),
                "api_key_mask": "",
            },
            status_code=400,
        )
    except KeyError:
        raise HTTPException(status_code=404)
    return redirect("/sites")


@app.post("/sites/{site_id}/delete")
async def delete_site(
    site_id: int,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
):
    db.delete_site(site_id)
    return redirect("/sites")


@app.post("/settings/refresh-interval")
async def update_global_refresh_interval(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    refresh_interval_minutes: int = Form(...),
):
    try:
        db.update_global_refresh_interval(refresh_interval_minutes)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if is_async_request(request):
        return Response(status_code=204)
    return redirect("/")


@app.post("/sites/{site_id}/refresh")
async def refresh_site(
    request: Request,
    site_id: int,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    settings: Settings = Depends(settings_dep),
):
    site = db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404)
    await collect_site(db, settings, site)
    if is_async_request(request):
        return Response(status_code=204)
    return redirect("/")


@app.post("/refresh-all")
async def refresh_all(
    request: Request,
    _: None = Depends(require_login),
    db: Database = Depends(db_dep),
    settings: Settings = Depends(settings_dep),
):
    await collect_all_enabled_sites(db, settings)
    if is_async_request(request):
        return Response(status_code=204)
    return redirect("/")
