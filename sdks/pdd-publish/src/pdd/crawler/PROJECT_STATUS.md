# 拼多多利润采集项目梳理

> 更新时间：2026-12-28

## 1. 项目目标

本目录承载拼多多商家后台利润数据采集任务：登录/复用 Session，分页采集商品营销数据，归一化并校验后写入统一采集库，再供下游同步。当前已形成「恩零 每日计划 → 单数据类型单元采集 → 飞书状态回写」以及「成功单元自动派生同工作流的飞书业务明细同步」本地实现；`pdd_daily_feishu_sync` 只读统一采集库并同步飞书四张业务明细表，采集失败不派生同步，同步失败不回滚已提交的采集快照。

## 2. 当前目录结构

```text
crawler/
├─ profit_crawler/
│  ├─ models.py          # CollectionTask、ProfitRecord、字段与数值校验
│  ├─ collectors.py      # 稳定成本/全店托管/商品总成交真实接口采集器（含动态字体解码）
│  ├─ marketing.py       # 浏览器实时凭证、Cookie、营销/商品请求与字体适配
│  ├─ spider_font.py     # 动态字体字形识别与私用区严格解码
│  ├─ pipeline.py        # scope 路由、data_types 白名单、记录校验、business_key 去重
│  ├─ repository.py      # Schema 登记 + 批次/分片 + save_records 事务落库
│  ├─ job.py             # 恩零 pdd_crawler 任务入口（真实采集/落库）
│  ├─ daily_plan.py      # pdd_daily_plan：飞书配置展开为店铺×数据类型单元
│  ├─ daily_unit.py      # pdd_daily_unit：单数据类型采集、日志与看板回写
│  ├─ daily_status.py    # 飞书日志 upsert、店铺看板聚合、状态文本归一化
│  └─ feishu_sync.py     # pdd_daily_feishu_sync：完整快照幂等同步飞书四张业务表
├─ tests/
│  ├─ test_models.py
│  ├─ test_collectors.py
│  ├─ test_product_collector.py
│  ├─ test_pipeline.py
│  ├─ test_repository_job.py
│  ├─ test_marketing_auth.py
│  ├─ test_request_interval.py
│  ├─ test_daily.py
│  └─ test_feishu_sync.py
├─ docs/PDD_DAILY_API.md # 每日链路接口/状态机说明
├─ applications/pdd_crawler/jobs/preview.example.json
├─ applications/pdd_crawler/main.py
├─ exports/              # 本地离线抓包样例
├─ README.md
└─ PROJECT_STATUS.md
```

## 3. 已完成能力

### 3.1 稳定成本推广商品明细

- 接口：`POST https://yingxiao.pinduoduo.com/mms-gateway/venus/api/goods/promotion/v3/list`，请求体包含 `beginDate/endDate/pageNumber/pageSize/scenesMode` 等字段。
- `StableCostCollector` 按 `scenesMode=1` 分页拉取并过滤，行内 `scenesMode` 再次校验；最多 10000 页。
- 必需字段映射：`goods_id`、`promotion_status`、`daily_budget`、`target_roi`、`spend`、`net_gmv`、`actual_roi`（`orderSpendNetRoi`）、`net_orders`；全部 `reportInfo` 展平到 `metrics`，原始行保留到 `raw`。
- 输出 `ProfitRecord(data_type="stable_cost_detail")`，业务键为 `shop_id + goods_id`，长编号保持字符串。

### 3.2 全店托管汇总与商品明细

- 商品列表复用商品营销列表接口，按 `scenesMode=3` 分页与过滤。
- 汇总：`smart/promotion/v3/info` 取 `planInfo.originMaxCost` / `planTargetRoi`；`poseidon/api/report/queryRangeReport`（`entityId=mall_id`，`scenesModes=[3]`，`blockTypes=[10]`，`reportPromotionType=9`）取花费、净交易额、净实际投产比、净成交笔数。
- 全店托管结果拆成 `whole_shop_summary` 和 `whole_shop_detail` 两类记录；`mall_id` 可任务传入或从列表行 `mallId` 推导。
- 每日单元按类型下推：`whole_shop_detail` 只请求商品分页，不请求计划/区间报表；`whole_shop_summary` 在已有 `mall_id` 时直接请求计划和报表，只有缺失 `mall_id` 时才回退商品列表。白名单不含的范围不会调用对应采集器。
- 全店托管明细真实抓包中 `spend`、`actual_roi` 可能为空：明细核心字段为商品 ID、推广状态、净交易额、净成交笔数；预算、ROI、花费、净实际投产比允许为 `null`，但非空时必须是有限数值。全店托管汇总六项指标仍为严格完整校验。

### 3.3 商品总成交明细

