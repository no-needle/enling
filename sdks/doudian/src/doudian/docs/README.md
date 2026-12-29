# doudian — 抖店商家后台客户端

## 生产运行

在独立 Windows Worker 安装 Python 依赖和 Chrome，在仓库根 `.env` 配置 `TASKHUB_*`、`DEVICE_ID` 和业务共用凭据，在 `config/doudian/.env` 配置抖店业务参数。设备调度由 Worker 上的 `python -m scheduler` 领取 `doudian_publish` 任务。本机自动化 Chrome、会话文件和素材都由 Worker 使用。

Worker 经 恩零 生产 HTTPS 入口领单，按业务配置访问 MySQL 读取短信，并在正式上架成功后写入商品及规格结果。任务事件由 恩零 Server 转发，Redis 连接配置设在 Server。 [生产入口](https://taskhub.waai.space/) · [恩零 Docker 部署手册](../../../docs/恩零环境安装与部署.md#server)

## 包内结构

| 路径 | 范围 |
|------|------|
| `client` / `session` / `browser.login` | 包内公共（Session、登录保活） |
| `publish/` | **仅上架**：流水线、采签/现签、飞书商品与素材 |
| [leimu/](../leimu/README.md) | 类目目录、属性模板和可选飞书同步，使用 `python -m doudian leimu --help` 查看参数 |
| 后期其它能力 | 与 `publish/` 并列新建子包，勿混入 |

## 无影刀入口与影刀兼容

| 入口 | 登录与签名来源 |
|------|--------------|
| **`doudian_publish` 任务** | 使用 Worker 本机自动化 Chrome 做登录与选店、同步 Session，并在同一发布页采签或页内现签。 |
| **影刀兼容入口** | 可从影刀真实浏览器导入 Cookie，或注入临近调用采集的 `msToken` / `a_bogus` 等值。 |

真实浏览器登录对照（影刀 process8）：[`LOGIN_YINGDAO.md`](./LOGIN_YINGDAO.md)。  
无影刀完整上架设计：[`../../docs/superpowers/specs/2026-11-24-doudian-auto-publish-design.md`](../../../docs/superpowers/specs/2026-11-24-doudian-auto-publish-design.md)。
动态获取方式（影刀拦截 / CDP 页内代发 / 为何不硬解）：见 [`SIGN_DYNAMIC.md`](./SIGN_DYNAMIC.md)。  
生成脚本定位（`bdms.js` / glue / mssdk）：见 [`SIGN_JS_LOCATE.md`](./SIGN_JS_LOCATE.md)。

完整流水线（复刻影刀 module4）：[`applications/doudian_publish/src/pipeline.py`](../../../applications/doudian_publish/src/pipeline.py) 的 `publish_product`。
单品任务由 [workflow.py](../../../applications/doudian_publish/src/workflow.py) 编排。设备级调度使用 `python -m scheduler`。
影刀可复制模板：[`../scripts/yingdao_publish.py`](../scripts/yingdao_publish.py)、[`../scripts/yingdao_sync_session.py`](../scripts/yingdao_sync_session.py)。  
页内现签：[`platforms/doudian/publish/sign.py`](../../../platforms/doudian/publish/sign.py)；飞书字段适配：[`applications/doudian_publish/src/feishu_product.py`](../../../applications/doudian_publish/src/feishu_product.py)。

## 无影刀上架（推荐走 applications）

任务入口在[独立上架工程](../../../applications/doudian_publish/README.md)。旧命令由 `applications/doudian_publish/main.py` 转接。平台发布和审核共用 [回执与审核模块](../../../domains/doudian_publishing/auto.py)。

### 运行日志

每次上架运行自动写文件（见 [`../../common/docs/runlog.md`](../../../common/docs/runlog.md)）：

- 目录：`logs/doudian_publish/`（可用 `APP_LOG_DIR` 改根）
- 保留：默认 48 小时（`APP_LOG_RETENTION_HOURS`）
- 结束时 stderr 打印 `log_file=...`；`run_job` 返回值也含该字段
- 关键步骤前缀：`步骤:…`（解析入参 / 补飞书字段 / 素材 / 采签 / 提交 / 回写）

### 滑块 / 图形验证码

自动化 Chrome 需要人工验证时，任务会在当前页面阻塞等待操作人处理。

- 触发点：打开创建页、采签后、页内现签 / 接口返回文案含「滑块」「验证码」等
- 等待中 stderr 提示；可选飞书 `FEISHU_WEBHOOK_ALERT` 通知
- `DOUDIAN_CAPTCHA_WAIT=0` 关闭人工等待；等待时限见 `DOUDIAN_CAPTCHA_WAIT_SECONDS`（默认 600）

前置：
- 根 `.env`：`FEISHU_APP_ID` / `FEISHU_APP_SECRET`（及可选 `MYSQL_*` / `TASKHUB_*` / Webhook）
- `config/doudian/.env`（见 `config/doudian/.env.example`）：上架必填 `DOUDIAN_FEISHU_APP_TOKEN` / `DOUDIAN_FEISHU_PRODUCT_TABLE` / `DOUDIAN_FEISHU_SPEC_TABLE`，以及 `DOUDIAN_CHROME_CDP`
- 上架编排会**先** `DoudianPublishBrowser`：打开全项目共用的 `.chrome_automation_profile`（非默认目录，可调试；也可用 `CHROME_USER_DATA_DIR`）。默认仅在该目录尚无 `Default` 时从日常 Chrome 同步一次；登录态会留在自动化 profile 内，下次应复用。`DOUDIAN_CHROME_SYNC_PROFILE=1` 才会每次强制覆盖（会冲掉刚登好的 Cookie，一般不要开）。请先**完全退出**日常 Chrome 再做强制同步。默认 `DOUDIAN_CHROME_STEALTH=1`：去掉 `--enable-automation`、注入弱化 `navigator.webdriver`；**不加** `--disable-blink-features=AutomationControlled`（会触发顶栏「不受支持的命令行标记」黄条）。

```bash
# 推荐 once：本地 JSON 或调度下发的 payload.task_params（默认会开浏览器并等待登录）
python -m taskhub_sdk applications/doudian_publish/jobs/doudian_publish.local.json
python -m taskhub_sdk run doudian_publish --record-id recXXXX

# 设备常驻（任意 job，含本任务 once）：根 .env 写 DEVICE_ID + TASKHUB_*
python -m scheduler

# 单次任务使用完整任务文件，先核对提交和回写开关
python -m taskhub_sdk run publish.local.json
```

自动化 Chrome 已登录时，可在本地任务 JSON 的 `payload` 中设置 `ensure_login=false`，应用仍会核对店铺。

### 上架试跑

设备任务或本地任务 JSON 在 `payload` 顶层设置 `"do_submit": false`。按飞书记录试跑时也可运行 `python -m taskhub_sdk run doudian_publish --record-id recXXXX --dry-run`。试跑仍做浏览器和店铺校验、素材准备、真实传图及 `getSchema`，表单模型写在报告的 `model_path`，最终跳过 `addWithSchema`。无阻塞且未产生商品 ID 的试跑在 恩零 显示为「已跳过」。联调需避免飞书异常回写时，使用任务 JSON 并设置 `payload.update_feishu=false`。

## Session

```bash
python -m doudian session import-cookie --cookie "sessionid=...; ttwid=...; ..."
# 推荐：影刀 get_cookies / 保存 Cookie 的 JSON（含 HttpOnly sessionid）
python -m doudian session import-cookie --from-json ./doudian_cookies.json
# 真实浏览器（CDP）：影刀登完后同步 / 等待登录 / 定时保活
python -m doudian session sync-once --cdp http://127.0.0.1:9222
python -m doudian session ensure-login --cdp http://127.0.0.1:9222
python -m doudian session keepalive --cdp http://127.0.0.1:9222
python -m doudian session show
```

默认：`runtime/doudian/.doudian_session.json`（gitignore）。`token` 字段取自 `sessionid`。  
CDP：未传时走全局默认（`CHROME_CDP` → `DOUDIAN_CHROME_CDP` → `http://127.0.0.1:9222`）。

## 无影刀上架（applications）

主入参 `task_params`（队列字段即可，对照 process47 用时补数）：

- 素材：带「选择素材」关联，下载解压后按文件名里的数字顺序取电脑和手机主图首张。详情以电脑主图首张开头，后面接「详情页切片-其他素材」目录中的图片。上游无需预写首图路径。
- 规格：带「规格模版名称」→ 现查飞书规格表，**不**预写 `规格模板_list`
- 属性：无「上架属性」时按「属性模版表」链接现查

```bash
copy applications\doudian_publish\jobs\doudian_publish.example.json applications\doudian_publish\jobs\doudian_publish.local.json
python -m taskhub_sdk applications/doudian_publish/jobs/doudian_publish.local.json
```

## 影刀 → Python

```python
from doudian import DoudianClient, ProductPublisher

client = DoudianClient()
client.load_session()
# 影刀临近调用再注入（签名会过期）
client.set_risk_params(
    ms_token="...",
    a_bogus="...",
    csrf_token="...",  # 可选 → x-secsdk-csrf-token
    fx_token="...",    # 可选；不传则自动 /common/index/index
)

pub = ProductPublisher(client)
body = pub.submit_predict_task(
    files=[{"type": "jpg", "url": "https://p3-aio.ecombdimg.com/obj/..."}],
)
# 后续：pub.get_schema(...) / pub.add_with_schema(...)
```

CLI：

```bash
python -m doudian product predict \
  --image-url "https://...cdn..." \
  --ms-token "..." \
  --a-bogus "..."
```

## 类目：一二三级中文名 → ID

```python
from doudian import DoudianClient, resolve_category_by_names

client = DoudianClient()
client.load_session()
got = resolve_category_by_names(client, "服装", "女装", "连衣裙")
# got["category_id"] 即叶子类目 ID，再交给 get_schema
```

```bash
python -m doudian product resolve-category \
  --level1 服装 --level2 女装 --level3 连衣裙
```

内部：`categoryOptionsN` 逐级匹配；失败则用 `searchCategoryN` 按路径回退。

## 上架步骤

详见 [PUBLISH_FLOW.md](PUBLISH_FLOW.md)。摘要：

1. `resolve_category_by_names`（多数无需 a_bogus）
2. 运费：优先 `freight_id` / 名称映射；`previewDetail` 易风控仅作兜底
3. `batch_upload_images`：默认一张一张上传，张间 3–6 秒；可显式 `batch_size` 分批（需风控）
4. `getSchema` / `addWithSchema`：**推荐页内现签**（`execute_js` → `browser_sign`）；直连需当次 `a_bogus`
5. 可写 `sku_pic`；若类目接口返回 `10013 不支持设置SKU图`，会自动去掉后重试一次

一键流水线：

```python
from doudian import DoudianClient, publish_product

client = DoudianClient()
client.load_session()
client.set_risk_params(ms_token="...", a_bogus="...")  # 传图用

report = publish_product(
    当前商品字典,
    client=client,
    asset_dir=r"素材根目录",
    execute_js=你的页内执行回调,  # 影刀 MAIN world / Playwright evaluate
    do_submit=True,
)
# report["product_id"] / report["block"]
```

```bash
python -m doudian product batch-upload --file ./a.jpg --ms-token "..." --a-bogus "..."
python -m doudian product freight --with-name
```

新建/编辑/`getSchema` 均已对齐实抓（见 `schema_submit_example.md`、`getschema_notes.md`）。

## 公共参数

| 字段 | 来源 |
|------|------|
| Cookie | 自动化 Chrome 同步，或从影刀导入 |
| `appid` / `_bid=ffa_goods` / `_lid` | 本包自动 |
| `__token` | `/common/index/index` 或影刀 |
| `verifyFp` / `fp` | Cookie `s_v_web_id` 或影刀 |
| `msToken` / `a_bogus` | 同一 Chrome 发布页采集或现签，也可由影刀注入 |
| `X-TT-From-*` | 本包自动 |

## 环境变量

| 变量 | 含义 |
|------|------|
| `DOUDIAN_SESSION_FILE` | 自定义 Session 路径 |
| `DOUDIAN_DOMAIN` | 默认 `fxg.jinritemai.com` |
| `DOUDIAN_API_BASE` | 默认 `https://fxg.jinritemai.com` |

禁止提交真实 Cookie / Session；日志中 token 脱敏。
