import importlib

from fastapi.testclient import TestClient


def load_app(monkeypatch, tmp_path):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("APP_SECRET", "secret")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.sqlite3"))
    import app.main as main

    return importlib.reload(main).app


def test_dashboard_requires_login(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_create_edit_delete_site(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    login = client.post("/login", data={"password": "pw"}, follow_redirects=False)
    assert login.status_code == 303

    created = client.post(
        "/sites",
        data={
            "name": "站点A",
            "type": "newapi",
            "base_url": "example.com",
            "api_key": "sk-test",
            "refresh_interval_minutes": "15",
            "enabled": "on",
            "notes": "hello",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303

    sites_page = client.get("/sites")
    assert "站点A" in sites_page.text
    assert "newapi" in sites_page.text

    edited = client.post(
        "/sites/1",
        data={
            "name": "站点B",
            "type": "sub2",
            "base_url": "https://sub.example.com",
            "api_key": "sk-test-2",
            "refresh_interval_minutes": "30",
            "enabled": "on",
            "notes": "",
        },
        follow_redirects=False,
    )
    assert edited.status_code == 303
    assert "站点B" in client.get("/sites").text

    deleted = client.post("/sites/1/delete", follow_redirects=False)
    assert deleted.status_code == 303
    assert "站点B" not in client.get("/sites").text


def test_notifications_page_and_save(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    client.post("/login", data={"password": "pw"}, follow_redirects=False)

    page = client.get("/notifications")
    assert "钉钉机器人" in page.text
    assert "通知配置" in page.text

    response = client.post(
        "/notifications",
        data={
            "enabled": "1",
            "webhook_url": "https://example.com/webhook",
            "secret": "abc",
            "extra": "note",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    saved = client.get("/notifications")
    assert "https://example.com/webhook" in saved.text
    assert 'value="1"' in saved.text or "通知已开启" in saved.text


def test_models_page_frontend(monkeypatch, tmp_path):
    main_app = load_app(monkeypatch, tmp_path)
    client = TestClient(main_app)
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    client.post(
        "/sites",
        data={
            "name": "模型站",
            "type": "newapi",
            "base_url": "https://example-model.test",
            "api_key": "sk-test",
            "refresh_interval_minutes": "15",
            "enabled": "on",
            "notes": "",
        },
        follow_redirects=False,
    )
    config_response = client.post(
        "/model-configs",
        data={
            "model_name": "GPT-5.5",
            "group_name": "福利分组",
            "site_id": "1",
            "rate_label": "0.64x",
            "api_key": "sk-model",
            "sort_order": "10",
            "enabled": "on",
        },
        follow_redirects=False,
    )
    assert config_response.status_code == 303
    main_app.state.db.insert_model_probe_snapshot(
        config_id=1,
        first_token_latency_ms=5696,
        ping_ms=8,
        status="ok",
    )

    page = client.get("/models")
    assert page.status_code == 200
    assert "渠道模型监控" in page.text
    assert "近 60 次记录" in page.text
    assert "GPT-5.5" in page.text
    assert "福利分组" in page.text
    assert "example-model.test" in page.text
    assert "0.64x 倍率" in page.text
    assert "对话延迟" in page.text
    assert "5696ms" in page.text
    assert "100.00%" in page.text
    assert "平均可用率" in page.text
    assert "每 60 秒探测" in page.text
    assert "data-async-model-refresh" in page.text
    assert "data-model-card" in page.text
    assert "data-channel-row" in page.text
    assert "waitForProbeTask" in page.text
    assert 'id="model-content"' in page.text

    notifications = client.get("/notifications")
    assert "渠道模型监控" in notifications.text

    configs = client.get("/model-configs")
    assert "模型配置" in configs.text
    assert "模型探测间隔（秒）" in configs.text
    assert "专用 Key" in configs.text
    assert "GPT-5.5" in configs.text
    assert "API Key" in client.get("/model-configs/new").text

    response = client.post(
        "/settings/model-probe-interval",
        data={"refresh_interval_seconds": "120"},
        headers={"X-Requested-With": "fetch"},
    )
    assert response.status_code == 204
    assert "每 120 秒探测" in client.get("/models").text


def test_dashboard_hides_balance_unit(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    client.post(
        "/sites",
        data={
            "name": "站点A",
            "type": "sub2",
            "base_url": "https://example.com",
            "api_key": "sk-test",
            "refresh_interval_minutes": "15",
            "enabled": "on",
            "notes": "",
        },
        follow_redirects=False,
    )

    page = client.get("/")
    assert "quota" not in page.text


def test_dashboard_formats_checked_at(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    client.post(
        "/sites",
        data={
            "name": "站点A",
            "type": "sub2",
            "base_url": "https://example.com",
            "api_key": "sk-test",
            "refresh_interval_minutes": "15",
            "enabled": "on",
            "notes": "",
        },
        follow_redirects=False,
    )

    page = client.get("/")
    assert "T04:" not in page.text
    assert "UTC+8" not in page.text
    assert "把余额风险放到第一屏" not in page.text
    assert "仪表盘 · 余额与可用性" not in page.text


def test_dashboard_updates_global_refresh_interval(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    client.post(
        "/sites",
        data={
            "name": "站点A",
            "type": "sub2",
            "base_url": "https://example.com",
            "api_key": "sk-test",
            "refresh_interval_minutes": "15",
            "enabled": "on",
            "notes": "",
        },
        follow_redirects=False,
    )

    response = client.post(
        "/settings/refresh-interval",
        data={"refresh_interval_minutes": "5"},
        headers={"X-Requested-With": "fetch"},
    )
    assert response.status_code == 204
    dashboard = client.get("/")
    assert "整体刷新间隔" not in dashboard.text
    sites_page = client.get("/sites")
    assert "整体刷新间隔" in sites_page.text
    assert "/sites/1/refresh-interval" not in sites_page.text


def test_sites_page_has_single_add_button(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    page = client.get("/sites")
    assert page.text.count("新增站点") == 1
    assert "自动刷新已启用" not in page.text
    assert "搜索当前页面内容" not in page.text
    assert "列表页只处理站点数据" not in page.text
    assert "整体刷新间隔（分钟）" in page.text


def test_sites_refresh_interval_save_stays_on_page(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    response = client.post(
        "/settings/refresh-interval",
        data={"refresh_interval_minutes": "5"},
        headers={"X-Requested-With": "fetch"},
    )
    assert response.status_code == 204
    assert "站点信息监控" in client.get("/sites").text


def test_dashboard_refresh_label_uses_global_interval(monkeypatch, tmp_path):
    client = TestClient(load_app(monkeypatch, tmp_path))
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    page = client.get("/")
    assert "自动每 30 分钟刷新" in page.text
    client.post(
        "/settings/refresh-interval",
        data={"refresh_interval_minutes": "5"},
        headers={"X-Requested-With": "fetch"},
    )
    assert "自动每 5 分钟刷新" in client.get("/").text


def test_async_refresh_does_not_redirect(monkeypatch, tmp_path):
    main_app = load_app(monkeypatch, tmp_path)
    client = TestClient(main_app)
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    client.post(
        "/sites",
        data={
            "name": "站点A",
            "type": "sub2",
            "base_url": "https://example.com",
            "api_key": "sk-test",
            "refresh_interval_minutes": "15",
            "enabled": "on",
            "notes": "",
        },
        follow_redirects=False,
    )

    import app.main as main

    async def fake_collect_site(db, settings, site):
        db.insert_snapshot(
            site_id=site.id,
            balance_value=12.3,
            balance_unit="",
            status="ok",
            raw_summary="ok",
        )

    monkeypatch.setattr(main, "collect_site", fake_collect_site)
    response = client.post(
        "/sites/1/refresh",
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )
    assert response.status_code == 204
    rows = client.get("/dashboard/rows")
    assert "12.3" in rows.text


def test_model_probe_refresh_writes_snapshot(monkeypatch, tmp_path):
    main_app = load_app(monkeypatch, tmp_path)
    client = TestClient(main_app)
    client.post("/login", data={"password": "pw"}, follow_redirects=False)
    client.post(
        "/sites",
        data={
            "name": "模型站",
            "type": "newapi",
            "base_url": "https://example.com",
            "api_key": "sk-test",
            "refresh_interval_minutes": "15",
            "enabled": "on",
            "notes": "",
        },
        follow_redirects=False,
    )
    client.post(
        "/model-configs",
        data={
            "model_name": "gpt-test",
            "group_name": "default",
            "site_id": "1",
            "rate_label": "0.1x",
            "sort_order": "10",
            "enabled": "on",
        },
        follow_redirects=False,
    )

    import app.main as main
    from app.model_probe import ModelProbeResult

    async def fake_probe_model_config(db, settings, config):
        db.insert_model_probe_snapshot(
            config_id=config.id,
            first_token_latency_ms=123,
            ping_ms=8,
            status="ok",
        )
        return ModelProbeResult(123, 8, "ok")

    monkeypatch.setattr(main, "probe_model_config", fake_probe_model_config)
    response = client.post(
        "/models/1/refresh",
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "running"
    assert payload["task_id"]
    assert client.get(f"/models/refresh-tasks/{payload['task_id']}").json()["status"] == "done"
    rows = main_app.state.db.list_model_probe_rows()
    assert rows[0].latest_snapshot is not None
    assert rows[0].latest_snapshot.first_token_latency_ms == 123
