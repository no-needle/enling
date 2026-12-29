# kwaixiaodian — 快手小店生意通客户端

恩零 通过员工账号登录生意通，按天采集合作视频。旧的手工 Cookie 导入命令仍可用于调试。

## 生产运行

### 首次使用

1. 更新 Server、Web 及可领单的 Worker，重启 Server 后会补登记首页、分页和两个飞书应用。Worker 依赖沿用根目录 `requirements.txt`，采集设备需要已登录 Windows 桌面并安装 Chrome。根目录 `.env` 沿用 恩零 和 `MYSQL_*` 配置，采集选项见 [业务配置示例](../.env.example)。
2. 在「账号管理」添加账号组，选择快手，账号组名称填写生意通显示的完整店名。添加员工账号，填写登录手机号、密码和允许登录的设备。账号栏可填员工名称，登录优先使用手机号，手机号为空时取账号栏。任务 JSON 不填密码。
3. 在「任务管理」新增「快手合作视频采集」，选店铺。只有一个启用账号时可留空账号，有多个时指定一个。第一次建议只采集，把参数设为下方内容。

```json
{"sync_video": false, "check_delivery": false}
```

首次执行会在统一 CDP 浏览器中打开隔离的登录窗口。验证码由公共短信模块读取，遇到手动验证请在 180 秒内完成，并让合作内容明细菜单和店铺名称可见。登录选择器来自影刀 `selectorsV2.xml`，店名校验是新增保护。后续按店铺和登录账号复用本机缓存。更换员工或撤销授权时请清理对应的本机会话文件。

默认按北京时间复核前天、采集昨天。补采可添加 `"start_date":"2026-01-01","end_date":"2026-01-03"`，含首尾两天。任务输出显示批次号、每日条数和总数。历史补采用业务日期作为飞书「采集日期」，不同于影刀使用执行当天的做法，切换时要核对历史日期。

### 定时采集和拆分

创建「快手合作视频采集」并选择定时计划即可。每个日期先保存第一页，其余页交给同一登录设备上的「快手合作视频采集（分页）」。应用默认并发 3，实际还受设备容量限制。分页只读缓存会话，登录失效时应先在原设备恢复会话。两个飞书步骤显示「等待上游」，所有分页成功才放行。分页失败最多自动重试 3 次，之后可在组内重试失败步骤。总数变化或跨页重复需取消未完成步骤，重新采集整批。请勿单独删除仍在等待汇总的分页。

同一店铺、账号、应用、计划和业务参数的有效入口会复用任务号。上轮子任务或汇总还在等待时，同一定时入口不会开始下一轮。要结束阻塞可重试失败项或取消该组。新一轮仍可处理相同的记录，以便同步指标变化。指定 `"skip_empty":true` 可以在全部日期零记录时跳过飞书步骤。

### 按总页数裂变

在创建任务时打开「任务裂变」，选择「按总页数」。入口应用返回 `{"data":{"total_pages":100}}` 时，路径填 `data.total_pages`。默认生成第 1 至 100 页的子任务。若入口已经保存首页，勾选从第 2 页开始，只生成剩余 99 个。总页数为 0 时不派发分页。子任务从 `payload.item.page` 取实际页码，从 `payload.item.total_pages` 取总页数。请选用支持该参数的应用。快手内置采集仍自动保存首页并从第二页开始。

### 通用列表拆分

在任务管理选择查询应用，打开「任务裂变」并选择「按列表」，填写结果列表路径（例如 `data.records`）、唯一字段（例如 `record_id`）、子任务应用及可选的汇总应用。飞书查询按游标读到最后一页，单轮拆分不设固定条数上限。创建时可填写工作流名称，各轮继承名称并使用独立 ID。在任务列表的「工作流」栏输入部分名称或 ID 即可查询，展开分组可查看子任务。改名只影响所选组。未指定唯一字段时按完整内容去重。同一键出现冲突内容会阻止整轮派发。子任务脚本读取 `payload.item`，并使用 `batch_id`、`item_index`、`item_count` 标识本轮和位置。汇总脚本按批次读取子任务保存的数据。业务脚本需支持这套入参，并对外部写入自行做幂等处理。

