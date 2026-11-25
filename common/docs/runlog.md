# 应用运行日志（common.runlog）

## 行为

- 每次 `apps.run_job` / 应用 `ensure_run_log(JOB_NAME)`：写一个新文件
- 路径：`{APP_LOG_DIR 或 仓库根/logs}/{app}/{YYYYMMDD_HHMMSS}_{pid}.log`
- 启动时按 mtime 删除超过 `APP_LOG_RETENTION_HOURS`（默认 48）的 `*.log`

## 写应用时

```python
from common.runlog import ensure_run_log, get_logger

ensure_run_log(JOB_NAME)  # 经 run_job 时已调用，可再调（同进程同名复用）
log = get_logger(JOB_NAME)
log.info("步骤:解析入参 …")
log.info("步骤:xxx完成 …")
log.exception("步骤失败")  # 在 except 里
```

禁止把完整 token、Webhook、密码打进日志；`task_params` 只用 `summarize_payload` 或打链接编号/记录 id。
