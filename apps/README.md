# apps — 具体任务入口

新任务的开发、配置和单 Worker 联调步骤见 [爬虫与 RPA 脚本开发配置指南](../docs/爬虫与RPA脚本开发配置指南.md)。

## 一键运行（推荐）

**唯一入参：一个 JSON 文件**（含 job + 全部参数）：

```bash
copy apps\jobs\doudian_publish.example.json apps\jobs\doudian_publish.local.json
# 把完整「当前商品」放进 payload.task_params；cdp_url 可省略（默认 127.0.0.1:9222）
python -m apps apps/jobs/doudian_publish.local.json
```

抖店上架：`payload.task_params` = 队列下发的商品字段（类目/标题/`选择素材`/`规格模版名称` 等）。  
不必预写本地素材路径或 `规格模板_list`：上传时下载压缩包；规格按模版名查飞书关联表。  
`cdp_url` 可省略：`CHROME_CDP` → 各业务 `*_CHROME_CDP` → `http://127.0.0.1:9222`。

与调度器一致：队列消息同形（`job` + `payload`），调度信封另含 `task_id` / `device_id`（见 `apps/jobs/dispatch.example.json`）。

**两层职责**

| 层 | 入口 | 做什么 |
|----|------|--------|
| 设备调度 | `python -m scheduler` | 按 `DEVICE_ID` 拉任意 job → `run_job` → ack |
| 业务任务 | `doudian_publish` 等 | 默认 `mode=once` 执行单条；`loop` 仅兼容旧商品队列 |

## 约定

每个任务模块：

- `JOB_NAME: str`
- `run(payload: dict) -> dict`
- import 时 `register(JOB_NAME, run)`
- 关键步骤：`from common.runlog import ensure_run_log, get_logger` → `log.info("步骤:…")`

`run_job` 会自动落盘到 `logs/{job}/时间_pid.log`（默认保留 48h，见 `APP_LOG_*`）。

## 已有任务

| 名 | 模块 | 示例 JSON |
|----|------|-----------|
| `doudian_publish` | `apps.doudian_publish` | `apps/jobs/doudian_publish.example.json` |

## 其它入口（兼容）

```bash
python -m apps list
python -m apps run apps/jobs/xxx.local.json
python -m apps.doudian_publish --record-id recXXX --dry-run
```

## 调度器

设备常驻（多脚本 / 多平台）：

```bash
# 根 .env：TASKHUB_* + DEVICE_ID=waai004
python -m scheduler
python -m scheduler --device-id waai004 --max-tasks 1 --once-empty-exit
```

本地单次跑业务（与调度下发同形）：

```python
from apps import run_job
from apps.jobfile import load_job_file
spec = load_job_file("apps/jobs/xxx.local.json")
run_job(spec["job"], spec["payload"])
```
