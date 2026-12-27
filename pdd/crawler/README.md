# PDD 利润数据采集（crawler）

拼多多商家后台利润数据采集：从商品营销、全店托管和商品效果页面实时获取凭证，分页采集并归一化，按业务日期写入统一采集库。

## 数据范围与字段

1. **稳定成本推广商品明细**（已接入真实抓包接口）
   - 必需字段：商品ID、推广状态、预算日限额、ROI、花费、净交易额、净实际投产比、净成交笔数。
   - 同时保留 `ad_id`、`plan_id`、商品名、分组、`metrics` 全量指标和原始 `raw` 行。
   - 字段对应：`goodsId` → `goods_id`；`adStatus` → `promotion_status`；`maxCost` → `daily_budget`；`targetRoi` → `target_roi`；`reportInfo.spend` → `spend`；`reportInfo.netGmv` → `net_gmv`；`reportInfo.orderSpendNetRoi` → `actual_roi`；`reportInfo.netOrderNum` → `net_orders`。
2. **全店托管汇总**（已接入真实抓包接口）
   - 总预算日限额、总净目标投产比、花费、净交易额、净实际投产比、净成交笔数。
   - 预算/目标投产比来自 `smart/promotion/v3/info` 的 `planInfo.originMaxCost` / `planTargetRoi`；业绩来自 `queryRangeReport.sumReport`。
3. **全店托管商品明细**（已接入真实抓包接口）
   - 商品ID、推广状态、净交易额、净成交笔数及其他可采集字段；与稳定成本共用归一化逻辑，按 `scenesMode=3` 过滤。
4. **商品总成交明细**（已接入真实页面接口）
   - 必需字段：商品ID、新增商品访客数、成交转化率；可选保留商品名、商品浏览量（`goodsPv`）和原始行全部字段。
   - 接口：`POST https://mms.pinduoduo.com/sydney/api/goodsDataShow/queryGoodsDetailVOListV2ForMMS`，`queryType=6` 对应商品效果页；默认每页 10 条，按 `totalNum` 拉全量并核对条数与应有页数、拒绝跨页重复商品。
   - 字段对应：`goodsId` → `goods_id`；`goodsUv`（页面「商品访客数」）→ `new_goods_visitors`；`goodsVcr`（页面「成交转化率」）→ `conversion_rate`；`statDate` → `stat_date`。
   - 该接口把数字替换成私用区字符（U+E000–U+F8FF），每份动态 TTF 的字形映射不同。采集时从商品效果页截获首条明细请求的 `anti-content` 与请求发出前加载的动态字体候选；请求返回后按响应实际出现的私用区字符严格匹配唯一可完整解码的字体，再用 Pillow/NumPy 离线字形识别还原 0–9。映射不完整、候选不配套或存在歧义时立即失败，不把混淆字符或猜测值写入数据库。
   - 每个商品请求都会重新截获凭证与字体，且适配器按响应切换当前字体；`ProductCollector` 在请求下一页之前立即解码本页，避免第 1 页被套上第 2 页字体。

所有营销与商品数据请求共用同一进程级节流闸门：同一 Python 进程内首次平台请求立即发送，之后每次真实请求尝试（正常翻页、切换数据源、失败重试、重新截获凭证，以及相邻任务新建 `BrowserMarketingClient` 后的请求）前随机等待 10–20 秒。闸门的互斥锁覆盖等待、取凭证、HTTP 请求与解析，并行任务也不能同时越过；不同操作系统进程各自独立计时。两类分页响应都必须带有平台总数并同时通过条数、非空页数校验，否则明确失败、不写不完整快照。

## 目录

- `profit_crawler/models.py`：`CollectionTask`、`ProfitRecord` 与字段/数值校验。
- `profit_crawler/collectors.py`：`StableCostCollector`、`WholeShopCollector`、`ProductCollector`；失败时抛出明确异常，不静默成功。
- `profit_crawler/marketing.py`：`BrowserMarketingClient`，营销请求与商品请求的浏览器实时凭证截获、Cookie 同步、重试和动态字体解码入口。
- `profit_crawler/spider_font.py`：`SpiderFontDecoder`，从动态 TTF 识别 0–9 并严格解码；内嵌 Arial 参考模板在 `spider_font_template.py`，运行时不依赖本机字体版本。
- `profit_crawler/pipeline.py`：按 scope 路由、调用采集器、校验记录、同批次业务键去重。
- `profit_crawler/repository.py`：`CollectionStore`，登记 `collect_schemas`，创建独立批次和分片，通过 `common.collection.repository.save_records` 写入统一采集库。
- `profit_crawler/job.py`：TaskHub 任务入口 `run_collection_job(payload)`。
- `apps/pdd_profit_collect.py`：本地 CLI。
- `configs/example_job.json`：任务示例。
- `exports/`：本地离线抓包样例，仅用于对照/测试，不参与线上运行。

