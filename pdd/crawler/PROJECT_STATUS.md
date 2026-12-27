# 拼多多利润采集项目梳理

> 更新时间：2026-12-27

## 1. 项目目标

本目录承载拼多多商家后台利润数据采集任务：登录/复用 Session，分页采集商品营销数据，归一化并校验后写入统一采集库，再供下游（Feishu 等）同步。

## 2. 当前目录结构

```text
crawler/
├─ profit_crawler/
│  ├─ models.py       # CollectionTask、ProfitRecord、字段与数值校验
│  ├─ collectors.py   # 稳定成本/全店托管/商品总成交真实接口采集器（含动态字体解码）
│  ├─ pipeline.py     # scope 路由、记录校验、business_key 去重
│  ├─ repository.py   # Schema 登记 + 批次/分片 + save_records 事务落库
│  └─ job.py          # TaskHub pdd_crawler 任务入口（真实采集/落库）
├─ tests/
│  ├─ conftest.py
│  ├─ test_models.py
│  ├─ test_collectors.py
│  └─ test_repository_job.py
├─ configs/example_job.json
├─ apps/pdd_profit_collect.py
├─ exports/           # 本地离线抓包样例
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

### 3.3 商品总成交明细

- 真实接口：`POST https://mms.pinduoduo.com/sydney/api/goodsDataShow/queryGoodsDetailVOListV2ForMMS`，由商品数据页 `https://mms.pinduoduo.com/sycm/goods_effect` 的实时请求取得 anti-content 与动态字体，`ProductCollector` 分页读取 `result.goodsDetailList`，严格核对 `totalNum` 对应的条数与非空页数。
- 核心字段：`goodsId → goods_id`、`goodsUv → new_goods_visitors`（新增商品访客数）、`goodsVcr → conversion_rate`（成交转化率）、`statDate → stat_date`；同时保留 `goods_name`、`goods_pv`、`decoded_fields` 与 `raw`。
- 拼多多把这两项指标用私用区动态字体混合返回。采集器按每次响应实际使用的字体严格解码：逐页即时归一化、拒绝未映射字符和不配套字体，避免跨页换字体后把旧映射用于新数据。
- `product_summary` 的 Schema 为 v2；旧 v1 定义保留用于历史读取。通过 `scope="product"` 或 `scopes=["product"]` 启用。
- 营销列表（稳定成本、全店托管）和商品总成交列表均拒绝缺失/无效总数、条数不符及页数不符；空结果也须经过完整性校验。营销与商品请求共用进程级 `_PlatformRequestGate`：进程内首次立即发送，后续翻页、数据源切换、失败重试、重新取凭证及相邻任务的首次请求均随机等待 10–20 秒；互斥锁覆盖完整请求尝试，并行适配器无法绕过，跨进程不共享计时。

### 3.4 统一入库

- `CollectionStore` 读取 `MYSQL_COLLECTION_DATABASE`，使用 `common.db.MysqlClient`；未配置时报错。
- `register_schemas()` 幂等登记 `collect_schemas`（稳定成本与全店托管为 v1，商品总成交为 v2，带中文字段说明和必填字段；商品历史 v1 保留）。
- `save_snapshot()` 在单个事务内插入 `collect_batches`、`collect_parts`，调用 `common.collection.repository.save_records` 写 `collect_data`；失败显式回滚，成功提交；空结果也生成完成空批次。

### 3.5 TaskHub 入口

- `run_collection_job(payload)`：
  - 只有 `_worker_device_id` 等运行时元信息、没有任何店铺/账号/采集参数 → `idle`；
  - `dry_run=true` → 不联网不写库，返回 `dry_run`；
  - **TaskHub 标准触发 payload 直接真实采集**：网关只下发 `_worker_device_id`、`run_device_id`、`shop_info`、`shop`、`account_name`、`子账号`、`销售店铺`、`销售渠道`、`scopes`，没有手工 `shop_id` / `business_date`。任务取 `shop_info.shop_key`（或回退店铺标识）作为 `scope_key`，日期默认取北京时间的当天（UTC+8），`scopes` 缺省 `["stable_cost", "whole_shop", "product"]`，会同时采集稳定成本推广明细、全店托管汇总与商品明细、商品总成交明细；也保留网关传入的其他范围和逗号串解析，显式只传某一范围时仅执行该范围。手工 payload 的显式 `shop_id` / `business_date` 仍优先。
  - 编排层按 `data_type + scope_key + business_key` 去重：稳定成本与商品总成交可以包含相同商品 ID，不会误判冲突；同类型同范围重复业务键仍拒绝。
  - 非 dry-run → 先校验统一库配置，再按 `pdd_publish` 同款流程准备登录态（懒导入 `_task_session_account`、`_login_credentials_from_shop`、`AutoRunOptions`、`_prepare_client`；默认 `auto_login=true`，成功后设 `client.auto_persist=True` 实时回写 Cookie），调用 `ensure_anti()`、采集、校验、按数据类型/范围/日期分组落库；返回 `complete`、批次数和 `batch_ids`。
  - 失败结果统一带 `report.block`，Worker 会把具体原因回传 TaskHub `last_error`，不再只显示 `job ok=false`。
- 根仓库 `apps/registry.py` 已注册 `pdd_crawler` 并导入薄桥接 `apps/pdd_crawler.py`。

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

- 已执行：`python -m pytest tests -q`（在 `pdd/crawler` 目录），62 个测试通过（真实抓包字段映射、分页、全店托管 103 行、商品动态字体与分页匹配、仓储事务替身、任务编排、TaskHub 标准 payload 默认真实触发与登录参数装配）。
- 已验证：`apps.registry` 能加载 `pdd_crawler` 任务；TaskHub 空 payload 返回 `idle`。
- 真实环境已验证：不传 `scopes` 的默认任务在联调店铺 `pdd_local_debug` 上返回 `ok=true`、`status=complete`、共 129 条；四个批次均为 `complete`：`stable_cost_detail` 4 条、`whole_shop_summary` 1 条、`whole_shop_detail` 94 条、`product_summary` 30 条（v2，`new_goods_visitors` 与 `conversion_rate` 无缺失）。全店托管汇总样本：日限额 220.00、目标投产比 5.15、花费 224.72、净交易额 876.58、净实际投产比 3.90、净成交笔数 26。本地调试数据不代表正式店铺本轮已经重跑。
- 下游 Feishu 同步不在本目录范围内，统一采集库由独立下游任务读取。
- 登录测试账号由用户配置到采集专用环境变量或本地 Session，不写入仓库；生产店铺首次启用新默认范围后，需在 TaskHub 重新触发一次并核对 `stable_cost_detail`、`whole_shop_summary`、`whole_shop_detail`、`product_summary` 四个批次。若 TaskHub 应用或任务保存过旧的显式 `scopes`（例如只含 `stable_cost` 或 `stable_cost,product`），需在界面加入 `whole_shop` 或清空，缺省值才会覆盖全店托管。

## 6. 验证命令

```powershell
# 仓库根目录
python -m pytest pdd/crawler/tests -q

# 本地 dry-run（crawler 目录）
python -m apps.pdd_profit_collect configs/example_job.json --dry-run
```
