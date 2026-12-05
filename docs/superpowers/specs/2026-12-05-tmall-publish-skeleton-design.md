# 天猫上架一期骨架设计（登录 + 类目页 + Session）

日期：2026-12-05  
状态：已通过（用户确认「通过」）  
依据聊天确认：整体方案 A；验收「只导航类目页」；会话「同窗打开 + Session 落盘」；设计三节均 OK。

## 目标

1. 在已落地的千牛**短信登录**之上，按抖店分层补齐薄层 `tmall/publish/`。  
2. `apps/tmall_publish` 编排：登录（可选）→ 导出 Cookie Session → 同窗打开天猫发布**类目页** → 返回摘要。  
3. 为后续接口上架（类目级联 / 传图 / 提交）预留 Session 与页面入口，**本期不做提交**。

## 非目标

- 传图、getSchema / 提交上架、类目路径下钻到叶子  
- 调用 `categorySelectChildren` 做业务选类（探活文档已有，留给下期）  
- 蜂鸟换票；修改 `common/` 接码或其它公共 API 签名  
- 抄空 `doudian/publish` 全套 pipeline/product/sign 空壳  

## 背景

- 登录流程已可用：`tmall/browser` + MySQL `common.sms` + 可选 JFBYM 滑块；成功标准为 `QnworkbenchHome`。  
- `apps/tmall_publish` 一期目前**只登录**。  
- `tmall/docs/PUBLISH_PROBE.md`：发布域 `sell.publish.tmall.com`，类目页示例 `tmall/ai/category.htm`。  
- `tmall/client.py` + `tmall/session/import_cookies.py` 已支持 Session 落盘 / 加载。  
- 抖店参考：分层（browser 登录 / publish 编排 / apps 任务），非接口细节照搬。

## 登录流程（现状，本期复用）

```text
launch_tmall_page → ensure_login
  → 短信 Tab → 发码 →（可选滑块）→ MySQL 接码
  → 填 fm-smscode → 点 fm-submit 登录 → 等到工作台首页
```

不走蜂鸟；接码仅 MySQL。

## 模块划分

| 位置 | 职责 |
|------|------|
| `tmall/publish/__init__.py` | 导出本期公开入口 |
| `tmall/publish/category_page.py` | 默认类目页 URL；`open_category_page(page)` 导航并校验未掉登录 |
| `tmall/publish/session_sync.py` | 从当前页/CDP 导出 Cookie → `import_cookies` 写 `.tmall_session.json` |
| `apps/tmall_publish.py` | 任务编排与返回摘要 |
| `tmall/docs/` | 补充 publish 一期用法（短文或更新 PUBLISH_PROBE） |
| `tests/test_tmall_publish_*.py` | mock 导航 / Session / 任务返回 |

## 任务编排

1. `load_envs("tmall")`，解析 `shop_info` / `_task_login_phone`  
2. `launch_tmall_page(cdp_url=...)`（调度默认结束后关标签）  
3. `ensure_login`（`ensure_login is False` 则跳过）  
4. `export_session_from_page` → `tmall/.tmall_session.json`（domain/api_base 用发布域默认）  
5. `open_category_page`：默认  
   `https://sell.publish.tmall.com/tmall/ai/category.htm`  
   （`TMALL_CATEGORY_PAGE_URL` 可覆盖）  
6. 校验 URL 在 `sell.publish.tmall.com` 且不像登录页  
7. 返回摘要  

## 入参

| 字段 | 说明 |
|------|------|
| `shop_info` / `account_name` / `_worker_device_id` | 选登录手机号（现有逻辑） |
| `ensure_login` | 默认 true |
| `cdp_url` | 可选 |
| `open_category_page` | 默认 true |
| `export_session` | 默认 true |

本期不要求完整 `task_params`；可忽略透传。

## 返回

```json
{
  "ok": true,
  "shop": "店名",
  "login": { "ok": true, "already_logged_in": false },
  "session": { "ok": true, "path": "…/tmall/.tmall_session.json" },
  "category_page": { "ok": true, "url": "https://sell.publish.tmall.com/tmall/ai/category.htm" }
}
```

- Session 导出失败或缺登录 Cookie → 任务失败（`ok=false` + 可读错误）。  
- 类目页掉登录 / 导航失败 → 任务失败。  
- `ensure_login=false` 且未登录：类目页失败时提示需登录。

## 边界

- 不改 `common/` 公共签名；复用 `tmall.session.import_cookies`。  
- 仅 automation Chrome + CDP，不碰日常 Chrome 运行期目录。  
- 登录验证码限额等问题不在本期 publish 范围。  

## 单测

| 用例 | 期望 |
|------|------|
| 开类目页 | mock `goto` 目标 URL，`category_page.ok` |
| 导 Session | mock cookies → payload 含登录候选 Cookie |
| `ensure_login=false` | 不走短信登录 |
| 类目页掉登录 | `ok=false` |
| `_task_login_phone` | 现有用例保持绿 |

禁止真站 / 真 MySQL 作为 CI 门槛。

## 验收

1. 单测通过。  
2. 可选联调：登录 → 类目页打开 → `.tmall_session.json` 生成。  
3. 文档说明任务关标签 vs CLI 点测可保留标签。  

## 决策记录

- 结构：方案 A（薄 `tmall/publish/`）  
- 验收：只导航类目页，不调类目 API、不提交  
- 会话：同窗打开类目页 + Session 落盘（选项 3）  
- 导出 Session 失败则整任务失败  
