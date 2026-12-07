# doudian — 抖店商家后台客户端

## 包内结构

| 路径 | 范围 |
|------|------|
| `client` / `session` / `browser.login` | 包内公共（Session、登录保活） |
| `publish/` | **仅上架**：流水线、采签/现签、飞书商品与素材 |
| 后期其它能力 | 与 `publish/` 并列新建子包，勿混入 |

## 分工（影刀 + 本包）

| 谁 | 做什么 |
|----|--------|
| **影刀** | 真实浏览器登录（短信/滑块/选店）；导出 Cookie；采集当次 `msToken` / `a_bogus` /（可选）`x-secsdk-csrf-token`、`__token` |
| **本包** | CDP 判定登录态并同步 Session；自动拼 `appid/_bid/_lid/verifyFp`；编排上架步骤 |

本包**不生成** `a_bogus` / `msToken`，也不做账密登录；短信/滑块/选店仍走影刀。

真实浏览器登录对照（影刀 process8）：[`LOGIN_YINGDAO.md`](./LOGIN_YINGDAO.md)。  
无影刀完整上架设计：[`../../docs/superpowers/specs/2026-11-24-doudian-auto-publish-design.md`](../../docs/superpowers/specs/2026-11-24-doudian-auto-publish-design.md)。  
动态获取方式（影刀拦截 / CDP 页内代发 / 为何不硬解）：见 [`SIGN_DYNAMIC.md`](./SIGN_DYNAMIC.md)。  
生成脚本定位（`bdms.js` / glue / mssdk）：见 [`SIGN_JS_LOCATE.md`](./SIGN_JS_LOCATE.md)。

完整流水线（复刻影刀 module4）：[`../publish/pipeline.py`](../publish/pipeline.py) 的 `publish_product`。  
无影刀编排：[`../publish/auto.py`](../publish/auto.py)（once：单条 `task_params`；`mode=loop` 兼容旧商品队列循环）。设备级多任务常驻请用仓库根 `python -m scheduler`。  
影刀可复制模板：[`../scripts/yingdao_publish.py`](../scripts/yingdao_publish.py)、[`../scripts/yingdao_sync_session.py`](../scripts/yingdao_sync_session.py)。  
页内现签：[`../publish/sign.py`](../publish/sign.py)；飞书字段适配：[`../publish/feishu/product.py`](../publish/feishu/product.py)。

## 无影刀上架（推荐走 apps）

任务入口在 [`../../apps/doudian_publish.py`](../../apps/doudian_publish.py)；库编排仍在本包 `publish.auto`。

### 运行日志

每次上架运行自动写文件（见 [`../../common/docs/runlog.md`](../../common/docs/runlog.md)）：

- 目录：`logs/doudian_publish/`（可用 `APP_LOG_DIR` 改根）
- 保留：默认 48 小时（`APP_LOG_RETENTION_HOURS`）
- 结束时 stderr 打印 `log_file=...`；`run_job` 返回值也含该字段
- 关键步骤前缀：`步骤:…`（解析入参 / 补飞书字段 / 素材 / 采签 / 提交 / 回写）

### 滑块 / 图形验证码

检测到验证码时**阻塞等待人工**在已附着的 Chrome 完成验证（不自动过码）：

- 触发点：打开创建页、采签后、页内现签 / 接口返回文案含「滑块」「验证码」等
- 等待中 stderr 提示；可选飞书 `FEISHU_WEBHOOK_ALERT` 通知
- `DOUDIAN_CAPTCHA_WAIT=0` 关闭等待（检测到直接失败）；超时见 `DOUDIAN_CAPTCHA_WAIT_SECONDS`（默认 600）

