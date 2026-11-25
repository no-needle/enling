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

## 图片回填

`batchupload` → CDN URL → 写入上表 `pic` / `main_image_three_to_four` / `white_background_pic` / `description`。
