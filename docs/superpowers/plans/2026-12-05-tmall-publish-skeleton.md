# 天猫上架一期骨架（类目页 + Session）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在已有千牛短信登录上，落地薄层 `tmall/publish/`：导出 Session、同窗打开类目页，并扩展 `tmall_publish` 任务返回摘要。

**Architecture:** 对齐抖店分层但不抄空 pipeline。`session_sync` 复用 `tmall.session.import_cookies`；`category_page` 只做 Playwright 导航与掉登录校验；`apps/tmall_publish` 编排 login → export → open。

**Tech Stack:** Python 3、Playwright（mock 单测）、pytest、现有 `tmall.browser` / `tmall.client` / `tmall.session`。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-05-tmall-publish-skeleton-design.md`
- 不做传图 / 提交 / 类目 API 业务下钻
- 不改 `common/` 公共签名
- Session 导出失败或缺登录 Cookie → 任务失败
- 运行期：统一 automation Chrome + CDP
- 业务代码讲解型中文注释（`AGENTS.md`）
- 禁止提交真实 Cookie / token；只测 mock
- 未获用户要求不 git commit

## File Map

| 文件 | 职责 |
|------|------|
| `tmall/publish/__init__.py` | 导出公开入口 |
| `tmall/publish/category_page.py` | 类目页 URL + `open_category_page` |
| `tmall/publish/session_sync.py` | 页/CDP → `.tmall_session.json` |
| `apps/tmall_publish.py` | 编排与返回 |
| `tmall/.env.example` | `TMALL_CATEGORY_PAGE_URL` |
| `tmall/docs/PUBLISH.md` 或补 `PUBLISH_PROBE.md` | 一期用法 |
| `tests/test_tmall_publish_category.py` | 开页 / 掉登录 |
| `tests/test_tmall_publish_session.py` | Session 导出 |
| `tests/test_tmall_publish_account.py` | 扩展 run 编排 mock（或新文件） |

---

### Task 1: `open_category_page`（TDD）

**Files:**
- Create: `tmall/publish/__init__.py`
- Create: `tmall/publish/category_page.py`
- Create: `tests/test_tmall_publish_category.py`

**Interfaces:**
- Produces: `DEFAULT_CATEGORY_PAGE_URL: str`；`open_category_page(page, *, url: str | None = None) -> dict`（含 `ok` / `url`；失败抛 `PublishError` 或返回 ok=false——实现选抛 `PublishError` 与任务层统一）
- Consumes: Playwright-like `page.goto` / `page.url`

- [ ] **Step 1: 写失败单测**（goto 被调用；登录 URL 判定失败）

- [ ] **Step 2: 跑测确认失败**

Run: `pytest tests/test_tmall_publish_category.py -q --tb=short`

- [ ] **Step 3: 最小实现**

默认 URL：`https://sell.publish.tmall.com/tmall/ai/category.htm`；`TMALL_CATEGORY_PAGE_URL` 覆盖。导航后若 host 非 publish 域或 URL 像登录 → 抛错。

- [ ] **Step 4: 跑测通过**

---

### Task 2: `export_session_from_page`（TDD）

**Files:**
- Create: `tmall/publish/session_sync.py`
- Create: `tests/test_tmall_publish_session.py`
- Modify: `tmall/publish/__init__.py`

**Interfaces:**
- Produces: `export_session_from_page(page, *, cdp_url=None, session_path=None) -> dict`（`ok` / `path`）
- Consumes: `context.cookies()` 或 `import_browser_session` / `cookies_to_session_payload` + `write_session_payload`

优先：从 `page.context.cookies()` 取列表 → `cookies_to_session_payload`（发布 domain/api_base）→ `write_session_payload`。无足够登录 Cookie 则抛 `PublishError` / `SessionImportError` 转业务错误。

- [ ] **Step 1–4: TDD 同上**

---

### Task 3: 扩展 `apps/tmall_publish.run`

**Files:**
- Modify: `apps/tmall_publish.py`
- Modify: `tests/test_tmall_publish_account.py`（或 `tests/test_tmall_publish_run.py`）

**Interfaces:**
- 入参：`ensure_login` / `open_category_page` / `export_session` / `cdp_url`
- 返回：规格中的 `ok` + `login` + `session` + `category_page`

编排：login → export → open；任一步失败 → `ok=false` 或抛 `AutoPublishError`（与现有抖店任务风格一致，优先抛可读错误）。

- [ ] **Step 1–4: TDD mock launch_tmall_page / ensure_login / export / open**

---

### Task 4: 文档与 `.env.example`

**Files:**
- Modify: `tmall/.env.example`
- Create or Modify: `tmall/docs/PUBLISH.md`（短）并链到 LOGIN / PUBLISH_PROBE

- [ ] **Step 1: 写清一期用法与非目标**
- [ ] **Step 2: 跑全量相关单测**

Run: `pytest tests/test_tmall_publish*.py tests/test_tmall_phone_login.py -q`

---

## Execution

实现时用 executing-plans / 本会话按 Task 顺序 TDD；**不要**自动 commit，除非用户要求。