## 运行流程

### 空跑/配置校验

```powershell
cd pdd/crawler
python -m apps.pdd_profit_collect configs/example_job.json --dry-run
```

`dry_run=true` 时不会访问网络、不会写库，只校验参数与范围。

### 真实采集

从仓库根目录执行，root `.env` 至少提供统一采集库配置和可用登录态：

```powershell
python -m pdd.crawler.apps.pdd_profit_collect pdd/crawler/configs/live_stable_cost.json
```

任务条件：

- 根 `.env`：`MYSQL_*`、`MYSQL_COLLECTION_DATABASE=taskhub_data`（或部署实际库名）。另需安装根 `requirements.txt`，其中 `playwright` 用于附着自动化 Chrome，`Pillow`/`numpy` 用于离线动态字体识别。
- 登录态与 `pdd_publish` 共用一套规则：
   1. **TaskHub 触发（推荐）**：界面选择已启用、绑定当前 Worker 设备的店铺账号。`shop_info.accounts` 随任务下发登录凭据，`_task_session_account` 解析店铺 Session 别名，`_prepare_client` 负责统一自动化浏览器的登录态检测、Cookie 同步、自动登录和短信接码；默认 `auto_login=true`。
   2. **手工/CLI**：可继续传 `login_account` / `login_password` / `login_phone` / `session_path`，或配置 `PDD_CRAWLER_LOGIN_ACCOUNT` / `PDD_CRAWLER_LOGIN_PASSWORD` / `PDD_LOGIN_ACCOUNT` / `PDD_LOGIN_PASSWORD`。显式 `auto_login=false` 只复用已存在的 Session，不启动自动登录。
   3. **浏览器与 CDP**：营销/商品凭证来自已登录拼多多商家后台的真实 Chrome。默认附着 `http://127.0.0.1:9222`，可用 `PDD_CHROME_CDP` / `CHROME_CDP` 或任务 `cdp_url` 指向统一自动化 Chrome。适配器只开新标签、不重复启动 Chrome，也不记录 Cookie/anti-content 原值。
   4. **营销子域自动换票**：TaskHub 账号只需要像 `pdd_publish` 一样先有有效的 `mms.pinduoduo.com` 登录态。若浏览器/Cookie 快照里尚无营销子域 Cookie，首次打开营销页会短暂经过 `mms.pinduoduo.com/login/sso?...platform=yingxiao&redirectUrl=...`，浏览器随后自动回到 `yingxiao.pinduoduo.com` 并写入 `SUB_PASS_ID` / `SUB_SYSTEM_ID`。适配器会识别并等待这一桥接中间页（不超过 `capture_timeout_ms`，默认 15 秒），拿到首条列表请求凭证后把包括营销子域在内的拼多多 Cookie 回写客户端与账号 Session 文件，后续运行直接复用；若最终停在真实登录页则立即报错。
- 手工任务 payload 示例：

```json
{
  "shop_id": "SHOP_ID",
  "business_date": "2026-12-27",
  "scopes": ["stable_cost", "whole_shop", "product"],
  "dry_run": false
}
```

默认范围是 `["stable_cost", "whole_shop", "product"]`：一次任务同时采集稳定成本推广明细、全店托管汇总与商品明细、商品总成交明细。只跑其中一类时可显式传单元素列表，例如 `"scopes": ["whole_shop"]`；原有显式范围配置保持不变。若列表接口无法推导 `mallId`，同时传 `"mall_id": "109517259"`（TaskHub 的 `shop_info.mall_id` 也可作为回退）。

执行顺序：解析参数 → 校验统一采集库配置 → 按 `pdd_publish` 流程准备登录态（自动登录/复用 Session） → 采集稳定成本/全店托管（浏览器实时凭证）或商品总成交（商品页凭证＋动态字体） → 校验防脏数据 → 按数据类型建立独立批次并写入统一采集库。只有所有分片成功、条数匹配后批次才为 `complete`；失败时返回 `report.block`，Worker 会把它回传到任务错误信息，便于直接看到原因。

### 营销接口请求头约定

`yingxiao.pinduoduo.com` 的列表、计划信息和报表请求必须在 `PddClient` 注入 `anti-content` 之后，再显式覆盖为营销域 `Origin: https://yingxiao.pinduoduo.com` 和营销列表页 `Referer`。通用 `PddClient` 默认按 mms 域生成请求头，本地 anti 生成器也会附带 mms 类目页 Referer；部署机曾因沿用这套 mms 来源头收到 HTTP 403，因此业务层必须覆盖为营销域来源头，同时保留通用客户端和 anti 生成器行为，不改公共 API。

