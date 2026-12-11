# taskhub — 任务队列网关

HTTP 客户端用于访问 TaskHub 的设备调度队列和旧商品队列。生产的 Server 和 Web 由 Docker Compose 运行，设备调度由独立 Windows Worker 处理。Server 的调度状态仍保存在 SQLite 卷，MySQL 用于业务，Redis 基础设施当前尚未接入 TaskHub。 [Docker 生产部署](../../docs/TaskHub-Docker部署.md)

## Worker 配置

```dotenv
# 仓库根 .env（口令勿写进代码）
TASKHUB_BASE_URL=https://hub.example.com
TASKHUB_TOKEN=你的口令
DEVICE_ID=测试设备编号
```

地址填 Worker 可访问的 HTTPS 入口，保留域名及可选端口。客户端也接受兼容环境变量 `GATEWAY_TOKEN`。

## 设备调度队列

Windows Worker 从仓库根目录运行 `python -m scheduler`，按 `DEVICE_ID` 领取任务、续租并回报结果。业务入口可专注实现 `run(payload)`。在应用代码中，调用 `ensure_lease()` 可检查当前执行批次是否仍有效。 [任务实现约定](../../apps/README.md) · [调度协议](../../docs/任务节点与上下游协议.md)

客户端的 `take_dispatch_task` 调用 `/dispatch/next`；空队列返回 `None`。领取后可用 `normalize_dispatch_envelope` 取得 `task_id`、`job`、`device_id`、`payload` 和 `env_packages`。续租和确认使用本次领取的 `run_id`。调用 `ack_dispatch_task` 时直接传原始任务对象可自动提取批次标识和租约时间，`ok` 和 `result` 取自实际执行结果。

## 旧商品队列

旧渠道商品任务按 `channel` 和 `shop` 分组。查询用 `list_statuses`。抖店等应用的兼容 `mode=loop` 使用 `take_task` 领取，再用 `ack_task` 回报实际处理结果。以下示例只查询队列。

```python
from common.envload import load_envs
from common.taskhub import TaskHubClient

load_envs()
hub = TaskHubClient()
items = hub.list_statuses("抖音", "测试店铺", status="排队中", limit=10)
```

## 影刀兼容入口

原有脚本可继续使用 `查看队列`、`取任务`、`更新任务状态`、`置任务状态` 和 `重新入队`。这些函数内部调用 `TaskHubClient`。

```python
from common.envload import load_envs
from common.taskhub import 查看队列

load_envs()
for task in 查看队列("抖音", "测试店铺", 状态="排队中", limit=10):
    print(task.get("link_no"), task.get("record_id"))
```
