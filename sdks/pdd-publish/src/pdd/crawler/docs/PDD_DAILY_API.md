# 拼多多每日利润采集接口文档

> 版本：v1.1　更新日期：2026-12-28
> 适用范围：恩零「拼多多每日利润采集计划 → 单元采集 → 飞书状态回写 → 成功单元派生飞书业务明细同步」链路。
>
> 本文按当前代码实际行为编写；外部工作流、定时触发和告警通知不属于本仓库本次新增的应用代码。

## 1. 应用组成

| 恩零 应用名 | 职责 | 是否访问拼多多 | 是否写采集库 | 最大并发 |
|---|---|---|---:|---:|
| `pdd_daily_plan` | 读取飞书「店铺采集配置表」，把启用店铺的采集范围展开成 `店铺 × 数据类型` 的待办清单 | 否 | 否 | 1 |
| `pdd_daily_unit` | 领取一个 `item`，只采集、落库一种数据类型，并回写该单元和店铺看板状态 | 是 | 是 | 3 |
| `pdd_daily_feishu_sync` | 读取统一采集库完整日快照，幂等同步飞书业务明细表；由成功单元自动派生，也可显式调用 | 否 | 否 | 配置值 |

原应用 `pdd_crawler` 保持不变：仍可手工处理一个店铺的多个采集范围；`pdd_daily_unit` 在其采集链路上增加单类型过滤和每日状态台账。

## 2. 总体流程

```mermaid
flowchart TD
    W["定时器 / 外部工作流"] -->|"只发一次 POST /api/admin/dispatch-tasks"| P["恩零 根任务 pdd_daily_plan"]
    P --> R["读取飞书 店铺采集配置表"]
    R --> C1{"启用行是否合法"}
    C1 -- "店铺ID为空 / 未知采集范围" --> PF["返回 ok=false；恩零 根任务失败"]
    C1 -- "合法" --> E["展开 items：店铺 × 数据类型\nBI利润 放入 skipped"]
    E --> A["计划任务 ACK：result.ok=true、result.items=items"]
    A -->|"fanout.field = items"| F["恩零 为每个 item 创建独立 pdd_daily_unit 子任务\n按店铺、账号、设备路由"]
    F --> U1["单元开始：飞书日志 upsert 为 运行中\n店铺看板置为 运行中"]
    U1 --> J["run_collection_job 只采集指定 data_type\n统一写入 MySQL 采集库"]
    J --> U2["单元结束：日志写终态\n聚合刷新店铺看板"]
    U2 --> G{"单元 ACK 是否确认\nresult.ok=true 且未跳过"}
    G -- "是（含完整空快照）\n同一事务派生" --> S["创建 pdd_daily_feishu_sync 子任务\npayload 仅带本店铺/日期/run_id/单数据类型"]
    S --> L["挂到同一个 workflow_id\n下游按完整快照写对应飞书业务表"]
    G -- "否：采集失败，不派生同步" --> Z["外部工作流收口：检查本轮各任务回写状态\n不是 成功 则发飞书通知"]
    S -. "派生失败：本次单元 ACK 失败\n不留下半成品同步任务" .-> Z
    L --> Z
```

一次运行只有最前面的创建根任务需要发 HTTP 请求；后续两级派发、领单、ACK 和子任务路由由 恩零 完成。每个采集单元独立派生自己的同步任务，互相不阻塞；同步任务失败不回滚已提交的采集快照。

## 3. 恩零 创建根任务

### 3.1 请求

```http
POST {TASKHUB_BASE_URL}/api/admin/dispatch-tasks
Content-Type: application/json
X-Auth-Token: <TASKHUB_TOKEN>
```

管理端也接受 `Authorization: Bearer <管理员 JWT>`。不要把真实 Token 写进文档、代码仓库或日志。

### 3.2 请求体示例

```json
{
  "job": "pdd_daily_plan",
  "payload": {
    "run_id": "PDD-20261227-001",
    "run_date": "2026-12-27",
    "fanout": {
      "job": "pdd_daily_unit",
      "field": "items"
    }
  }
}
```

说明：

