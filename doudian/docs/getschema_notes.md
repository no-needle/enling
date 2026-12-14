# getSchema 抓包要点（2026-11-21 / 复核 2026-12-14）

> 2026-12-14 用真机包（本色刀纸 / 待产用品 `1000005946`）逐字段复核过一遍，
> 结论：请求体已与前端完全一致（含 `appid` 必须是 **JSON 数字**）。
> 离线复现脚本：`.tmp/diff_getschema_body.py`。

## 请求

`POST /product/tproduct/getSchema` + `msToken` / `a_bogus`（都在 query，body 里没有）

```json
{
  "context": {
    "feature": {
      "session_publish_id": "{shop_id}{ms}{2位随机}",
      "is_publish_by_pic": "false",
      "image_smart_publish_info": "[\"https://...首张主图...\"]"
    },
    "operation_type": "select_normal,normal",
    "category_id": "1000005946",
    "ability": []
  },
  "model": {
    "pic": { "value": [{ "url": "..." }] },
    "title": { "value": "..." },
    "goods_category_appeal": { "value": false }
  },
  "appid": 1,
  "__token": "610970b3c3000b9c4ed9b5325e656b50",
  "_bid": "ffa_goods",
  "_lid": "351748832975"
}
```

### 三个容易踩的点

| 点 | 真机行为 | 说明 |
|----|----------|------|
| `appid` 类型 | **数字** `1` | query 里是文本、body 里是 JSON 数字；我们的 client 拼 query 时会 `str()`，塞 body 前必须还原成 int（`ProductPublisher._common_body_fields`） |
| `image_smart_publish_info` | **字符串**（内容是 JSON 数组文本） | 不是真的数组；且只放**首张主图**，不是全部主图 |
| `session_publish_id` | `{shop_id}{13位ms}{2位随机}`，共 24 位 | 前端开页时生成一次、整场复用；我们 `make_publish_id` 目前只有 `{shop_id}{ms}`（22 位），后端不校验长度，属可选对齐项 |
| body 里的 `_lid` | 与 query 里的 `_lid` **不同** | 前端每次都新生成；不必也不应强行让两者相等 |

响应头可能带 `x-ms-token`（应用来刷新后续请求的 msToken）。

### 签名不可跨接口复用

`a_bogus` 绑定「当次 path + query + body」。实测：

- 拿 `addWithSchema` 的签名去打 `getSchema` → `http 200` 但 **body 长度 0**（空包）
- 拿 `/ffa/g/create`（`check_version`，`_bid=fxg_admin`）的签名打 `getSchema` → 同样空包
- 同一份 Cookie 的 `sessionid` 复制到第二个浏览器 → 主浏览器会话可能被挤下线

结论：要真机跑 `getSchema`，只能在**已登录的发布页**里让页面 SDK 现签
（仓库里是 `doudian.publish.sign.get_schema_via_browser`）。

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
|----|------|----|
| 1687 | 品牌 | select |
| 2431 | 适用阶段 | multi_select（最多5） |
| 1880 | 产地 | select（可 diy） |
| 3127 | 材质 | multi_select（可 diy，最多10） |
| 2416 | 生产企业地址 | text |

其它大量「其他属性」多为非必填。

## 与上架关系

```text
batchupload → getSchema(类目+首张主图+标题)
  → 填 category_properties / 抄 context.token
  → addWithSchema
```
