# 天猫 / 千牛发布页接口探活清单

更新方式：浏览器登录 → 打开发布页 → DevTools Network 过滤 XHR/Fetch → 填表。  
**勿把完整 Cookie 贴进仓库或聊天。**

以下保留发布页抓包和探活记录。当前任务的正式提交、仓库草稿和 Worker 接入见 [天猫上架文档](PUBLISH.md)。

一期 CLI：

```bash
python -m tmall session import-cookie --cookie "cookie2=...; _tb_token_=...; unb=..." \
  --domain sell.publish.tmall.com --api-base https://sell.publish.tmall.com
# 或 --from-json cookies.json
python -m tmall session whoami
python -m tmall probe publish --url "https://sell.publish.tmall.com/router/asyncOpt.htm?optType=categorySelectChildren&fromSmart=true"
```

## 环境约定

| 项 | 默认 | 覆盖 |
|----|------|------|
| domain | `sell.publish.tmall.com` | `--domain` / `TMALL_DOMAIN` |
| api_base | `https://sell.publish.tmall.com` | `--api-base` / `TMALL_API_BASE` |
| Session | `runtime/tmall/.tmall_session.json` | `TMALL_SESSION_FILE` |

发布页入口示例：`https://sell.publish.tmall.com/tmall/ai/category.htm`  
登录、会话和发布任务的运行方式见 [天猫上架文档](PUBLISH.md)。

## 候选接口

| 步骤（对齐抖店） | Method | URL / path | 鉴权备注 | 状态 |
|------------------|--------|------------|----------|------|
| 登录探活 | GET | `/` 或发布页 | Cookie（cookie2 / _tb_token_ / unb） | ✅ |
| **类目选择（一级）** | GET | `/router/asyncOpt.htm?optType=categorySelectChildren&fromSmart=true` | Cookie；可选 `globalExtendInfo` | ✅ 已抓 |
| **类目子级** | GET | 同上 + **`catId=<父类目id>`** | Cookie | ✅ 已抓 |
| **进入发布表单页** | GET | `/tmall/publish.htm`（HTML 文档导航） | Cookie；`catId` + 预填 `kp` | ✅ 已抓 |
| **表单 schema** | — | 内嵌 `window.Json`（非单独 schema XHR） | Cookie；进页即下发 | ✅ 已抓 |
| **表单异步组件** | POST | `/tmall/asyncOpt.htm?optType=…`（form） | Cookie；勿与 `/router` 混淆 | ✅ 已抓 |
| **图片上传（主图直传）** | POST | `/tmall/uploadImage` | Cookie；multipart 字段 **`itemImage`**；可带 `_tb_token_` | ✅ 已抓 |
| **图片上传（素材流）** | POST | `https://stream-upload.taobao.com/api/upload.api` | Cookie；字段 `file`；禁 1×1 | ✅ 已抓 |
| **运费模板** | POST | `/tmall/asyncOpt.htm?optType=queryTemplateByIdNew` 等 | Cookie + form | ✅ 已抓 |
| **草稿列表** | GET | `/sell/draftList.json?catId=…` | Cookie | ✅ 已抓 |
| **草稿预检** | POST | `/tmall/partEdit/previewDraftSubmit.htm?partEditScene=previewDraft` | Cookie；常带 `bx-v`；form：`catId/global/globalExtendInfo/jsonBody` | ✅ |
| **保存草稿** | POST | `/tmall/submit.htm?submitType=draft` | Cookie；`jsonBody=formValues`；响应看 `models.*` | ✅ 字段+错误响应 |
| 正式上架提交 | POST | `/tmall/submit.htm` | Cookie + 百侠；字段见 `window.Json.request.submit` | ⏳ 勿实点；字段已见 |

## 类目接口（已确认）

- **Host**：`sell.publish.tmall.com`
- **Path**：`/router/asyncOpt.htm`
- **Query**：
  - `optType=categorySelectChildren`（级联拉子类目）
  - `fromSmart=true`
  - **`catId`**：父类目 id；**一级列表不传**，下钻时传当前选中节点的 `id`（例：`50016687`）
  - `globalExtendInfo`：JSON，如 `{"startTraceId":"<trace>"}`（链路追踪，可不作为业务主键）
- **Header**：`x-requested-with: XMLHttpRequest`；`referer` 指向类目页
- **响应**：
  - `success: true`
  - `data.uiType` / `data.name` = `categorySelect`
  - `data.catCascadeUrl` = 子级同路径模板
  - `data.dataSource[]`：
    - `id` / `name` / `path` / `idpath`
    - `leaf`：是否叶子
    - `isAuthorized`：店铺是否有发布权限
    - `spell`：拼音检索
    - `tips`：可选提示

