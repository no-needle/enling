# taskhub_server — 双队列调度网关（MVP）

本仓 **FastAPI + SQLite** 实现：

| 队列 | 路径 | 谁用 |
|------|------|------|
| 渠道队列（兼容） | `/tasks/*`、`/task-statuses`、`/task-status` | 旧 channel+shop 商品单；`take_task` / `mode=loop` |
| 任务队列（多脚本） | `/dispatch/next`、`/dispatch/ack` | `python -m scheduler` |
| 管理 | `/api/admin/*` | Vue 管理页 |

先在管理页 **应用** 登记可调度脚本（`job_name` / 默认参数 / env_packages），创建任务时**必须选择已启用应用**。  
还可指定：定时计划（立即 / 定点一次 / cron）、优先级、是否指定设备、payload 任务参数。

与现有 [`common/taskhub`](../common/taskhub/client.py) 客户端路径、字段对齐；**不替代**现网远程网关，本地把 `TASKHUB_BASE_URL` 指过来即可联调。

## 启动后端

```bash
pip install -r requirements.txt
python -m taskhub_server
# 默认 http://127.0.0.1:8088
# 可选：--port 8088 --reload
```

环境变量：

| 变量 | 说明 |
|------|------|
| `TASKHUB_TOKEN` / `GATEWAY_TOKEN` | 非空则校验 `X-Auth-Token`；空则开发态不鉴权 |
| `TASKHUB_DB_PATH` | SQLite 路径，默认 `taskhub_server/data/hub.db` |
| `TASKHUB_SEED` | 默认 `1`：空库写入示例任务；`0` 关闭 |
| `TASKHUB_HOST` / `TASKHUB_PORT` | 监听地址 |
| `TASKHUB_LEASE_SECONDS` | 领取租约秒数（默认 600）；超时未 ack 回收为「排队中」 |
| `TASKHUB_HEARTBEAT_TIMEOUT_SEC` | 设备/RPA 心跳超时（默认 90）视为离线 |
| `SCHEDULER_HEARTBEAT_SECONDS` | Worker 上报间隔（默认 30） |

调度语义：`BEGIN IMMEDIATE` + `status=排队中` 条件更新保证单消费者；ack 对终态幂等；后台 tick 回收过期租约并晋级到期计划。

心跳：`POST /api/heartbeat/device`（设备在线）+ `POST /api/heartbeat/rpa`（RPA 服务）；`python -m scheduler` 会双报。管理端「设备」页展示在线状态。

## 启动前端

```bash
cd web/taskhub-admin
npm install
npm run dev
# http://127.0.0.1:5173 ，Vite 代理到 8088
```

页面：总览 / 应用 / 设备 / 店铺（含子账号）/ **任务队列**（多脚本调度，可选店铺·子账号·设备）/ 渠道队列（兼容旧商品单）/ 运行日志。顶部可填 Token（若后端开了鉴权）。

## Worker 联调

```bash
# 根 .env
# TASKHUB_BASE_URL=http://127.0.0.1:8088
# TASKHUB_TOKEN=（与网关一致，或都留空）
# DEVICE_ID=waai004

python -m scheduler --max-tasks 1 --once-empty-exit
```

## 单测

```bash
python -m pytest tests/test_taskhub_server_api.py -q
```