- `fanout` 必须放在 `payload` 内。恩零 领单时会取出并隐藏它，Worker 不会在业务参数中看到 `fanout`。
- `fanout.field` 必须是 **`items`**，不是 `result.items`。恩零 直接对根任务 ACK 的 `result` 取该字段。
- 响应 HTTP 200 表示根任务已创建，业务结果看后续任务状态与结果；返回的 `task_id` 可用于查询、追踪或工作流关联合并。
- 外部工作流如记录运行状态，建议每次触发显式生成唯一 `run_id` 并固定传入；后续飞书日志按 `run_id` 聚合。

### 3.3 外部工作流收口约定

工作流负责等待本轮任务终态，并按回写的运行状态决定是否通知。按“不是成功就通知”的业务约定：

- 日志 `状态 = 成功`：正常完成。
- `失败`、`空数据`：不是“成功”，发飞书通知；通知中附店铺、数据类型、错误信息/记录数。
- 长时间仍为 `运行中` 或预期任务无日志：由工作流按超时处理并通知，不能当作成功。
- 本仓库应用不负责发送收口通知，也不负责重置上一轮的飞书状态；这两项由外部工作流执行。

## 4. 应用一：`pdd_daily_plan`

### 4.1 入参

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---:|---|---|
| `run_id` | string | 否 | `pdd-daily-YYYYMMDD-<12位hex>` | 本轮运行唯一标识；重试同一轮时由调用方传入相同值更利于追踪 |
| `run_date` | string | 否 | 中国时区（UTC+8）当天 | 业务统计日期，严格 `YYYY-MM-DD`，不接受无前导零等其他写法 |
| `fanout` | object | 是（定时计划） | 无 | 恩零 扇出规则：`{"job":"pdd_daily_unit","field":"items"}` |

`默认统计日期规则` 字段当前没有被计划应用解释；统计日期由触发工作流计算后通过 `run_date` 传入，未传时取中国时区当天。

### 4.2 成功返回

```json
{
  "ok": true,
  "job": "pdd_daily_plan",
  "status": "planned",
  "run_id": "PDD-20261227-001",
  "run_date": "2026-12-27",
  "items": [
    {
      "unit_key": "PDD-20261227-001:SHOP-A:stable_cost_detail",
      "run_id": "PDD-20261227-001",
      "run_date": "2026-12-27",
      "shop_id": "SHOP-A",
      "shop_key": "SHOP-A",
      "shop_name": "示例拼多多店铺",
      "mall_id": "MALL-1",
      "data_type": "stable_cost_detail",
      "scope": "稳定成本推广",
      "device_id": "box-a",
      "account_note": "人工备注",
      "config_record_id": "rec-config-1"
    }
  ],
  "skipped": [],
  "summary": {
    "enabled_shops": 1,
    "units": 1,
    "skipped": 0
  }
}
```

补充：恩零 扇出时给子任务外层附加 `item`、`item_index`、`item_count`、`batch_id`、`upstream_task_id`、`_split` 等字段，并注入 `shop_info`、账号和 `_worker_device_id`。这些属于调度上下文，`run_daily_plan` 返回的原始 `items` 不带上述外层字段。

### 4.3 `item` 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `unit_key` | string | `run_id:shop_id:data_type`，本轮同店同类型的稳定主键；日志和重试防重用 |
| `run_id` | string | 本轮运行 ID |
| `run_date` | string | 统计日期 `YYYY-MM-DD` |
| `shop_id` | string | 飞书配置表的店铺 ID |
| `shop_key` | string | 恩零 路由用店铺键，本实现取值等于 `shop_id`；必须与 恩零 店铺目录中的 `shop_key` 一致 |
| `shop_name` | string | 展示名称，可为空 |
| `mall_id` | string | 拼多多商城 ID，可为空，后续传入采集任务 |
| `data_type` | string | 单元唯一数据类型，见下表 |
| `scope` | string | 对应中文采集范围，用于展示及飞书日志 |
| `device_id` | string | 配置表的期望执行设备文本，可为空；支持逗号、中文逗号或顿号分隔多个设备 |
| `account_note` | string | 账号备注，只作为信息展示；**不是** 恩零 账号名，也不参与选账号 |
| `config_record_id` | string | 飞书配置行 `record_id`，用于回写对应店铺看板 |

