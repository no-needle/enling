# addWithSchema / editWithSchema 提交体（抓包对照）

来源：2026-11-21 同店实抓；`check_status=2`。

## 新建 vs 编辑

| | `addWithSchema`（新建） | `editWithSchema`（编辑） |
|--|-------------------------|--------------------------|
| 顶层 `product_id` | **无** | 有，如 `"3855…"` |
| `context.product_id` | `"0"` | 真实商品 ID |
| 成功 `data` | `{ "product_id": "新ID" }` | `{ "audit_pass": true }` |
| SKU `id` | 前端临时 uuid | 已有 `sku_id` |
| SKU 库存 | `stock_info: { stock_num }` | 同左，还可有 `stock_inc_num` 等 |
| `start_sale_type` | `"0"` | 曾见 `"1"` |
| `feature.stock_incr_mode` | `false` | `true`（编辑库存增量） |
| `operation_list` | `["select_normal","normal"]` | `null` |
| `model_type` | `""` | `"normal"` |

## 顶层（新建）

```json
{
  "schema": { "model": {}, "context": {} },
  "category_id": "1000005946",
  "context": { /* 精简版 */ },
  "pass_through_extra": {},
  "request_extra": { "_aToken": "…" },
  "check_status": 2,
  "session": {},
  "appid": 1,
  "__token": "…",
  "_bid": "ffa_goods",
  "_lid": "…"
}
```

Query：`check_status` / `appid` / `__token` / `_bid` / `_lid` / `verifyFp` / `fp` / `msToken` / `a_bogus`。

## model 字段一律 `{ "value": … }`

| 字段 | value 形态 |
|------|------------|
| `title` / `short_product_name` | 字符串 |
| `goods_category` | `{first_cid,…,category_leaf_id}` |
| `pic` / `main_image_three_to_four` / `white_background_pic` | `[{url}]`（来自 batchupload） |
| `description` | HTML 多张 `<img>` |
| `detail_prettify_uri` | 装修 token |
| `freight_id` | **字符串** |
| `category_properties` | `{ "属性ID": [{value_id,value_name,…}] }` |
| `spec_detail` | 业务规格 + `is_default` 默认规格 |
| `sku_detail` | `[{id, price, spec_detail_ids, stock_info, sku_status}]` |

## context 关键（新建）

- `token` / `n_token`：页面会话（getSchema 下发）
- `feature.session_publish_id`：`{shop_id}{毫秒}`
- `feature.min_sku_price`：如 `"100"`（分）
- `shop_id` / `category_id` / `biz_identity=xiaodian` / `version`

## 与影刀成功包的对齐（2026-12-14 本色刀纸 / 1000005946）

同一商品影刀能过审、API 版被判「审核不通过 / 数据异常」，逐字段 diff 后确认
**不是业务参数问题**，是提交包结构没对齐。已在 `doudian/publish` 修正：

### 1. `model` 必带的「表单默认值」（早期完全没发）

| 字段 | 影刀值 | 说明 |
|------|--------|------|
| `ai_spec_assistant` | `{task_results: null}` | 规格 AI 助手占位 |
| `field_appeals` | `{freight_appeal:{appealed:false}, title_appeal:{appealed:false, block_reason:""}}` | 运费/标题申诉 |
| `interest_free_activity` | `[]` | 免息活动列表 |
| `interest_free_activity_id` | `{activity_template_id: "IFA…"}` | 取 getSchema 默认值，拿不到就不发 |
| `interest_free_open` | `false` | 免息开关 |
| `published_warning_alerts` | `{}` | 预警提示 |
| `qualification` | `{}` | 资质（本类目不需要） |
| `support_c_preview` | `true` | 详情预览开关 |

### 2. `reduce_type` 用 `"2"`

影刀包是 `"2"`，旧实现硬编码 `"1"`（早期抓包残留）。现在优先取 getSchema
`model.reduce_type.value`，兜底 `"2"`。

### 3. 不再默认发 `market_price`

影刀包**没有** `market_price`：市场价由平台按类目规则推导，手填会进价格校验。
需要时 payload 传 `send_market_price: true` 才发。

