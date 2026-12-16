# common — 公共能力

公共模块供业务库（如 `doudian/`）及任务入口（`apps/`）复用。生产由独立 Windows Worker 执行业务，经 HTTPS 网关领单，并在需要时连接 MySQL 业务库。TaskHub Server 使用专用 MySQL 调度库和 Redis 通知通道，测试使用独立 SQLite。 [生产入口](https://taskhub.waai.space/) · [Docker 生产部署](../docs/TaskHub环境安装与部署.md#server)

开发时可按业务场景查阅 [公共模块使用手册](../docs/公共模块使用手册.md)，其中包括主要接口、配置及用法。

| 子包 | import | CLI |
|------|--------|-----|
| 飞书 | `from common.feishu import …` | `python -m common.feishu …` |
| 浏览器 | `from common.browser import …` | `python -m common.browser …` |
| MySQL | `from common.db import …` | — |
| 云码打码 | `from common.jfbym import JfbymClient` | — |
| 任务队列 | `from common.taskhub import TaskHubClient`；影刀兼容入口包括 `查看队列` 和 `取任务` | — |
| 环境变量 | `from common.envload import load_envs` | — |
| 运行日志 | `from common.runlog import ensure_run_log, get_logger` | — |

## Worker 分层 `.env`

```text
仓库根 .env          # 公共配置，如 FEISHU_* / MYSQL_* / JFBYM_* / FNYUNHAO_* / TASKHUB_* / DEVICE_ID
doudian/.env         # DOUDIAN_*
bianjie/.env         # BIANJIE_*
```

```python
from common.envload import load_envs
load_envs("doudian")  # 先根后业务包
```

各子包细节见对应 `README.md`（云码见 [`jfbym/README.md`](jfbym/README.md)）。