### 4.4 采集范围展开规则

| 飞书中文范围 | 对应 `scope`（原采集器） | 展开的 `data_type` | 是否支持 |
|---|---|---|---|
| 稳定成本推广 | `stable_cost` | `stable_cost_detail` | 是 |
| 全店托管 | `whole_shop` | `whole_shop_summary`、`whole_shop_detail` | 是，拆成两个独立单元 |
| 商品总成交 | `product` | `product_summary` | 是 |
| BI利润 | — | `bi_profit`（仅进入 `skipped`） | 当前没有采集器，不创建任务 |

规则细节：

- 只处理 `是否启用` 为真的行；飞书布尔 `true` 或字符串 `1/true/yes/on` 均视为启用。
- `店铺ID` 必填；任一启用行缺少店铺 ID，计划整体失败，不扇出。
- `采集范围` 可为飞书多选或手工逗号串，去重且保留配置中的先后顺序。
- 任一启用行出现未知范围，计划整体失败。
- `BI利润` 放入 `skipped`：`{"shop_id":"...","data_type":"bi_profit","scope":"BI利润","reason":"..."}`；`summary.skipped` 统计的是跳过项数，不是店铺数。
- 同一轮中同一店铺只取第一条启用的配置行；后续重复店铺行整行忽略，不合并其采集范围，也不重复计入 `enabled_shops` 或 `skipped`。因此同一店铺同类型只会生成一个 `item`。
- 配置表读取采用分页全量（每页 100），包括所有启用行。
- `账号备注` 仅随任务展示。恩零 优先使用 `item.account_name`（计划应用不产出该字段）；未显式给账号时，仅当该店铺恰好有一个启用账号才自动选择，多账号不猜测。

### 4.5 失败返回

```json
{
  "ok": false,
  "job": "pdd_daily_plan",
  "status": "invalid_config",
  "error": "启用配置行 rec-config-1 缺少店铺ID",
  "report": {"ok": false, "block": ["启用配置行 rec-config-1 缺少店铺ID"]}
}
```

| `status` | 含义 |
|---|---|
| `invalid_payload` | `run_date` 无效或不是严格 ISO 日期 |
| `config_error` | 缺少飞书凭据、读取配置表异常、返回格式错误 |
| `invalid_config` | 启用行缺少店铺 ID，或含未知采集范围 |

计划失败时不会创建任何单元，错误最多保留 800 字符。

## 5. 恩零 扇出与路由（`pdd_daily_unit`）

恩零 在根任务 ACK `ok=true` 后读取 `result.items`。仅当子任务目标是 `pdd_daily_unit` 时启用以下路由：

| `item` 字段 | 行为 |
|---|---|
| `shop_key` | 必须为非空字符串；按 恩零 店铺目录查出店铺并注入子任务 `shop_info`。未知店铺导致子任务创建失败 |
| `account_name` | 可选字符串；显式指定时优先。未指定时，店铺恰好一个启用账号则自动绑定，否则留空交给 Worker 登录解析暴露问题 |
| `device_id` | 可选；可为字符串（支持 `,`、`，`、`、` 分隔）或字符串数组。非空时覆盖期望执行设备；为空/缺省继承父任务运行设备 |

计划应用生成的 `device_id` 来自配置表；`account_note` 不会当作 `account_name`。普通 fanout 子任务仍继承父任务路由，不受此特殊规则影响。

## 6. 应用二：`pdd_daily_unit`

### 6.1 入参

由 恩零 自动投递，通常无需人工构造。业务核心是 `payload.item`：

```json
{
  "item": {
    "unit_key": "PDD-20261227-001:SHOP-A:product_summary",
    "run_id": "PDD-20261227-001",
    "run_date": "2026-12-27",
    "shop_id": "SHOP-A",
    "shop_key": "SHOP-A",
    "data_type": "product_summary",
    "scope": "商品总成交",
    "device_id": "box-a"
  },
  "item_index": 0,
  "item_count": 1,
  "_split": true,
  "upstream_task_id": "<根任务 task_id>",
  "shop_info": {"shop_key": "SHOP-A"},
  "_worker_device_id": "box-a"
}
```

校验规则：

