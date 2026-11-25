# getSchema 抓包要点（2026-11-21）

## 请求

`POST /product/tproduct/getSchema` + `msToken` / `a_bogus`

```json
{
  "context": {
    "feature": {
      "session_publish_id": "{shop_id}{ms}",
      "is_publish_by_pic": "false",
      "image_smart_publish_info": "[\"https://...主图...\"]"
    },
    "operation_type": "select_normal,normal",
    "category_id": "1000005946",
    "ability": []
  },
  "model": {
    "pic": { "value": [{ "url": "..." }] },
    "title": { "value": "..." },
    "goods_category_appeal": { "value": false }
  }
}
```

响应头可能带 `x-ms-token`（应用来刷新后续请求的 msToken）。

## 响应用于提交

| 取用 | 位置 |
|------|------|
| `token` / `n_token` | `data.context` → 原样进 addWithSchema.context |
| `session_publish_id` | `data.context.feature` |
| 属性定义 | `data.model.category_properties.items` |
| 默认售后/发货等 | `data.model.*.value`（如 after_sale、delivery_delay_day） |
| 运费 | `freight_id` 必填，但 options 常靠 `refetchSchema?action=freight_template_options_load`；本包仍可用 previewDetail 回退 |

## 待产用品(1000005946) 必填属性（required=true）

| id | 标签 | ui |
|----|------|-----|
| 1687 | 品牌 | select |
| 2431 | 适用阶段 | multi_select（最多5） |
| 1880 | 产地 | select（可 diy） |
| 3127 | 材质 | multi_select（可 diy，最多10） |
| 2416 | 生产企业地址 | text |

其它大量「其他属性」多为非必填。

## 与上架关系

```text
batchupload → getSchema(类目+主图+标题)
  → 填 category_properties / 抄 context.token
  → addWithSchema
```
