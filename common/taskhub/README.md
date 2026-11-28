# taskhub — 任务队列网关

对照影刀上架应用 `module3`（`/tasks/next`、`/tasks/ack` 等）。

```bash
# 仓库根 .env（口令勿写进代码）
TASKHUB_BASE_URL=https://hub.example.com
TASKHUB_TOKEN=你的口令
# 兼容：GATEWAY_TOKEN=
```

## 正式用法（推荐）

业务商品队列（channel + shop，如抖店 `mode=loop` 兼容路径）：

```python
from common.taskhub import TaskHubClient

hub = TaskHubClient()
task = hub.take_task("抖音", "某店铺", consumer="robot-01", wait_seconds=5)
if task:
    hub.ack_task(task, ok=True)
```

设备调度队列（多脚本；需网关支持 `/dispatch/next`、`/dispatch/ack`）：

```python
from common.taskhub import TaskHubClient, normalize_dispatch_envelope

hub = TaskHubClient()
raw = hub.take_dispatch_task("waai004", wait_seconds=20)
if raw:
    env = normalize_dispatch_envelope(raw)
    # env: task_id / job / device_id / payload / env_packages
    hub.ack_dispatch_task(env["task_id"], ok=True)
```

常驻 Worker：`python -m scheduler`（读根 `.env` 的 `DEVICE_ID`）。

## 临时过渡（影刀同名过程式）

从影刀 `module3` 搬逻辑时可先写中文函数；底层仍走 `TaskHubClient`：

```python
from common.taskhub import 查看队列, 取任务, 更新任务状态

for t in 查看队列("抖音", "哇爱官方旗舰店", 状态="排队中"):
    print(t.get("link_no"), t.get("record_id"))

task = 取任务("抖音", "哇爱官方旗舰店", consumer="机器人-01")
if task:
    更新任务状态(task, 成功=True)
```

另有：`置任务状态`、`重新入队`。后续应逐步改为 `TaskHubClient`。
