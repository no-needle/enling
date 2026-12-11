# common — 公共能力

与业务库（`doudian/` 等）、任务入口（`apps/`）分离。

开发时可按业务场景查阅 [公共模块使用手册](../docs/公共模块使用手册.md)，其中包括主要接口、配置及用法。

| 子包 | import | CLI |
|------|--------|-----|
| 飞书 | `from common.feishu import …` | `python -m common.feishu …` |
| 浏览器 | `from common.browser import …` | `python -m common.browser …` |
| MySQL | `from common.db import …` | — |
| 云码打码 | `from common.jfbym import JfbymClient` | — |
| 任务队列 | `from common.taskhub import TaskHubClient`；临时过渡见 `查看队列`/`取任务` | — |
| 环境变量 | `from common.envload import load_envs` | — |
| 运行日志 | `from common.runlog import ensure_run_log, get_logger` | — |

## 分层 `.env`

```text
仓库根 .env          # 仅公共：FEISHU_* / MYSQL_* / JFBYM_* / TASKHUB_*
doudian/.env         # DOUDIAN_*
bianjie/.env         # BIANJIE_*
```

```python
from common.envload import load_envs
load_envs("doudian")  # 先根后业务包
```

各子包细节见对应 `README.md`（云码见 [`jfbym/README.md`](jfbym/README.md)）。
