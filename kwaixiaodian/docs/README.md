# kwaixiaodian — 快手小店生意通客户端

面向 `syt.kwaixiaodian.com`（协作详情等）。**不做账密登录**：浏览器登录后导入 Cookie → Session 落盘，再调业务接口（对齐 `bianjie` / `doudian`）。

## 生产运行

在独立 Windows Worker 的仓库根目录安装依赖，将业务配置写入 `kwaixiaodian/.env`。在 Worker 本机登录生意通并导入 Cookie，协作视频列表使用该 Worker 的 Session 文件直接请求平台。

TaskHub 负责调度，由独立 Worker 经生产 HTTPS 入口领取和回报任务。生意通客户端的 Cookie 导入和协作查询使用本地会话与平台 HTTP 接口。 [生产入口](https://taskhub.waai.space/) · [TaskHub Docker 部署手册](../../docs/TaskHub环境安装与部署.md#server)

## Session 文件

| 项 | 说明 |
|----|------|
| 默认路径 | `kwaixiaodian/.kwaixiaodian_session.json`（已 gitignore） |
| 结构 | `domain` / `api_base` / `token` / `cookies[]` |
| token | 取自 Cookie `kshop.api_st` |
| 必需 Cookie | `kshop.api_st`、`kshop.api_ph`、`did` |

## 导入 Cookie

1. 浏览器打开并登录 [生意通协作详情](https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail)
2. F12 → Network → 任选 `syt.kwaixiaodian.com` 请求 → 复制 **Cookie** 整段
3. 导入：

```bash
python -m kwaixiaodian session import-cookie --cookie "did=...; kshop.api_st=...; kshop.api_ph=..."
python -m kwaixiaodian session show
```

CDP（可选）：

```bash
# .env: KWAIXIAODIAN_CHROME_CDP=http://127.0.0.1:9222
python -m kwaixiaodian session import-browser
```

## 拉取协作视频列表

```bash
python -m kwaixiaodian photo-list --page-num 1 --page-size 10
python -m kwaixiaodian photo-list --out kwaixiaodian/.photo_list_out.json
```

可选日期（默认按「昨天起近 7 天」自动算当期/对比期）：

```bash
python -m kwaixiaodian photo-list \
  --current-start 2026-11-13 --current-end 2026-11-19 \
  --compare-start 2026-11-06 --compare-end 2026-11-12
```

## 代码调用

```python
from kwaixiaodian import KwaixiaodianClient

client = KwaixiaodianClient()
client.load_session()
data = client.photo_list(page_num=1, page_size=10)
rows = data["data"]["data"]
total = data["data"]["total"]
```

### 协议要点（抓包对齐）

| 项 | 说明 |
|----|------|
| URL | `POST /rest/business/gateway/photo/list` |
| serviceCode | `getSytSlrColltypePhotoListServiceV2` |
| 参数形态 | 一律 `{ "value": [...] }`；`pageNum`/`pageSize` 为数字 |
| 成功码 | `result == 200`（不是 1） |
| 头 | `kpn=KWAIXIAODIAN`、`kpf=PC_WEB`、`trace-id` |

## 环境变量

| 变量 | 含义 |
|------|------|
| `KWAIXIAODIAN_SESSION_FILE` | 自定义 Session 路径 |
| `KWAIXIAODIAN_DOMAIN` | 默认 `syt.kwaixiaodian.com` |
| `KWAIXIAODIAN_API_BASE` | 默认 `https://syt.kwaixiaodian.com` |
| `KWAIXIAODIAN_CHROME_CDP` | CDP（`import-browser`） |

禁止把真实 Cookie / Session 提交进仓库；日志中的 token 已脱敏。

## 模块

| 文件 | 职责 |
|------|------|
| `client.py` | Session + `photo_list` |
| `session_import.py` | Cookie/CDP → session.json |
| `cli.py` | `python -m kwaixiaodian` |
