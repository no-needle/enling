# spider/p1 — 多业务库 + 公共能力 + 任务入口

| 层 | 包 | 文档 |
|----|------|------|
| 业务库 | [`bianjie/`](bianjie/)、[`doudian/`](doudian/)、[`kwaixiaodian/`](kwaixiaodian/)、[`tmall/`](tmall/) | 各包 [`docs/`](doudian/docs/) |
| 任务 | [`apps/`](apps/) | [apps/README.md](apps/README.md) |
| 公共 | [`common/`](common/)（feishu / browser / db / jfbym / taskhub） | [common/README.md](common/README.md) |

约定见 [`AGENTS.md`](AGENTS.md)。风控见 [`docs/风控说明.md`](docs/风控说明.md)。

## 仓库结构

```text
bianjie/ doudian/ kwaixiaodian/ tmall/   # 业务库
apps/                                    # 可调度任务入口
common/                                  # 公共能力
  feishu/ browser/ db/ taskhub/
tests/ docs/
.env.example
```

## 安装

```bash
python -m pip install -r requirements.txt
copy .env.example .env
copy bianjie\.env.example bianjie\.env
copy doudian\.env.example doudian\.env
```

- **根 `.env`**：只放公共（`FEISHU_*` / `MYSQL_*` / `JFBYM_*` / `TASKHUB_*`）
- **业务 `.env`**：如 `bianjie/.env`、`doudian/.env`（见各包 `.env.example`）
- 加载：`common.envload.load_envs("doudian")`（先根后包）

## 快速入口

```bash
python -m bianjie login
python -m doudian session show
python -m apps.doudian_publish --record-id recXXX
python -m common.feishu list-records --app-token <app_token> --table-id <table_id> --max-pages 1
python -m common.browser import-cookie --cookie "..."
python -m pytest -v
```

## 依赖总览

| 库 | 用途 |
|----|------|
| `requests` | HTTP；Session / 飞书 |
| `cryptography` | 边界 BI 加解密 |
| `python-dotenv` | 加载 `.env` |
| `playwright` | Chrome CDP |
| `pymysql` | `common.db` |
| `pytest` / `responses` | 单测 |