- `item` 必须是对象。
- `run_id`、`shop_id` 必填。
- `run_date` 必须是有效且规范的 `YYYY-MM-DD`。
- `data_type` 必须是 `stable_cost_detail`、`whole_shop_summary`、`whole_shop_detail`、`product_summary` 之一。
- 若回传 `unit_key`，必须等于 `run_id:shop_id:data_type`，否则判为参数不一致。
- `shop_key` 缺省时回退 `shop_id`；`scope` 按 `data_type` 规范化，不信任调用方随意指定。
- 真实登录凭据由 恩零 店铺账号绑定注入，接口文档不传递、不记录明文密码或完整 Token。

### 6.2 执行顺序与成功返回

执行顺序固定：校验 item → 日志 upsert `运行中` → 原采集链路只保留目标 `data_type` 并落统一 MySQL → 写日志终态 → 聚合刷新店铺看板。日志开始/终态写失败会让单元以失败结束，避免出现调度系统看不见的采集。

Worker 上报结果时，恩零 对 `pdd_daily_unit` 保留业务 `result`。ACK 确认 `result.ok=true` 且任务未被跳过时，网关在同一事务中派生一个只同步本单元 `data_type` 的 `pdd_daily_feishu_sync` 子任务，并关联到同一 `workflow_id`。`status="空数据"` 但 `ok=true` 仍会派生，以便按完整空快照清理飞书旧行。派生失败（例如同步应用未启用或不存在）会使本次单元 ACK 失败并返回 `下游生成失败：...`；恢复同一单元任务、重试成功并确认后仅派生一次，重复 ACK 幂等。自动派生参数与幂等规则见第 12 节。

单类型下推约定：`whole_shop_detail` 只请求商品列表分页，不请求计划信息与区间报表；`whole_shop_summary` 在单元 `mall_id` 非空时直接请求计划和报表，只有缺失 `mall_id` 时才额外请求商品列表推导。白名单不含的其他采集范围不会调用对应采集器。

成功且有数据时返回（保留原采集结果字段并覆盖为单元状态）：

```json
{
  "ok": true,
  "job": "pdd_daily_unit",
  "status": "成功",
  "unit_key": "PDD-20261227-001:SHOP-A:product_summary",
  "run_id": "PDD-20261227-001",
  "run_date": "2026-12-27",
  "shop_id": "SHOP-A",
  "data_type": "product_summary",
  "scope": "商品总成交",
  "records": 128,
  "batch_ids": ["<采集批次ID>"],
  "batches": [{"data_type": "product_summary", "scope_key": "SHOP-A", "batch_id": "<采集批次ID>", "count": 128}],
  "status_written": true
}
```

成功但零条记录：仍按既有采集规范提交完整空批次，`ok=true`、`records=0`、返回及日志 `status="空数据"`，不应自动重试。

### 6.3 返回状态与失败阶段

| `status` | `ok` | 飞书日志状态 | 含义 |
|---|---:|---|---|
| `成功` | true | 成功 | 采集并落库成功，记录数 > 0 |
| `空数据` | true | 空数据 | 采集链路成功，记录数 = 0；按业务约定不属于“成功”告警口径 |
| `失败` | false | 失败 | 采集器报错、抛异常、返回非对象或记录数无法解析 |
| `invalid_payload` | false | 不写日志 | item 缺失或字段校验失败，未开始采集 |
| `status_start_failed` | false | 不写日志/保持原样 | 构造状态台账客户端或写“运行中”失败，不进入采集 |
| `status_finish_failed` | false | 可能仍为运行中 | 采集可能已入库，但写终态失败；若采集阶段已成功，返回结果会保留 `records`、`batch_ids`、`batches`、`collection_status="complete"` 供核对入库结果 |

其他细节：

- 采集阶段 `ok=false` 时统一返回 `job=pdd_daily_unit`、`status=失败`，错误摘要最多 800 字符。
- `status_finish_failed` 且采集阶段成功时，`collection_ok=true`；日志可能仍是“运行中”，不能仅凭返回的批次号判断飞书终态已写入。
- 日志终态写成功但店铺看板刷新失败时，单元仍保持成功；返回会附带 `status_warnings`（看板更新告警）。
- 状态回执里的 `status_written=true` 表示终态日志已写入；早期失败没有该字段。
- 飞书原始字段里 `采集范围` 对全店托管的两种类型都写 `全店托管`；区分任务靠 `任务ID` 中的 `data_type`。