2026-12-27 的再次排障还确认了另一处独立问题：TaskHub 的 Session 只有 14 条 mms 侧 Cookie 时，营销页会先跳 mms SSO 并约 4 秒后自动返回营销域、写入 `SUB_PASS_ID`。适配器此前把路径含 `/login` 的桥接中间页立即当作未登录报错，导致 `stable_cost` 在真实任务中失败。现在只对明确以营销域 HTTPS 页面为 `redirectUrl` 的 mms SSO 地址继续等待，其余登录页或伪造目标仍立即拒绝；隔离浏览器仅注入 mms Cookie 的真实复现已可自动补齐营销 Cookie 并采到稳定成本记录。

## TaskHub 注册

- 根仓库 `apps/registry.py` 导入 `apps/pdd_crawler.py`，注册任务名 `pdd_crawler`，调用 `pdd.crawler.profit_crawler.job.run_collection_job`。
- 空 payload 返回 `status=idle`、`ok=true`，只验证注册链路。
- **TaskHub 普通任务可直接触发真实采集**：payload 只要包含 `shop_info`、`shop`、`销售店铺`、`account_name` / `子账号` 等店铺账号上下文（网关实际下发的 `_worker_device_id`、`run_device_id` 等运行时字段不是业务触发条件），就进入真实采集流程：
  - 采集范围标识 `shop_id` 优先取 `shop_info.shop_key`，缺失时依次回退 `shop_info.shop_id` / `shop_info.id` / `shop_key` / 店铺展示名；
  - `business_date` 缺省取中国时区（UTC+8）当天，手工任务仍可显式指定 ISO 日期补采；
  - `scopes` 缺省为 `["stable_cost", "whole_shop", "product"]`，也支持网关传入的列表或逗号串，显式传单范围（如 `["stable_cost"]`）时只采该范围。
- 只有运行时元字段、完全没有业务意图的 payload（例如 `{"_worker_device_id": "waai035"}`）仍返回 `idle`，便于验证任务注册链路。

## 统一入库

- 库名只取 `MYSQL_COLLECTION_DATABASE`，使用 `common.db.MysqlClient(database=...)`。
- `save_records` 在当前事务中写入 `collect_data`、片回执和批次完成状态；异常显式 `rollback()`。
- 已登记 `stable_cost_detail`、`whole_shop_summary`、`whole_shop_detail` 的 schema_version=1。`product_summary` 保留历史 v1 定义，真实接口上线新增 v2：要求 `shop_id`、`goods_id`、`stat_date`、`new_goods_visitors`、`conversion_rate` 且核心指标为解码后的字符串，另保留 `goods_name`、`goods_pv`、`decoded_fields` 与 `raw`。新批次与完整空快照都显式写 v2，历史批次仍按 v1 读取。
- 同一范围/日期重跑创建新批次，保留历史；同批重复业务键由公共仓储唯一约束拒绝。
- 空结果也创建并完成空快照批次。

## 本地测试

```powershell
# 从仓库根目录运行
python -m pytest pdd/crawler/tests -q

# 仅跑公共采集仓储回归（可选）
python -m pytest tests/test_collection_repository.py tests/test_collection_schema.py -q
```

当前测试覆盖：真实抓包字段映射（稳定成本 10 行、全店托管 103 行/3 页）、分页与场景过滤、全店托管汇总、Schema 必需字段及商品 v1→v2 兼容、批次/分片/失败回滚替身、任务编排各状态、空快照分组、TaskHub 标准 payload 直接触发（缺省日期默认执行稳定成本、全店托管、商品总成交三个范围、`shop_info.shop_key` 范围隔离）、不同数据类型允许共享同一商品业务键而同类型重复仍报错、营销请求头覆盖 anti 默认值、登录参数装配（复用 `pdd_publish` 的账号/凭据解析和 `_prepare_client`，采集客户端自动回写 Session）；商品专项还覆盖真实 TTF 字形识别、私用区严格解码、每页轮换字体即时解码、首请求后字体候选选择与不配套拒绝。

## 已知运行说明

- 全店托管汇总的 `endDayHour` 在当天默认取当前小时、历史日期取 24；如平台要求固定值，可在 `WholeShopCollector(end_day_hour=...)` 覆盖。
- 商品动态字体只在每次真实接口响应中校验；运行日志不记录原始 Cookie、`anti-content` 或私用区文本。若拼多多后续修改字体加载或字段结构，任务会以 `MarketingAuthError` / `ValueError` 失败并回传原因，不写半页或错误数据。