- 真实接口：`POST https://mms.pinduoduo.com/sydney/api/goodsDataShow/queryGoodsDetailVOListV2ForMMS`，由商品数据页 `https://mms.pinduoduo.com/sycm/goods_effect` 的实时请求取得 anti-content 与动态字体，`ProductCollector` 分页读取 `result.goodsDetailList`，严格核对 `totalNum` 对应的条数与非空页数。
- 核心字段：`goodsId → goods_id`、`goodsUv → new_goods_visitors`（新增商品访客数）、`goodsVcr → conversion_rate`（成交转化率）、`statDate → stat_date`；同时保留 `goods_name`、`goods_pv`、`decoded_fields` 与 `raw`。
- 模型校验要求 `stat_date` 与任务业务日期一致；采集到其他统计日期的数据会作为校验失败拒绝入库。
- 拼多多把这两项指标用私用区动态字体混合返回。采集器按每次响应实际使用的字体严格解码：逐页即时归一化、拒绝未映射字符和不配套字体，避免跨页换字体后把旧映射用于新数据。
- `product_summary` 的 Schema 为 v2；旧 v1 定义保留用于历史读取。通过 `scope="product"` 或 `scopes=["product"]` 启用。
- 营销列表（稳定成本、全店托管）和商品总成交列表均拒绝缺失/无效总数、条数不符及页数不符；空结果也须经过完整性校验。营销与商品请求共用进程级 `_PlatformRequestGate`：进程内首次立即发送，后续翻页、数据源切换、失败重试、重新取凭证及相邻任务的首次请求均随机等待 10–20 秒；互斥锁覆盖完整请求尝试，并行适配器无法绕过，跨进程不共享计时。

### 3.4 统一入库

- `CollectionStore` 读取 `MYSQL_COLLECTION_DATABASE`，使用 `common.db.MysqlClient`；未配置时报错。
- `register_schemas()` 幂等登记 `collect_schemas`（稳定成本与全店托管为 v1，商品总成交为 v2，带中文字段说明和必填字段；商品历史 v1 保留）。
- `save_snapshot()` 在单个事务内插入 `collect_batches`、`collect_parts`，调用 `common.collection.repository.save_records` 写 `collect_data`；失败显式回滚，成功提交；空结果也生成完成空批次。

### 3.5 恩零 采集入口

- `run_collection_job(payload)`：
  - 只有 `_worker_device_id` 等运行时元信息、没有任何店铺/账号/采集参数 → `idle`；
  - `dry_run=true` → 不联网不写库，返回 `dry_run`；
  - **恩零 标准触发 payload 直接真实采集**：网关只下发 `_worker_device_id`、`run_device_id`、`shop_info`、`shop`、`account_name`、`子账号`、`销售店铺`、`销售渠道`、`scopes`，没有手工 `shop_id` / `business_date`。任务取 `shop_info.shop_key`（或回退店铺标识）作为 `scope_key`，日期默认取北京时间的当天（UTC+8），`scopes` 缺省 `["stable_cost", "whole_shop", "product"]`；手工 payload 的显式 `shop_id` / `business_date` 仍优先。
  - `scopes` 支持列表或逗号串，中英文逗号均可，重复项按首次出现顺序去重；`business_date` 必须是带连字符的规范 `YYYY-MM-DD`，紧凑写法 `20261227` 会被拒绝。
  - 可选 `data_types` 白名单只保留所选数据类型对应的范围，并将类型下推给全店托管采集器，避免单类型单元额外请求无关接口。
  - 编排层按 `data_type + scope_key + business_key` 去重：稳定成本与商品总成交可以包含相同商品 ID，不会误判冲突；同类型同范围重复业务键仍拒绝。
  - 非 dry-run → 先校验统一库配置，再按 `pdd_publish` 同款流程准备登录态（懒导入 `_task_session_account`、`_login_credentials_from_shop`、`AutoRunOptions`、`_prepare_client`；默认 `auto_login=true`，成功后设 `client.auto_persist=True` 实时回写 Cookie），调用 `ensure_anti()`、采集、校验、按数据类型/范围/日期分组落库；返回 `complete`、批次数和 `batch_ids`。
  - 失败结果统一带 `report.block`，Worker 会把具体原因回传 恩零 `last_error`，不再只显示 `job ok=false`。
- SDK 根据应用清单发现 `pdd_crawler`、`pdd_daily_plan`、`pdd_daily_unit` 并导入对应薄桥接入口。

### 3.6 每日计划、单元与状态回写

- `pdd_daily_plan`：读取飞书「店铺采集配置表」并按 `店铺 × 数据类型` 展开；`BI利润` 进入 `skipped`，未知范围/启用行缺店铺 ID 时整轮失败；同一店铺出现多条启用行时只取第一条并整行忽略后续重复行，`enabled_shops`、`skipped` 均不重复统计。完整状态机与返回格式见 `docs/PDD_DAILY_API.md`。
- `pdd_daily_unit`：只采集目标 `data_type` 并落统一 MySQL，写飞书单元日志后刷新店铺看板。采集成功但写终态失败时返回 `status_finish_failed`，同时保留 `records`、`batch_ids`、`batches`、`collection_ok`、`collection_status`，便于核对实际入库结果。
- 看板按当前配置范围聚合，任一类型缺失或运行中时保持“运行中”；全部终态后按失败 > 空数据 > 成功优先级汇总。

