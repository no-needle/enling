# 应用运行日志（taskhub_core.runlog）

生产时先区分 Docker Server 日志和执行设备上的应用日志。Docker Server 默认将文件保存于容器 `/var/log/taskhub` 的 `taskhub_logs` 卷。可通过对应项目的 `docker compose logs server` 查看控制台日志，保留现有 Compose 项目名、环境文件和编排参数。Worker 的原始任务日志在执行机器本地，通过后台「任务管理 → 执行记录」可看已按批次回传的日志。 [日志卷与生产运维](../../docs/TaskHub环境安装与部署.md#server)

## 行为

- 每次 `taskhub_sdk.registry.run_job` / 应用 `ensure_run_log(JOB_NAME)`：写一个新文件
- 路径：`{APP_LOG_DIR 或 仓库根/logs}/{app}/{YYYYMMDD_HHMMSS}_{pid}.log`
- 启动时按 mtime 删除超过 `APP_LOG_RETENTION_HOURS`（默认 48）的 `*.log`

## 写应用时

```python
from taskhub_core.runlog import ensure_run_log, get_logger

ensure_run_log(JOB_NAME)  # 经 run_job 时已调用，可再调（同进程同名复用）
log = get_logger(JOB_NAME)
log.info("步骤:解析入参 …")
log.info("步骤:xxx完成 …")
log.exception("步骤失败")  # 在 except 里
```

禁止把完整 token、Webhook、密码打进日志；`task_params` 只用 `summarize_payload` 或打链接编号/记录 id。