## 7. 飞书表结构与状态机

默认使用同一个飞书多维表格 App Token：`CRF6bXhFcaJ7QiscsCAcijkBnMf`。

环境变量覆盖顺序：`PDD_DAILY_APP_TOKEN`、`PDD_DAILY_CONFIG_TABLE_ID`、`PDD_DAILY_LOG_TABLE_ID` 可覆盖代码默认值；飞书客户端需要根环境 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`。

### 7.1 店铺采集配置表

默认表 ID：`tblHb2Z9BMmnowLM`。

| 字段 | 飞书类型 | 应用读取/写入 | 说明 |
|---|---|---|---|
| 店铺ID | 文本 | 读 | 启用行必填；同时作为 `shop_key`、SQL `scope_key` |
| 店铺名称 | 文本 | 读 | 仅展示，进入 item |
| mall_id | 文本 | 读 | 可选，进入 item |
| 采集范围 | 多选 | 读 | 选项：稳定成本推广、全店托管、商品总成交、BI利润 |
| 默认统计日期规则 | 文本 | 不读取 | 仅说明性配置，实际日期由 `run_date` 决定 |
| 是否启用 | 复选框/布尔语义 | 读 | 关闭行完全忽略 |
| 设备ID | 文本 | 读 | 非空时用于路由期望设备 |
| 最近采集状态 | 单选 | 写 | 未采集 / 运行中 / 成功 / 失败 / 空数据 |
| 失败原因 | 文本 | 写 | 开始清空；结束时聚合失败单元的原因，最多 800 字符 |
| 账号备注 | 文本 | 读 | 展示信息，不参与账号选择 |
| 最近采集时间 | 日期时间 | 写 | 开始写开始时间；终态写结束时间（Unix 毫秒） |

### 7.2 采集任务日志表

默认表 ID：`tblzpfIbt7hThXf6`。每轮每店每数据类型一行，`任务ID` 为 upsert 业务主键。

| 字段 | 飞书类型 | 说明 |
|---|---|---|
| 任务ID | 文本 | `unit_key = run_id:shop_id:data_type` |
| 运行ID | 文本 | `run_id` |
| 店铺ID | 文本 | `shop_id` |
| 统计日期 | 日期时间 | `run_date` 当天中国时区零点对应的 Unix 毫秒 |
| 采集范围 | 单选 | 稳定成本推广 / 全店托管 / 商品总成交；BI利润不产生单元 |
| 状态 | 单选 | 运行中 / 成功 / 失败 / 空数据 |
| 记录数 | 数字 | 开始置 0；终态写落库记录数，失败为 0 |
| 错误信息 | 文本 | 空白归一化并截断到 800 字符；成功清空 |
| 批次ID | 文本 | 多个采集批次逗号分隔，最多 2000 字符；开始清空 |
| 开始时间 | 日期时间 | Unix 毫秒 |
| 结束时间 | 日期时间 | Unix 毫秒；开始/重试时先清空 |

### 7.3 单元状态机

```mermaid
stateDiagram-v2
    [*] --> 运行中: "单元 begin 写日志（同日同单元重试则更新原行）"
    运行中 --> 成功: "采集 ok 且 records > 0"
    运行中 --> 空数据: "采集 ok 且 records = 0"
    运行中 --> 失败: "采集异常 / 返回 ok=false / 记录数非法"
    成功 --> 运行中: "同一 unit_key 再次执行"
    空数据 --> 运行中: "同一 unit_key 再次执行"
    失败 --> 运行中: "同一 unit_key 重试"