对齐抖店：`resolve_category_by_names` → 天猫递归（**同一 optType**）：

```text
不传 catId          → 一级列表
catId=<一级id>      → 二级列表（点击一级触发）
catId=<二级id>      → 三级列表（点击二级触发，例 124634003）
…
响应项 leaf=true    → 叶子类目 id（发布用）
```

埋点里会出现 `cat_id` / `isLeaf=true`（如 aplus CLK），那是统计不是业务 API。

## 进入发布表单（已确认）

选叶子类目并确认后，浏览器 **navigate** 到：

```text
GET https://sell.publish.tmall.com/tmall/publish.htm
```

| Query | 含义 |
|-------|------|
| `catId` | 叶子类目 id（例 `50012363`） |
| `fromAICategory` / `fromAIPublish` | AI 类目/发布入口标记（布尔） |
| `newRouter` | 新路由开关（例 `1`） |
| `gpfRenderTrace` | 渲染链路 trace |
| `paramCacheId` | 服务端参数缓存 id（`merge_router_cache_…`） |
| `kp` | JSON 预填属性；键为 `p-<属性id>` |

`kp` 示例（解码后）：

```json
{
  "p-20000": {"value": -129665155, "text": "哇爱"},
  "p-13021751": "fafdsfadsfafdsf"
}
```

- `p-20000`：品牌类（value + text）
- 其它 `p-*`：普通属性字符串或对象

注意：该请求 **Content-Type 是 HTML**，不是 JSON API。叶子类目的**整包表单 schema 已 SSR 进 HTML**（见下节），进页后只会再打少量异步接口（运费模板等）。

## 表单 schema（已确认）

来源：`GET /tmall/publish.htm` → HTML 内 `window.Json`（约数十万字符），**不是**单独的 schema XHR。

| 节点 | 含义 |
|------|------|
| `models.__fields__` | 字段名清单（主图/标题/属性/SKU/运费/详情等） |
| `models.keyProp` / `bindProp` / `itemProp` | 关键属性 / 绑定属性 / 商品属性 `dataSource[]` |
| `models.formValues` | 当前表单值（草稿/预填） |
| `components.*.uploadConfig` | 各图位上传配置 |
| `request.*.action` | 提交/草稿/校验相对路径 |

本类目（`catId=121414004`，本色刀纸）抽样：

- `keyProp`：品牌 `p-20000`（combobox，必填；`async.childrenUrl=asyncOpt.htm?optType=keyProp&catId=…`）
- `bindProp`：约 7 项（表层/规格/护翼/尺码/货号等）
- `itemProp`：约 32 项（产品类型必填等）
- 必填图位：`mainImagesGroup.images`（1:1 主图，最多 5）、`guideImageGroup.whiteBgImage`（透明素材图）等

进页后自动 XHR（form POST，**不是** `/router`）：

| Method | Path | optType | 作用 |
|--------|------|---------|------|
| POST | `/tmall/asyncOpt.htm` | `queryTemplateByIdNew` | 运费模板详情 |
| POST | `/tmall/asyncOpt.htm` | `querySFExpressEnable` | 顺丰模板开关 |
| POST | `/tmall/asyncQuery.htm` | `querySaleLimitTemplate` | 区域限售 |
| GET | `/sell/draftList.json` | — | 草稿列表 |

异步 body（`application/x-www-form-urlencoded`）：

```text
catId=<叶子类目>
itemId=<草稿/占位宝贝 id>
jsonBody=<业务 JSON，可 '{}' >
globalExtendInfo={"startTraceId":"…","skuDecoupling":"true","fromAIPublish":"true","id":"<itemId>","noIcmp":"true"}
```

`optType=keyProp` 同源 POST 成功时，响应常为 **`{icmp, noIcmp}`**（组件局部刷新），不一定带顶层 `success`。

HTML / 组件里出现过的其它 `optType`（按需触发，非进页必打）：`itemProp` / `bindProp` / `selectProp` / `aiPublishImageAsyncOpt` / `yinheWhiteBgImage*` / `refreshDeliveryTemplates` / `skuAiBatchImportAsyncRender` / `CHECK` 等。完整列表见 `logs/tmall_publish_html_schema.json`。

提交相关（相对路径，挂在 `/tmall/` 下，body 尚未实抓）：