### 4. `schema.context` 必须保留全量 `gray_components`

影刀：`schema.context.gray_components` 约 150 项（含 `detail_prettify_uri` /
`qualification` / `support_c_preview`…），**顶层 `context` 是精简版**。
我们早期为减体积把 `gray_components` 丢了，等于声明成“精简表单”，
审核侧按另一套规则判数据异常。现在：`schema.context` 全量，
顶层 `context` 由 `TOP_LEVEL_CONTEXT_KEYS` 裁剪。

### 5. 详情装修 `detail_prettify_uri`

影刀同时提交 `description`(HTML) 和 `detail_prettify_uri`（形如
`detail_prettify_<md5>_<rand>`）。优先级：payload 显式 > getSchema 默认值；
都没有就不发（不编造），由 `report["model_diff"]` 提示差异。

### 6. 类目属性：补「平台预填」+ 合并「属性模版」

- 飞书「上架属性」只覆盖业务属性；发布页打开时平台会预填重点属性
  （如 `375 手口专用` / `2915 棉柔亲肤` / `3199 无护翼`）。
  影刀是“照抄表单当前值”，所以这些属性也在包里。现在从 getSchema 的
  `model.category_properties.value` / `items[].value` 取预填，**只补空白位**。
- `上架属性` 有值时也会合并属性模版 record（旧实现“有就跳过”，模版里的
  固定属性被整块丢掉）。冲突以商品表/调用方为准。
- 命中的枚举项若属性本身 `diy_type=1`，仍带 `diy_type`（影刀 `材质 PE` =
  `{value_id:"0", value_name:"PE", diy_type:1}`）。少了它，后端会把
  `value_id=0` 当成“空选项”而不是“自定义值”。

> 2026-12-14 实测：这条路对本色刀纸**补不到** `375/1633/2915/3199`——
> 飞书属性模版 record 与「上架属性」字段完全一致，没有这 4 项。
> 所以它们只能来自 getSchema 预填；平台不预填时报告会 warn
> 「类目属性未提交: 手口专用、滋润度、肤感、护翼」。

### 7. 规格图与详情首图（2026-12-14 修正）

- `spec_values[].img_url` **始终**写（影刀包即如此）。旧实现把它和
  `include_sku_pic` 绑在一起，默认 `False` 时连 `img_url` 一起丢，
  提交包看起来「规格没有图」。
- `include_sku_pic` 现在只控制 `sku_detail.sku_pic`（部分类目 10013）。
- 详情首图兜底用**电脑主图首张**：影刀 `description` 第一张就是它；
  单独调 `publish_product`（不经 `prepare_product_assets`）时
  `详情首图_路径` 为空，旧实现会少一张。

### 8. 提交前自检

`pipeline._check_model_vs_yingdao` 把当前 model 顶层键与影刀基线
（`YINGDAO_MODEL_KEYS`）对比，差异写进 `report["model_diff"]` +
`warn`；`_check_property_coverage` 列出“schema 有定义但没提交”的属性名。
跑完看 `logs/doudian_publish/` 的报告即可定位还差哪项。

### 离线模拟对比（不提交也能看包）

`.tmp/sim_publish_compare.py` 会把网络层换成桩（FakeClient / 桩 upload /
桩 getSchema），跑**同一套 model 组装代码**，产出
`.tmp/sim/<场景>/publish_model_yingdao.json` 并与影刀包逐字段对比。
本色刀纸实测（2026-12-14）：

| 场景 | 与影刀包差异 |
|------|--------------|
| 平台预填了 4 个属性 | 仅缺 `detail_prettify_uri` |
| 平台不预填 | 缺 `detail_prettify_uri` + `375/1633/2915/3199` |

`detail_prettify_uri` 需要「装修详情」产物（`formatPrettifyForProduct`
一类接口），当前无抓包，**不猜路径**；拿不到就不发。


## 图片回填

`batchupload` → CDN URL → 写入上表 `pic` / `main_image_three_to_four` / `white_background_pic` / `description`。
