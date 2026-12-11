# 抖店商品上架链路（探查结论）

更新依据：发布页 `ffa/g/create` 脚本 + 本店 Session 实探。

下文保留影刀抓包对照。当前设备任务入口、素材顺序和试跑开关见 [抖店运行说明](README.md)。

## 总览

```text
影刀: Cookie + 当次 msToken/a_bogus(/csrf)
  │
  ├─1. resolve_category_by_names(一级,二级,三级)     ✅ 已通（多数无需 a_bogus）
  ├─2. getCategoryDetail(category_leaf_ids)          ✅ 已通
  ├─3. make_publish_id(shop_id)                      ✅ 本地生成
  ├─4. resolve_freight_id()                          ✅ 已通（见下）
  │     本域无独立 freightTemplate/list（404）
  │     → list 商品 → previewDetail → freight_id/name
  ├─5. 上传图片 → CDN URL                              ✅ 抓包已通
  │     POST /product/img/batchupload  (_bid=ffa_goods)
  │     multipart: image[0]=binary, extra={"request_source":"pc"}
  │     响应 data: ["https://p3-aio..."]  ← 上传通道相同
  │     回填字段不同（前端表单决定，不是 URL 参数区分）：
  │       pic                        → 主图（常见 1:1）
  │       main_image_three_to_four   → 主图 3:4
  │       white_background_pic       → 白底图
  │       description / prettify     → 详情图
  │     （需 msToken/a_bogus）
  ├─6. submitPredictTask(files=[{type,url}], publish_id, scene=5)  ⚠️ 需风控
  ├─7. getSchema  POST /product/tproduct/getSchema     ✅ 抓包已通（需风控）
  │     请求：category_id + session_publish_id + pic/title
  │     响应：context.token/n_token + category_properties.items
  │     见 getschema_notes.md；可用 list_category_property_defs()
  ├─8. build_publish_model(...)                       ✅ 骨架（字段包 {value}）
  │     属性按 getSchema 必填项填；运费仍可 previewDetail 回退
  └─9. 提交（需风控）                                 ✅ 新建/编辑均已抓通
        新建 → addWithSchema → data.product_id
        编辑 → editWithSchema → data.audit_pass
        对照见 schema_submit_example.md
```

## 接口可达性（当前 Session）

| 接口 | 无 a_bogus | 有 a_bogus（影刀） |
|------|------------|-------------------|
| `categoryOptionsN` / `searchCategoryN` | 可用 | — |
| `getCategoryDetail` | 可用 | — |
| `getAvailableComponent` | 可用 | — |
| `tradeOptionsN` | 可用 | — |
| `canCreateGood` | 可用（`can_create:1`） | — |
| `list`（商品列表） | 可用 | — |
| `previewDetail` | 可用（含 `freight_id`） | — |
| `/common/index/index` → `__token` | 可用 | — |
| `/product/img/batchupload` | 需风控 | ✅ 发布页传图 |
| `getSchema` / `addWithSchema` / `editWithSchema` | 无签名常空包 | ✅ 需影刀签名 |
| `submitPredictTask` | 常空包 | 可选；需风控 |
| `/shopuser/material/*` | 易 `602143009` / 无权限 | 备选；优先 batchupload |
| `*/freightTemplate/list`（本域猜测路径） | 全 404 | 开放平台另议 |

可忽略：`publishClickStat`、`mon.zijieapi.com` 监控。  
上架流水线会主动打：`getBadWordHint`（标题/图片敏感词）与 `submitPredictTask`（每张上传后）。

## 运费模板怎么拿

发布页 JS **没有**可探测到的 `freightTemplate` HTTP 路径；本域多路径探活均为 404。

实探可用回退：

```bash
python -m doudian product freight --with-name
# → {"freight_id": 471868194, "freight_name": "抖音运费模板【…】", ...}
```

实现：`ProductPublisher.resolve_freight_id()` →
`list` 首条 → `previewDetail` → `data.freight_id`。

也可 `--freight-id` / `--product-id` 显式指定。

## schema.model 关键字段（前端 zod + previewDetail）

| 字段 | 含义 | 单位注意 |
|------|------|----------|
| `goods_category` | `{first_cid,second_cid,third_cid,fourth_cid, *_cname, category_leaf_id}` | — |
| `title` | 标题 | — |
| `pic` | `[{url}]` | CDN URL |
| `category_properties` | 类目属性 | **待 getSchema** |
| `spec_detail` / `sku_detail` | 规格与 SKU | 表单价常用元字符串 |
| `market_price` | 市场价 | previewDetail 为**分**整数 |
| `freight_id` | 运费模板 | 整数 ID |
| `description` | 详情 | — |

提交时前端把表单变成 `{ model: getFormToModel(), context }`，再包进 `schema` 调 `addWithSchema?check_status=`。

本地拼骨架（不提交）：

```bash
python -m doudian product build-model \
  --level1 服装 --level2 女装 --level3 连衣裙 \
  --title "示例连衣裙" \
  --pic-url "https://p3-aio.ecombdimg.com/obj/..." \
  --price 99.00 --stock 10
```

## 本包下一步

1. ✅ 完整流水线已复刻：`doudian.publish.pipeline.publish_product`
   （影刀 module4 薄封装调用；传图 ≤10 自动分批；getSchema/提交走 `browser_sign`）
2. （可选）实现 `refetchSchema?action=freight_template_options_load` 拉运费下拉
3. （可选）按 `category_properties.items` 做通用属性填表 UI/脚本