```

`begin` 失败本身不会留下“运行中”日志；`finish` 失败则可能保留“运行中”，由工作流超时/非成功规则兜底。

### 7.4 店铺看板聚合规则

单元终态写日志后，按**当前配置行的采集范围**得到该店本轮预期数据类型集合，再读取同一 `run_id + shop_id` 的日志按 `unit_key` 聚合：

1. 任一预期类型缺失日志，或任一状态不是终态（成功/失败/空数据）→ 店铺看板 `运行中`。
2. 全部终态且有一个及以上 `失败` → `失败`，`失败原因` 拼接各失败类型的 `data_type: 错误信息`。
3. 全部终态且全部为 `空数据` → `空数据`。
4. 全部终态，有 `成功`（可能同时有空数据）且无失败 → `成功`。

开始阶段任一单元会把看板置 `运行中`、清空失败原因；每个单元结束都重新聚合并更新最近采集时间。看板刷新属于尽力而为：失败只记录告警，不回滚已落库数据，也不改写单元日志终态。

示例：某店选择「全店托管」，预期是 `whole_shop_summary` 和 `whole_shop_detail`。只有汇总成功时看板仍为 `运行中`；汇总成功、明细成功 → `成功`；汇总成功、明细失败 → `失败`；两者都空 → `空数据`。

## 8. 数据落库映射

| 单元 `data_type` | 原始任务范围 `scopes` | 业务含义（按名称） |
|---|---|---|
| `stable_cost_detail` | `stable_cost` | 稳定成本推广商品明细 |
| `whole_shop_summary` | `whole_shop` | 全店托管汇总 |
| `whole_shop_detail` | `whole_shop` | 全店托管商品明细 |
| `product_summary` | `product` | 商品总成交明细/汇总指标 |

单元调用原 `run_collection_job` 时固定：

```json
{
  "shop_id": "<item.shop_id>",
  "business_date": "<item.run_date>",
  "scopes": ["<data_type 对应的原范围>"],
  "data_types": ["<item.data_type>"],
  "run_id": "<item.run_id>",
  "device_id": "<实际领取设备>"
}
```

结果写统一 MySQL 采集库（`MYSQL_COLLECTION_DATABASE`）的既有快照/明细表，每条业务记录落 `collect_data`；商品总成交使用 schema v2，其余按当前仓库登记的版本。`device_id` 审计值优先取 恩零 实际领取设备 `_worker_device_id`。

## 9. 调用示例

### 9.1 触发一轮（唯一一次 HTTP 请求）

```bash
curl -X POST "{TASKHUB_BASE_URL}/api/admin/dispatch-tasks" \
  -H "Content-Type: application/json" \
  -H "X-Auth-Token: ${TASKHUB_TOKEN}" \
  -d '{
    "job": "pdd_daily_plan",
    "payload": {
      "run_id": "PDD-20261227-001",
      "run_date": "2026-12-27",
      "fanout": {"job": "pdd_daily_unit", "field": "items"}
    }
  }'
```

### 9.2 本地直接验证计划应用（不经 恩零、不扇出）

```python
# 以下为进程内调用示例，不是 HTTP 接口；真实运行先加载 pdd 包环境变量。
from profit_crawler.daily_plan import run_daily_plan

result = run_daily_plan({"run_id": "LOCAL-TEST", "run_date": "2026-12-27"})
print(result["ok"], result["status"], result["summary"])
```

### 9.3 本地直接验证单个单元（需自行准备 item 和可用环境）

```python
from profit_crawler.daily_unit import run_daily_unit

