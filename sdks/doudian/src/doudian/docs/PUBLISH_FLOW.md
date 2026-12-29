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

1. ✅ 完整流水线已复刻：`applications.doudian_publish.src.pipeline.publish_product`
   （影刀 module4 薄封装调用；传图 ≤10 自动分批；getSchema/提交走 `browser_sign`）
2. （可选）实现 `refetchSchema?action=freight_template_options_load` 拉运费下拉
3. （可选）按 `category_properties.items` 做通用属性填表 UI/脚本

## 按店手动降级、查询和恢复 API 优先

### 管理页面

先在 **应用管理 → 添加应用或编辑 → 应用降级** 开启并保存。该开关独立于应用是否启用。已有抖店应用未设置开关时延续开启状态，新建应用默认关闭。关闭时停用手动和自动降级，保留已选店铺，再次开启后恢复原配置。拼多多、天猫仅提供配置入口，暂不改变实际提交方式。

打开 **应用管理 → 抖店上架（`doudian_publish`）→ 店铺降级**。可以搜索抖音店名、按模式筛选，单行操作或勾选多家后确认。混选时只修改需要切换的店铺。页面显示自动或手动原因和降级时间，空闲时每 15 秒刷新，也可以手动刷新。查看需 `app:read` 和 `shop:read`，修改还需 `app:write`。

升级时先更新网关、管理前端，再更新所有 Worker。使用原有 恩零 网关数据库的 `hub_settings`，生产用 MySQL，测试用 SQLite，无需新建表。配置 `TASKHUB_BASE_URL` 后，CLI 和 Worker 共用网关状态，使用根目录 `.env` 的 `TASKHUB_TOKEN`。请先在账号管理登记抖音店铺。旧版本机标记不会自动导入网关，需要保留的降级店铺请在页面重新选择。网关异常或无法匹配店铺时停止提交，不能用本地旧值替代。

### 命令行

在执行上架的 Worker 仓库根目录按需选择一条命令。店名使用任务中的完整店名。

```powershell
# 手动降级，该店后续任务直接使用网页提交
python -m doudian publish-mode downgrade --shop "示例店铺"
# 查询当前渠道
python -m doudian publish-mode status --shop "示例店铺"
# 解除降级，恢复 API 优先
python -m doudian publish-mode reset --shop "示例店铺"
```

- 三条命令均不登录抖店、不提交商品、不删除商品回执。手动降级与自动降级共用同一标记，重复执行安全。切换影响同一网关下该店的后续任务，已选定渠道的任务继续按原方式执行。
- 只有未配置网关的单机运行才使用 `.cache/doudian-browser-mode/`，此时命令只影响本机，管理页面无法管理离线设备。
- 调度上架任务仅在最终创建接口返回 HTTP 200、业务码 10013、明确通道拒绝且没有创建结果时，切换当前任务到官方网页。同店后续任务复用素材上传、运费、类目与规格准备，跳过 API 创建商品。预演不切换渠道。解除后若再次发生同样的明确拒绝，会重新降级。
- 验证、禁止发布、接口结果不明、素材校验失败或无法确认店铺时不自动重提。缺少飞书记录、禁用回写或没有可用防重机制时停止网页提交。网页不能核对规格、尺码、运费模板或图片时，核实页面提示后再处理。
- 沿用根目录 `.env` 中的 `MYSQL_*`、`FEISHU_*` 和 `config/doudian/.env` 中的抖店配置。所有执行设备使用同一个 MySQL 实例和同一张飞书表。网页提交前通过 `common.db.MysqlClient` 获取 MySQL 命名锁，检查并写入飞书待核验备注，无须新增表。未获锁时不会点击发布。

### 网页提交结果未知

先停止该记录的任务和重试，确认原任务已退出。在原店铺商品列表和审核列表核实结果。只在原设备上操作，以下两条命令按实际结果二选一，替换店名、飞书记录 ID 和商品 ID。无法确定时保留占位。

已找到商品时登记其编号，然后重跑原任务进行核验。

```powershell
python -m doudian publish-receipt --shop "示例店铺" --record-id "recExample" --product-id "123456"
```

仅在确定平台未创建商品后允许重新提交。误用可能重复上架。

```powershell
python -m doudian publish-receipt --shop "示例店铺" --record-id "recExample" --confirm-not-created
```

两种操作都要求本机未知回执和飞书网页待核验备注同时匹配，不会解除降级或自行发布商品。保持原任务的普通重试参数，不启用强制重发。
