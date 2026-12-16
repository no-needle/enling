# apps — 具体任务入口

本目录是本地 CLI 和 Windows Worker 共用的业务入口。新任务的开发、配置和单 Worker 联调见 [爬虫与 RPA 脚本开发配置指南](../docs/爬虫与RPA脚本开发配置指南.md)。

## 本机联调

从仓库根目录运行 `python -m apps list` 查看已注册的应用。给本机 CLI 传入一个包含 `job` 和 `payload` 的 JSON 文件。首轮联调可创建 `apps/jobs/feishu_prepare.local.json`，用已有测试表配置和测试记录验证只读的飞书准备任务。

```json
{
  "job": "feishu_prepare_product",
  "env_packages": ["doudian"],
  "payload": {
    "platform": "doudian",
    "source": { "record_id": "rec测试记录" }
  }
}
```

```powershell
python -m apps apps/jobs/feishu_prepare.local.json
```

抖店上架的 `payload.task_params` 接收完整商品字段，例如类目、标题、`选择素材` 和 `规格模版名称`。发布时可下载压缩包并按模板名查飞书关联表补全规格。省略 `cdp_url` 时按 `CHROME_CDP`、业务 `*_CHROME_CDP`、`http://127.0.0.1:9222` 依次取值。用发布 JSON 联调前，按平台核对提交和回写开关。 [任务 JSON 与试跑参数](jobs/README.md)

与调度器一致：队列消息同形（`job` + `payload`），调度信封另含 `task_id` / `device_id`（见 `apps/jobs/dispatch.example.json`）。

**两层职责**

| 层 | 入口 | 做什么 |
|----|------|--------|
| 设备调度 | `python -m scheduler` | 按 `DEVICE_ID` 拉任意 job → `run_job` → ack |
| 业务任务 | `doudian_publish` 等 | 单条发布显式用 `mode=once`；`loop` 用于兼容旧商品队列 |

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
| `feishu_prepare_product` | `apps.feishu.prepare_product` | 本页的只读准备 JSON |
| `doudian_publish` | `apps.doudian_publish` | [抖店发布参数](jobs/doudian_publish.example.json) |
| `tmall_publish` | `apps.tmall_publish` | [天猫发布参数](jobs/tmall_publish.example.json) |
| `pdd_publish` | `apps.pdd_publish` | [拼多多试跑参数](jobs/README.md) |

## 其它入口（兼容）

```powershell
python -m apps run apps/jobs/feishu_prepare.local.json
python -m apps run --help
```

## 调度器

生产在独立 Windows Worker 的仓库根目录 `.env` 中设置 `TASKHUB_BASE_URL=https://taskhub.waai.space`、唯一的 `DEVICE_ID` 和匹配的 `TASKHUB_TOKEN`，按实际业务补充 MySQL、飞书和平台设置。公网 Nginx 经内网穿透转发到 Docker Web。Server 用专用 MySQL 库保存调度状态，Redis Pub/Sub 负责唤醒领单和广播任务变更。 [Docker 生产部署](../docs/TaskHub环境安装与部署.md#server)

Windows Worker 常驻入口为 `python -m scheduler`。同机联调使用 `TASKHUB_BASE_URL=http://127.0.0.1:8088`。单任务参数也会实际领单，验证领取和回报时连接隔离测试网关并使用测试设备。

```powershell
# 从已配置的 Windows Worker 仓库根目录执行
python -m scheduler

# 在隔离的测试 Worker 上使用
python -m scheduler --max-tasks 1 --once-empty-exit
```

也可在 Python 中加载同一份测试 JSON 并调用已注册的应用。

```python
from apps import run_job
from apps.jobfile import load_job_file
spec = load_job_file("apps/jobs/feishu_prepare.local.json")
run_job(spec["job"], spec["payload"])
```