result = run_daily_unit({"item": {...}})
```

本地直接调用不会获得 恩零 注入的 `shop_info`、账号、设备上下文；真实每日执行应通过 恩零 扇出。

## 10. 运行前提与当前边界

- 根环境配置飞书应用凭据、统一 MySQL 采集库、恩零 调度及拼多多账号会话；拼多多账号需在 恩零 中绑定到对应店铺，且至少有一个启用账号供自动选择。
- 恩零 网关与 Worker 必须部署包含本次 `pdd_daily_unit` 扇出路由、`data_types` 单类型过滤、服务端 `pdd_daily_unit → pdd_daily_feishu_sync` 自动派生以及三个应用注册代码的版本；仅登记应用记录而远端仍是旧代码，无法完成整条链路。同步应用须已登记并启用。
- 2026-12-27 文档生成时的线上检查：`pdd_daily_plan`、`pdd_daily_unit` 已登记且启用；未对远端服务执行部署重启；飞书两张台账当时均为 0 行；真实端到端采集与工作流通知未实跑。
- 自动化测试已覆盖计划展开、BI利润跳过、非法范围/日期、单类型采集、成功/空数据/失败、日志 upsert、店铺看板聚合、路由和账号设备绑定；恩零 派发测试覆盖成功/空快照自动派生、失败或回执定位不一致不派生、同工作流关联、重复 ACK 幂等、应用未启用时失败回滚与恢复重试只派生一次。
- 业务明细同步 `pdd_daily_feishu_sync` 已接入每日链路：由成功单元在同工作流内自动派生，也可显式调用补采/重跑；说明见第 12 节。

## 11. 代码索引

| 内容 | 文件 |
|---|---|
| 恩零 应用包装入口 | `applications/pdd_daily_plan/main.py`、`applications/pdd_daily_unit/main.py`、`applications/pdd_daily_feishu_sync/main.py` |
| 注册内置应用 | `taskhub_sdk/registry.py` |
| 计划展开 | `platforms/pdd/crawler/profit_crawler/daily_plan.py` |
| 单元执行与状态结果 | `platforms/pdd/crawler/profit_crawler/daily_unit.py` |
| 飞书日志、看板与聚合 | `platforms/pdd/crawler/profit_crawler/daily_status.py` |
| 飞书业务明细快照同步 | `platforms/pdd/crawler/profit_crawler/feishu_sync.py` |
| 原采集编排及 `data_types` 过滤 | `platforms/pdd/crawler/profit_crawler/job.py`、`pipeline.py` |
| 恩零 每日单元扇出路由、自动派生同步及其 ACK/广播接线 | `taskhub_server/app/store.py`、`taskhub_server/app/routers/dispatch.py` |
| 离线单元测试 | `platforms/pdd/crawler/tests/test_daily.py`、`tests/test_feishu_preparation_dispatch.py` |

## 12. 下游：飞书业务明细同步 `pdd_daily_feishu_sync`（成功单元自动派生）

### 12.1 自动派生与重试约定

- **触发条件**：恩零 收到 `pdd_daily_unit` 的 ACK，`result.ok=true`、任务未被跳过，且回执中出现的 `shop_id`、`shop_key`、`run_id`、`run_date`、`data_type` 与计划快照一致。`status="成功"` 与 `status="空数据"` 均可派生；`ok=false` 或仅跳过回执不派生。
- **父子关系**：自动创建的任务 `job="pdd_daily_feishu_sync"`、`report_result=false`，继承单元任务优先级/过期时间并按 `shop_key` 路由，同时由网关关联到单元的同一个 `workflow_id`。每个成功单元独立生成一个同步任务，不等待同店其他数据类型。
- **最小参数**：`shop_id`、`shop_key`、`run_id`、`run_date`、`data_types: [该单元类型]`、`upstream_task_id`（单元任务 ID），以及计划 item 中可用的 `unit_key`、`shop_name`。网关把自身生成的同步 `task_id` 写回持久化 payload 作为同步器幂等账本标识；不传采集明细、原始响应、`shop_info`、账号或密码。
- **事务与幂等**：派生与单元 ACK 在同一数据库事务提交。`pdd_daily_feishu_sync` 未登记、未启用或派生参数/定位校验失败时，本次单元 ACK 判为失败（`下游生成失败：...`），不产生半成品同步任务，也不广播成功。之后恢复同一单元任务并确认成功，只产生一个同步任务；同一单元重复 ACK 不再创建、不覆盖已派生结果。
- **失败隔离**：单元成功回执派生后，同步任务自身失败不回滚采集快照，也不改写单元任务状态；可在同工作流重跑该同步子任务，或按下方手工接口显式重试。合法完整空快照仍走同步，以账本管理的删除清理对应飞书旧行。

### 12.2 手工调用与执行约束

`applications/pdd_daily_feishu_sync/main.py` 薄注册，实际实现在 `platforms/pdd/crawler/profit_crawler/feishu_sync.py`。任务只调用 `FeishuDailySync.run(payload)`：不访问拼多多、不创建采集批次，只读统一采集库 `collect_latest`。运行前需根环境具备 `MYSQL_COLLECTION_DATABASE`、`FEISHU_APP_ID`、`FEISHU_APP_SECRET`；可选 `PDD_DAILY_APP_TOKEN`、`PDD_DAILY_CONFIG_TABLE_ID` 覆盖默认多维表。同步目标固定为四张业务表：`stable_cost_detail`、`whole_shop_summary`、`whole_shop_detail`、`product_summary`。

入参字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `shop_id` | 是 | 统一采集库范围 `scope_key`，也是目标行的 `店铺ID` |
| `run_date` / `business_date` | 是 | 规范 `YYYY-MM-DD`；`run_date` 优先 |
| `data_types` | 否 | 四类白名单的子集，省略时为全部四类；去重并保持顺序 |
| `shop_name` | 否 | 显式名称优先；省略时只读配置表按 `店铺ID` 唯一解析，无法唯一确定返回 `shop_name_unavailable` |
| `task_id` / `_task_id` / `run_id` | 否 | 本次同步的账本 `task_id`；缺少时生成 UUID。目标行 `任务ID` 优先保留采集记录的 `task_id` |

返回成功为 `{"ok": true, "job": "pdd_daily_feishu_sync", "status": "ok", "shop_id": ..., "business_date": ..., "tables": {...}}`；每张表包含 `created/updated/unchanged/deleted/empty` 计数。失败统一返回 `ok=false`、`status=failed`、`error_code` 和最多 500 个 UTF-8 字节的 `error`，错误码包括入参/配置错误、`missing_snapshot`、`snapshot_inconsistent`、`target_conflict`、`target_duplicate`、`unmanaged_target_row`、`mapping_failed`、`sync_in_progress` 及外部写入结果未知等。

一致性约定：

1. 仅最新完整、类型为 `snapshot` 且覆盖面包含业务日的采集批次可同步；完整空批次会删除该店当日由账本管理的旧行。`running`、`failed`、`incremental` 不覆盖既有飞书数据。
2. 公式键使用飞书只读的 `唯一键`：汇总为 `日期_店铺名称`，其它表为 `日期_店铺名称_商品ID`。只读列表不写公式列。命中其它店铺或日期立即冲突；未由账本管理且不在目标快照中的同店同日行也会阻断该表写入。
3. `collect_sync_records` 以 `(target_type=数据类型, target_key=表ID, business_key_hash)` 唯一标识一行。外写前先提交状态，成功再回写；异常记 `unknown`，重试先读飞书实际状态。删除同样先占位，回执丢失后不盲目再次删除。
4. 幂等以采集 `data_hash`、公式目标 `record_id` 和账本状态共同判断，不以 `data_id` 判断。同内容新批次不改写飞书；同键不同内容走更新，不新增重复行。
5. 按固定顺序同时持有两把 MySQL `GET_LOCK`：“店铺名称 + 日期”的公式命名空间锁覆盖跨 `shop_id` 同名冲突，“`shop_id` + 日期”的范围锁覆盖同一店铺改名时的清理冲突。任一锁被占用即释放已拿到的锁并返回 `sync_in_progress`。调用方可传多个 `data_types`，表之间顺序执行、分别提交；后表失败不回滚已写成功的前表，可安全重跑补齐。
6. 字段数值去千分位、百分比转数值，计数要求整数；状态文本不猜测未知码。详细字段映射与解析规则见 `README.md`。

当前验证边界：离线回归 **137 passed**（其中同步 **34 passed**），覆盖新批次同内容不改写、回执丢失回查、完整空快照清理、店铺隔离和冲突保护；测试已模拟 PyMySQL 对 JSON 列返回文本的真实形态。2026-12-28 使用真实统一采集库与默认飞书表，完成 `stable_cost_detail` 两个已采集业务日（2026-12-27、2026-12-28）的同步：共新增 8 行，公式唯一键、统计日期、文本字段及全部数值逐项回读一致；2026-12-28 以新任务编号重跑返回 `unchanged=4`，记录编号与内容均未变。其余三张表只完成真实快照映射与目标表结构干跑，真实更新、删除、完整空快照和回执丢失恢复仍由离线测试覆盖。未部署远端 Worker；恩零 管理端登记状态未确认，管理接口未接受当前 Worker 凭据。
