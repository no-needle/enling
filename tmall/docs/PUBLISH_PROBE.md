# 天猫 / 千牛发布页接口探活清单

更新方式：浏览器登录 → 打开发布页 → DevTools Network 过滤 XHR/Fetch → 填表。  
**勿把完整 Cookie 贴进仓库或聊天。**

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
| Session | `tmall/.tmall_session.json` | `TMALL_SESSION_FILE` |

发布页入口示例：`https://sell.publish.tmall.com/tmall/ai/category.htm`

## 候选接口

| 步骤（对齐抖店） | Method | URL / path | 鉴权备注 | 状态 |
|------------------|--------|------------|----------|------|
| 登录探活 | GET | `/` 或发布页 | Cookie（cookie2 / _tb_token_ / unb） | ⏳ |
| **类目选择（一级）** | GET | `/router/asyncOpt.htm?optType=categorySelectChildren&fromSmart=true` | Cookie；可选 `globalExtendInfo` | ✅ 已抓 |
| **类目子级** | GET | 同上 + **`catId=<父类目id>`** | Cookie | ✅ 已抓 |
| **进入发布表单页** | GET | `/tmall/publish.htm`（HTML 文档导航） | Cookie；`catId` + 预填 `kp` | ✅ 已抓 |
| 表单 schema / 异步组件 | | 进页后的 `asyncOpt` / XHR（待抓） | | ⏳ |
| 图片上传 | | | 是否需 `_m_h5_tk` | ⏳ |
| 运费模板 | | | | ⏳ |
| 保存草稿 | | | | ⏳ |
| 正式上架提交 | | | | ⏳ |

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

注意：该请求 **Content-Type 是 HTML**，不是 JSON API；真正的表单字段定义一般在进页后的 XHR 里下发。

### 待你补的下一包

停在 `publish.htm` 加载完成后，在 Network 里筛 **XHR/Fetch**（排除 aplus 埋点），把：

1. 下发表单/属性的请求（常见仍是 `/router/asyncOpt.htm`，看 `optType`）
2. 或 `mtop.` 相关接口  

的 **path + optType/参数名** 发过来（勿贴完整 Cookie）。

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