### 3.7 下游：飞书业务明细同步（采集成功后自动派生）

- `applications/pdd_daily_feishu_sync/main.py` 注册 `pdd_daily_feishu_sync`，实际实现位于 `profit_crawler/feishu_sync.py`；只读统一采集库 `collect_latest`，不发拼多多请求、不改采集批次、不更改计划/单元日志。每日单元成功后由 恩零 自动派生，也可显式调用补采或重跑。
- **自动派生规则**：`pdd_daily_unit` 的 ACK 确认 `result.ok=true` 且未被跳过时，恩零 在同一事务中创建一个 `pdd_daily_feishu_sync`，只传本单元的 `shop_id`、`run_date`、`run_id` 和单个 `data_type`，并把子任务挂到同一工作流。采集成功但为空仍会派生，由同步器按完整空快照清理旧行；`ok=false`、失败或数据与任务定位不一致不派生。同步应用必须已登记并启用，派生失败会使本次单元 ACK 失败且不留下同步任务，恢复重试确认成功后只派生一次。重复 ACK 幂等。
- 四类业务表：稳定成本明细写入 `tblTqd3kECaWop4W`，全店托管汇总写入 `tbl02Ydnj7HBZltB`，全店托管明细写入 `tblKJkSX1fmZbtNR`，商品总成交写入 `tbltx3cmnZAClzsH`。平台展示字符串在写前转成有限数值，原始/解码明细保留为 JSON 文本。
- 只接受覆盖业务日的最新 `complete` 快照，完整空快照清理旧行；成功/失败回执通过公共 `collect_sync_records` 在外部写前占位，异常记 `unknown`，重试靠重新列出飞书回查。内容摘要相同的新批次不改写飞书；只删账本管理的本店本日过期行，其它店铺/日期及未纳管手工行受保护。
- 同时持有“店铺名称 + 日期”公式命名空间锁与“`shop_id` + 日期”范围锁，分别覆盖同名跨店并发新增和同店改名并发清理。多表顺序执行，不构成跨系统原子事务，后表失败后重跑可恢复。
- 2026-12-28 新增离线替身测试覆盖四表映射、重复执行、新批次同内容跳过、完整空快照、丢失回执回查、冲突/未纳管行保护、范围隔离与命名锁；恩零 派发测试覆盖成功/空快照自动派生、失败或定位不一致不派生、同工作流关联、重复 ACK 幂等、同步应用未启用时失败回滚与恢复后仅派生一次。未执行远端部署验证。

## 4. 关键调用示例

```python
from datetime import date
from profit_crawler.collectors import StableCostCollector
from profit_crawler.models import CollectionTask

collector = StableCostCollector(client=client, page_size=50)
task = CollectionTask("SHOP_ID", date(2026, 12, 27), ["stable_cost"])
records = collector.collect(task)
```

离线测试可注入 `request(endpoint, body)` 回调读取本地抓包；线上 `PddClient.api_post` 使用 `json_body=` 参数并带 anti-content。

## 5. 验证结果与未完成事项

- 2026-12-28 离线测试：`python -X utf8 -m pytest platforms/pdd/crawler/tests -q --disable-warnings`，133 个测试全部通过（含独立下游同步 30 个）；仅有环境内 AnyIO 插件的弃用警告。新增同步覆盖：四表映射、重复执行、新批次同内容不改写、完整空快照、丢失回执回查、冲突与未纳管行保护、范围隔离及命名锁。
- 2026-12-28 恩零 派发回归：`python -m pytest tests/test_feishu_preparation_dispatch.py -q` 69 项通过；相关租约/ACK、Worker、并行、账号路由与 Redis 事件回归 57 项通过。
- 2026-12-27 曾联调真实环境：默认任务在 `pdd_local_debug` 返回 `ok=true`、`status=complete`、共 129 条；四个批次均为 `complete`（稳定成本 4、全店汇总 1、全店明细 94、商品总成交 30，商品 v2 核心字段无缺失）。该结果是本轮性能优化与规则补强之前的数据，最新代码尚待真实环境复跑。
- 飞书业务明细同步（`pdd_daily_feishu_sync`）已在本目录提供本地实现，并由 恩零 对成功采集单元自动派生；其真实线上端到端仍待部署新任务网关与 Worker 后验证。同步器不改每日链路的日志/看板，统一采集库仍由下游任务读取。
- 后续待办：使用真实 恩零 Worker 重新触发一轮默认任务与每日扇出，确认全店托管单类型请求缩减、分类校验和最新状态回执在线上生效；核对四个批次的条数与核心字段。

## 6. 验证命令

```powershell
# 仓库根目录
python -m pytest platforms/pdd/crawler/tests -q

# 本地 dry-run（仓库根目录）
python -m taskhub_sdk run applications/pdd_crawler/jobs/preview.example.json
```
