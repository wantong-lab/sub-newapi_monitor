# 渠道余额监控

一个用于监控 `newapi` / `sub2` 普通账户站点的本地 Web 工具。

## 功能

- 站点增删改查：名称、类型、地址、API Key、刷新间隔、启用状态、备注
- 余额看板：最新余额/额度、状态、最后刷新时间、错误信息
- 手动刷新单站或全部站点
- 后台定时刷新启用站点
- Docker 部署，SQLite 数据持久化到 `./data`

## 重要边界

- NewAPI：优先请求 `/api/user/self`，按 `quota / 500000` 转 USD；失败后请求 `/api/usage/token`，再失败回退 `/v1/models` 健康检查。
- Sub2：优先按 CC Switch 的 NewAPI 兼容方式请求 `/api/user/self`，按 `quota / 500000` 转 USD；失败后回退 `/v1/models` 健康检查并显示余额未知。

## 本地运行

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export ADMIN_PASSWORD='change-me'
export APP_SECRET='replace-with-a-long-random-secret'
uvicorn app.main:app --reload
```

打开 `http://127.0.0.1:8000`。

## Docker 运行

```bash
export ADMIN_PASSWORD='change-me'
export APP_SECRET='replace-with-a-long-random-secret'
docker compose up -d --build
```

打开 `http://127.0.0.1:8000`。

## 测试

```bash
pytest
```
