# 天猫密码登录 + 上架优先密码 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 千牛兼容账号密码登录；`tmall_publish` 有密码走密码，无密码回退短信。

**Architecture:** 新 `password_login.py`；`ensure_login` 按 `password` 分支；上架传入 `account_name`+`password`+回退 `phone`。复用 iframe / 滑块 / 首页判定。

**Tech Stack:** Python 3、Playwright（mock 单测）、pytest、现有 `tmall.browser` / `apps.tmall_publish`。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-05-tmall-password-login-design.md`
- 密码框账号 = `account_name`；无密码回退短信；不改 `common/`
- 讲解型中文注释（`AGENTS.md`）；日志不打印密码
- 未获用户要求不 git commit

## File Map

| 文件 | 职责 |
|------|------|
| `tmall/browser/password_login.py` | `ensure_password_login` |
| `tmall/browser/auth.py` | 分支编排 |
| `apps/tmall_publish.py` | 传账号密码 |
| `tmall/cli.py` | `--account` / `--password` |
| `tmall/docs/LOGIN.md` / `PUBLISH.md` | 双路径说明 |
| `tests/test_tmall_password_login.py` | 密码路径 mock |
| `tests/test_tmall_publish_account.py` | 上架接线 |

---

### Task 1: `ensure_password_login`（TDD）

**Files:**
- Create: `tmall/browser/password_login.py`
- Create: `tests/test_tmall_password_login.py`
- Modify: 按需从 `phone_login` 复用 `_form` / `_wait_for` / `on_qianniu_homepage` / `_maybe_handle_slider` / `BrowserLoginError`

**Interfaces:**
- `ensure_password_login(page, *, account_name: str, password: str, timeout_sec: float = 120) -> dict`（`ok` / `already_logged_in` / 建议带 `method: "password"`）

- [ ] Step 1–4: 失败单测 → 实现切 Tab / 填 id+密码 / 点登录 / 等人机与首页

---

### Task 2: `auth.ensure_login` 分支

**Files:**
- Modify: `tmall/browser/auth.py`
- Modify: `tests/test_tmall_password_login.py`（或扩展现有 login 测）

**Interfaces:**
- `ensure_login(page, *, phone=None, account_name=None, password=None, timeout_sec=600, wait_sms_code=…)`

- [ ] 有 password → 密码路径；否则短信；都缺抛错；单测覆盖

---

### Task 3: `tmall_publish` + CLI + 文档

**Files:**
- Modify: `apps/tmall_publish.py`
- Modify: `tests/test_tmall_publish_account.py`
- Modify: `tmall/cli.py`、`LOGIN.md`、`PUBLISH.md`、`apps/jobs/tmall_publish.example.json`

- [ ] 选账号后传 account_name/password/phone；有密码不强制手机号；CLI/文档同步

---

## Execution

用 executing-plans 按 Task 顺序；**不要**自动 commit。
