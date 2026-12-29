# 恩零设备调度客户端

根目录 `.env` 配置 `TASKHUB_BASE_URL`、`TASKHUB_TOKEN` 和 `DEVICE_ID`，执行 `python -m scheduler` 常驻领单。

`TaskHubClient` 使用 `take_dispatch_task` 领取任务、`renew_dispatch_lease` 续租、`ack_dispatch_task` 上报结果。应用执行单个任务，在不可重复的写操作前调用 `taskhub_gateway.lease.ensure_lease()`。失去租约后停止写入。

历史商品数据保留在原库。需要重新执行时先核对平台回执，再通过设备调度创建单次任务。