| action | 用途 |
|--------|------|
| `submit.htm` | 正式提交 |
| `submit.htm?submitType=draft` | 存草稿 |
| `draftSubmit.htm` | Excel 草稿 |
| `asyncOpt.htm?optType=CHECK` | 标题等风控校验 |

## 图片上传（已确认）

### 1) 主图直传 `/tmall/uploadImage`

- **Host**：`sell.publish.tmall.com`
- **Method / Path**：`POST /tmall/uploadImage`（建议 query 带 `_tb_token_`）
- **Content-Type**：`multipart/form-data`
- **文件字段名**：**`itemImage`**（前端 Fusion/本地上传默认 `name:"itemImage"`；用 `file` 会报「上传图片不能为空」）
- **可选**：form 里再带 `_tb_token_`
- **成功响应**（探活 200×200 PNG）：

```json
{
  "imgURL": "//img.alicdn.com/imgextra/…",
  "fileName": "probe200.png",
  "code": "0",
  "size": 475
}
```

`code === "0"` 视为成功；把 `imgURL` 补成 `https:` 即可写入表单图位。

组件配置对齐：`uploadConfig.picUploadApi = "/tmall/uploadImage"`，`mediaLocalUpload: true`，主图 `aspectRatio: "1:1"`，`maxItems: 5`。

### 2) 素材流 `stream-upload.taobao.com`

SKU AI 批量等配置的 `uploadAsync`：

```text
POST https://stream-upload.taobao.com/api/upload.api
  ?_input_charset=utf-8&appkey=tu&autoCompress=false&compress=false
  &folderId=0&picCompress=true&watermark=false
```

- 文件字段：**`file`**
- 禁止 1×1（`NOT_ALLOW_UPLOAD_1x1_IMAGE`）
- 成功时 `success: true`，`object.url` / `object.fileId` / `object.pix`

### 3) 详情描述（xiangqing）

- token：`https://xiangqing.wangpu.taobao.com/GetToken.do`
- 媒体：`https://sell.xiangqing.taobao.com/img/media_upload.htm`
- 提交：`https://xiangqing.wangpu.taobao.com/template/ajax/commit_item_description.do`

## 草稿 / 提交（已确认字段与错误响应）

来源：`window.Json.request` + 发布页实点「草稿保存」（CDP 监听）。

### 调用链（点草稿）

```text
1) POST /tmall/partEdit/previewDraftSubmit.htm?partEditScene=previewDraft
2) POST /tmall/draftSubmit.htm          （Excel/部分草稿通道，易报参数不能为空）
3) POST /tmall/submit.htm?submitType=draft   （主草稿通道）
```

预览接口常先打一枪；正式存草稿以 **`submit.htm?submitType=draft`** 为准。  
页外裸 `requests` / 无百侠的 `fetch` 易落到 `taobao-error` HTML；**页内点击或同源 XHR** 才能拿到 JSON。

### 草稿预检 `previewDraftSubmit.htm`

| 项 | 值 |
|----|-----|
| Method / URL | `POST /tmall/partEdit/previewDraftSubmit.htm?partEditScene=previewDraft` |
| Content-Type | `application/x-www-form-urlencoded` |
| 表单字段 | `catId` / `global`（icmp_global JSON）/ `globalExtendInfo` / `jsonBody`（≈ formValues） |
| Header | 成功链路常见 `bx-v: 2.5.37` |
| 成功响应 | `{"models":{"globalMessage":{"type":"success","data":{"previewData":"…"}}}}` |

### 主草稿 `submit.htm?submitType=draft`

与 `window.Json.request.draftSubmit` 对齐的字段：

| 字段 | 来源 |
|------|------|
| `catId` | `global.catId` |
| `itemId` | `global.id` |
| `tmSpuPublishType` | `global.tmSpuPublishType`（可空） |
| `k` | `global.k` |
| `submitUrlDataKey` | `global.scUrlDataComp` |
| `roleType` | `global.roleType` |
| `globalScmExtendInfo` | `global.scmExtendInfo` |
| `jsonBody` | **整包 `formValues` JSON** |
| `dbDraftId` | `global.dbDraftId` |

实抓还见到附加 **`globalExtendInfo`**（与 asyncOpt 同形：`startTraceId` / `skuDecoupling` / `fromAIPublish` / `id` / `noIcmp`）。

**错误响应形态**（校验失败，未落草稿）：

```json
{
  "models": {
    "globalMessage": {"type": "error"},
    "formError": {
      "title": {
        "message": [
          {"type": "error", "code": "CHK_BASIC_REQUIRED", "msg": "商品标题为必填项，不能为空"}
        ]
      }
    }
  }
}
```

