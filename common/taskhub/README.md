# taskhub — 任务队列网关

HTTP 客户端用于访问 TaskHub 的设备调度队列和旧商品队列。生产的 Server 和 Web 由 Docker Compose 运行，独立 Windows Worker 经公网 Nginx 和内网穿透连接 Docker Web。Server 用专用 MySQL 库保存调度状态，Redis Pub/Sub 用于唤醒领单和广播任务变更。 [Docker 生产部署](../../docs/TaskHub环境安装与部署.md#server)

## Worker 配置

```dotenv
# 生产 Worker 仓库根 .env，口令在本机填写。
TASKHUB_BASE_URL=https://taskhub.waai.space
TASKHUB_TOKEN=
DEVICE_ID=worker-example-01
```

地址填到域名及可选端口，客户端会拼接接口路径。同机开发时用 `http://127.0.0.1:8088`。`TASKHUB_TOKEN` 填目标网关的口令，客户端也接受兼容环境变量 `GATEWAY_TOKEN`。实际口令留在本机 `.env`，请求时通过 `X-Auth-Token` 发送。

## 设备调度队列

Windows Worker 从仓库根目录运行 `python -m scheduler`，按 `DEVICE_ID` 领取任务、续租并回报结果。业务入口可专注实现 `run(payload)`。在应用代码中，调用 `ensure_lease()` 可检查当前执行批次是否仍有效。 [任务实现约定](../../apps/README.md) · [调度协议](../../docs/任务节点与上下游协议.md)

客户端的 `take_dispatch_task` 调用 `GET /dispatch/next`。`wait_seconds` 映射到查询参数 `timeout`，服务端允许空队列等待 0 到 120 秒，默认 20 秒。客户端 HTTP 超时为 `wait_seconds + 15`，服务端等不到任务时返回 HTTP 204，客户端转为 `None`。请求可能实际领单，检查生产链路使用 `https://taskhub.waai.space/health`。

领取后可用 `normalize_dispatch_envelope` 取得 `task_id`、`job`、`device_id`、`payload` 和 `env_packages`。续租和确认使用本次领取的 `run_id`。调用 `ack_dispatch_task` 时直接传原始任务对象可自动提取批次标识和租约时间，`ok` 和 `result` 取自实际执行结果。

## 旧商品队列

旧渠道商品任务按 `channel` 和 `shop` 分组。查询用 `list_statuses`。抖店等应用的兼容 `mode=loop` 使用 `take_task` 领取，再用 `ack_task` 回报实际处理结果。需要直连独立旧网关 `https://hub.waai.space` 时，为该客户端指定旧网关地址和专用口令。Server 侧查询和复制旧网关任务用 `TASKHUB_LEGACY_BASE_URL` 和 `TASKHUB_LEGACY_TOKEN`。以下示例查询当前环境配置指向的队列。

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
