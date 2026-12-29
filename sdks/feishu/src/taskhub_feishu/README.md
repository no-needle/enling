# feishu — 飞书多维表公共库

企业自建应用鉴权 + 多维表（Bitable）增删改查，**不绑定边界 BI**。其它项目可直接：

```python
from taskhub_feishu import BitableClient, FeishuAuth, FeishuApiError, FeishuMediaClient
```

附件下载：`FeishuMediaClient.download_file(file_token, save_path)`（`/drive/v1/medias/.../download`）。

词根采集写飞书表尚未接入；本包先作为可复用备用能力。仓库总览见根 [`README.md`](../README.md)。

## 环境变量

在**仓库根** `.env`（公共）配置：

| 变量 | 作用 |
|------|------|
| `FEISHU_APP_ID` | 企业自建应用 app_id |
| `FEISHU_APP_SECRET` | app_secret（勿提交仓库） |
| `FEISHU_WEBHOOK_URL` | 群机器人默认 Webhook |
| `FEISHU_WEBHOOK_<NAME>` | 按场景命名，如 `FEISHU_WEBHOOK_ALERT` |

表维度参数在调用时传入：`app_token`、`table_id`（以及单条的 `record_id`）。  
群通知：`channel="alert"` → 读 `FEISHU_WEBHOOK_ALERT`，缺则回落 `FEISHU_WEBHOOK_URL`。

飞书客户端默认使用 `https://open.feishu.cn`。需更换接口基址时，构造客户端传入 `base_url`。

## CLI 自检

在仓库根目录：

```bash
python -m taskhub_feishu list-records --app-token <app_token> --table-id <table_id> --max-pages 1
python -m taskhub_feishu notify --text "探活" [--channel alert]
```

可选：`--filter`（飞书筛选公式）、`--page-size`。成功把记录 JSON 打到 stdout。

## 代码用法

```python
from taskhub_feishu import BitableClient

client = BitableClient(app_id="cli_xxx", app_secret="xxx")

# 列表（分页，受 max_pages 保护）
items = client.list_records(app_token, table_id, page_size=100, max_pages=5)

# 单条 CRUD
created = client.create_record(app_token, table_id, {"字段名": "值"})
one = client.get_record(app_token, table_id, record_id)
client.update_record(app_token, table_id, record_id, {"字段名": "新值"})
client.delete_record(app_token, table_id, record_id)

# 批量（单次条数有官方上限，大体量请上层分块）
client.batch_create_records(app_token, table_id, [{"fields": {...}}, ...])
client.batch_update_records(app_token, table_id, [{"record_id": "...", "fields": {...}}, ...])
client.batch_delete_records(app_token, table_id, ["rec_xxx", ...])
```

业务失败（HTTP 常仍为 200，但 JSON `code != 0`）抛 `FeishuApiError`（含 `code` / `msg` / `body`）。

群通知：

```python
from taskhub_feishu import FeishuWebhookClient, notify_text

notify_text("上架失败：…", channel="publish")
FeishuWebhookClient(channel="alert").send_post("告警", ["店铺=…", "原因=…"])
```

## 模块

| 文件 | 作用 |
|------|------|
| `auth.py` | `tenant_access_token` 申请与本地缓存（提前约 60s 视为过期） |
| `bitable.py` | 多维表 list / 单条 CRUD / batch_* |
| `media.py` | 附件 / file_token 下载 |
| `webhook.py` | 群自定义机器人 Webhook |
| `__main__.py` | `python -m taskhub_feishu` |
| `__init__.py` | 导出客户端与异常 |

## 鉴权要点

1. `POST /open-apis/auth/v3/tenant_access_token/internal` 用 `app_id` + `app_secret` 换 token  
2. 业务请求头：`Authorization: Bearer {token}`  
3. token 约 2 小时有效；本库缓存复用，避免每次 bitable 都重新申请  

## 依赖

| 库 | 用途 |
|----|------|
| `requests` | 调飞书开放平台 |
| `python-dotenv` | CLI 加载 `.env` |

标准库：`time`（token 过期）、`typing`、`json`（CLI 输出）、`os` / `sys`（环境与退出码）。

## 与 bianjie 的关系

- `bianjie`：边界 BI 登录与词根接口  
- `feishu`：独立飞书能力；当前 `verify dy-root` **不写表**  
- 两者通过仓库根 `.env` 配不同前缀变量，可同进程分别实例化使用  