「飞书列表查询」使用根目录 `.env` 的飞书应用凭据、`FEISHU_QUERY_APP_TOKEN` 和 `FEISHU_QUERY_TABLE_ID`。在 `FEISHU_QUERY_FIELDS` 用英文逗号列出允许传给子任务的非敏感字段，默认仅传记录 ID。任务参数可加 `filter` 筛选公式。结果路径为 `items`，唯一字段为 `record_id`。未取到记录默认跳过汇总。

### 数据存储

推荐按[统一采集库说明](../../../common/collection/README.md)预建表，在采集和飞书 Worker 的根 `.env` 同时配置 `MYSQL_COLLECTION_DATABASE=taskhub_data`。新库不自动迁移历史快照。

未配置统一库时，采集 Worker 首次运行会执行 [建表 SQL](../sql/video.sql)。没有建表权限时请由管理员预建并授予业务读写权限。升级时也需执行建表 SQL 补齐分页回执表和飞书新增防重表。旧表「快手合作视频」缺少店铺列，新流程使用 `kwai_collect_batches` 和 `kwai_video_snapshots`，不删除或更新旧表。旧报表需切换数据源。失败批次不会对下游可见，重跑时按店铺和日期取最新完整批次。历史快照保留，需按数据量安排归档。

### 开启飞书

1. 在能领飞书任务的 Worker 配置同一业务 MySQL 及根目录 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`。把 [飞书配置示例](../../../config/feishu_kwai/.env.example) 复制为同目录 `.env`，填写每日新增视频表和发样交付表标识。为飞书应用授权两张表的读写权限。
2. 多店共用表时两张表都需要相同的店铺编号文本列，在 `KWAI_SHOP_FIELD` 填列名。历史数据要先补齐编号。独占两张表时可留空列名并把 `KWAI_SINGLE_SHOP_KEY` 设为唯一店铺编号。
3. 手动创建「快手合作视频同步飞书」或「快手发样交付核验」，选店铺并填写 `{"dry_run":true}`，先看预计新增和更新条数。未配置表时保持对应下游关闭。确认后使用 `{}` 正式执行。
4. 日常采集任务默认同时生成两个独立下游。分别用 `sync_video`、`check_delivery` 开关控制，关闭对应应用也会跳过它。不需要再手工选择上下游。飞书任务可在其他设备执行，不接收员工密码。同步失败后可按批次号 `{"batch_id":"采集输出中的批次号"}` 或日期重跑，使用该日期窗口最新完整数据。

飞书新增前先在 `kwai_feishu_creates` 登记写入编号。请求超时后先重查飞书，已有记录只比对变化。若提示已有发送记录但查不到，请核对对应店铺、视频、商品和日期。确认飞书未创建且原请求已结束后，由管理员按错误中的 write_key 单独解除该记录再重试，禁止整表清空。

每日新增视频按视频 ID、商品 ID 和采集日期匹配，更新变化项，不删除飞书旧记录。字段见 [字段映射](../../../domains/kwai_sync/fields.py)。交付核验默认检查本店所有完整快照，匹配「平台=快手、交付状态=待交付」及达人和商品，选取订单审核后 30 天内最早的视频，写入校验视频链接和已交付。旧库历史尚未导入时，可先按日期补采。

### 接入其他采集平台

在 [采集配置](../../../taskhub_contracts/collection_jobs.py) 登记渠道、环境目录、并发、是否需要浏览器及下游开关，按 [任务注册表](../../../taskhub_sdk/local.py) 注册入口。采集成功返回 `ok`、`shop_key`、32 位小写十六进制 `batch_id` 和统计信息。网关核对本轮租约，按配置分发批次。各平台自行处理登录和数据结构。当前采集任务按应用、店铺和账号互斥，使用浏览器的任务还会占用本机的浏览器执行位。

恩零 负责调度，由独立 Worker 经生产 HTTPS 入口领取和回报任务。生意通客户端的 Cookie 导入和协作查询使用本地会话与平台 HTTP 接口。 [生产入口](https://taskhub.waai.space/) · [恩零 Docker 部署手册](../../../docs/恩零环境安装与部署.md#server)

## Session 文件

| 项 | 说明 |
|----|------|
| 默认路径 | `runtime/kwaixiaodian/.kwaixiaodian_session.json`（已 gitignore） |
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
| `session/import_cookies.py` | Cookie/CDP → session.json |
| `cli.py` | `python -m kwaixiaodian` |