注意：顶层往往 **没有** `success` 字段，看 `models.globalMessage.type` + `models.formError`。

实抓异常：`jsonBody.title` 已是非空字符串时，服务端仍可能回 `CHK_BASIC_REQUIRED`（标题为空）。疑似还依赖服务端草稿态 / 字段包装 / 其它必填未齐时的误报，**成功落草稿响应仍待补**。

前端点草稿前还会写 `formError`（未过客户端校验则可能根本不发 `submit.htm`），本类目见过：

- `mainImagesGroup`：`FE_ERROR_SIMPLY_MATERIAL_IMAGES_GROUP_REQUIRED`（1:1主图）
- `keyProp.p-20000`：品牌必填
- `bindProp.p-1951808`：是否有护翼
- `itemProp.p-576146739` / `p-576148035`：产品类型 / 适用场景
- 一口价：`一口价必须大于0`

写入运行时请走 `engine.updateModels({formValues})` + 组件 `setProps({value})`（仅改 `window.Json` 不够）。

### 正式提交 `submit.htm`

`window.Json.request.submit.fields`：

```text
isLightCombine / isSetsCombine / combineToNormal / tmSpuPublishType /
isUnBondedGift / spu_qf_param / catId / itemId / submitUrlDataKey /
roleType / globalScmExtendInfo / globalBizExtendInfo / jsonBody(=formValues)
```

**一期不要实点正式上架**；空包软探会被百侠或校验拦住。成功响应形态待补。

### 旁路

| Path | 说明 |
|------|------|
| `POST /tmall/draftSubmit.htm` | Excel 草稿；缺参时 `PUB_REQUEST_PARAM_INVALID` / 「参数不能为空」 |
| `POST /sell/batch/image/detail` | 主图 URL 批量详情（`urls` + `globalExtendInfo`） |

### 正式提交成功包（已补，2026-12-05）

路径：`POST /tmall/submit.htm`（**无** `submitType=draft`；`shelfTime.type=0` 立即上架）。

成功响应：

```json
{
  "models": {
    "globalMessage": {
      "type": "success",
      "successUrl": "success.htm?isSuccess=true&primaryId=1106818912654&isEdit=false&auctionStatus=0&sellerId=1860852603"
    }
  }
}
```

关键 `jsonBody` 形态（纯接口必须对齐）：

| 字段 | 形态 |
|------|------|
| `title` | `{"title":["…"]}`（勿传纯字符串） |
| `shopping_title` | `{"title":["…"]}`，约 10–15 汉字 |
| `descRepublicOfSell.descPageCommitParam` | `opt=2` + `detailParam` + `templateContent`（图文模块） |
| `jsonBody` 整体 | **global ∪ formValues**（含 `icmp_global`） |
| 表单附加键 | `isLightCombine` 等可为字面 `null`；`catId` / `itemId` / `globalExtendInfo` |

仓库草稿验收改：`submitType=draft` + `shelfTime.type=2`，组包仍用上表形态。

### AI 选类确认（已补）

`POST /tmall/ai/submit.htm`，body：`jsonBody={categorySelect,selectProp}` + `globalExtendInfo`。  
成功：`{"success":true,"link":"//sell.publish.tmall.com/tmall/publish.htm?...&kp=...&paramCacheId=..."}`。

### 仓库草稿成功包（已补，2026-12-05）

路径：`POST /tmall/submit.htm?submitType=draft`，`shelfTime.type=2`。

成功响应示例：

```json
{
  "models": {
    "globalMessage": {
      "type": "success",
      "successUrl": "success.htm?isSuccess=true&primaryId=1103648895600&isEdit=false&auctionStatus=-5&sellerId=1860852603"
    }
  }
}
```

`auctionStatus=-5` 为仓库/草稿态（对照正式上架成功包常为 `0`）。  
另需：`guideImageGroup.whiteBgImage` 像素 **800×800**（否则 `CHK_IMAGE_MUST_WIDTH_OR_LEGTH`）。

### 待补下一包

1. 正式上架与仓库草稿的字段差分清单（SKU / 3:4 图等按类目）  
2. x5sec 偶发挤爆时的重试 / Cookie 刷新策略

## 抓包记录模板

```text
时间：
发布页 URL：
请求：method / path + 关键 query 名（勿贴完整 Cookie）
响应：success / 关键字段名
结论：
```

## 明确不做（一期）

正式上架编排、开放平台、飞书商品对接。