前置：
- 根 `.env`：`FEISHU_APP_ID` / `FEISHU_APP_SECRET`（及可选 `MYSQL_*` / `TASKHUB_*` / Webhook）
- `doudian/.env`（见 `doudian/.env.example`）：上架必填 `DOUDIAN_FEISHU_APP_TOKEN` / `DOUDIAN_FEISHU_PRODUCT_TABLE` / `DOUDIAN_FEISHU_SPEC_TABLE`，以及 `DOUDIAN_CHROME_CDP`
- 上架编排会**先** `DoudianPublishBrowser`：打开全项目共用的 `.chrome_automation_profile`（非默认目录，可调试；也可用 `CHROME_USER_DATA_DIR`）。默认仅在该目录尚无 `Default` 时从日常 Chrome 同步一次；登录态会留在自动化 profile 内，下次应复用。`DOUDIAN_CHROME_SYNC_PROFILE=1` 才会每次强制覆盖（会冲掉刚登好的 Cookie，一般不要开）。请先**完全退出**日常 Chrome 再做强制同步。默认 `DOUDIAN_CHROME_STEALTH=1`：去掉 `--enable-automation`、注入弱化 `navigator.webdriver`；**不加** `--disable-blink-features=AutomationControlled`（会触发顶栏「不受支持的命令行标记」黄条）。

```bash
# 推荐 once：本地 JSON 或调度下发的 payload.task_params（默认会开浏览器并等待登录）
python -m apps apps/jobs/doudian_publish.local.json
python -m apps.doudian_publish --task-params-file path/to/task_params.json
python -m apps.doudian_publish --record-id recXXXX

# 设备常驻（任意 job，含本任务 once）：根 .env 写 DEVICE_ID + TASKHUB_*
python -m scheduler

# 已登录调试 Chrome 时可跳过等待
python -m apps.doudian_publish --skip-login --task-params-file ...

# 兼容旧 CLI（内部转调 apps）；mode=loop 仅兼容商品队列自循环
python -m doudian publish-auto --record-id recXXXX
```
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

默认：`doudian/.doudian_session.json`（gitignore）。`token` 字段取自 `sessionid`。  
CDP：未传时走全局默认（`CHROME_CDP` → `DOUDIAN_CHROME_CDP` → `http://127.0.0.1:9222`）。

## 无影刀上架（apps）

主入参 `task_params`（队列字段即可，对照 process47 用时补数）：

- 素材：带「选择素材」关联 → 下载解压后读目录，**不**预写 `主图首图_*_路径`
- 规格：带「规格模版名称」→ 现查飞书规格表，**不**预写 `规格模板_list`
- 属性：无「上架属性」时按「属性模版表」链接现查

```bash
copy apps\jobs\doudian_publish.example.json apps\jobs\doudian_publish.local.json
python -m apps apps/jobs/doudian_publish.local.json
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
python -m doudian product publish \
  --product-json ./product.json \
  --asset-dir "D:/素材/本色刀纸" \
  --ms-token "..." --a-bogus "..." \
  [--dry-run]
python -m doudian product batch-upload --file ./a.jpg --ms-token "..." --a-bogus "..."
python -m doudian product freight --with-name
```

新建/编辑/`getSchema` 均已对齐实抓（见 `schema_submit_example.md`、`getschema_notes.md`）。

## 公共参数

| 字段 | 来源 |
|------|------|
| Cookie | 影刀导入 |
| `appid` / `_bid=ffa_goods` / `_lid` | 本包自动 |
| `__token` | `/common/index/index` 或影刀 |
| `verifyFp` / `fp` | Cookie `s_v_web_id` 或影刀 |
| `msToken` / `a_bogus` | **仅影刀** |
| `X-TT-From-*` | 本包自动 |

## 环境变量

| 变量 | 含义 |
|------|------|
| `DOUDIAN_SESSION_FILE` | 自定义 Session 路径 |
| `DOUDIAN_DOMAIN` | 默认 `fxg.jinritemai.com` |
| `DOUDIAN_API_BASE` | 默认 `https://fxg.jinritemai.com` |

禁止提交真实 Cookie / Session；日志中 token 脱敏。
