# 抖店登录短信双通道 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 抖店手机登录短信支持 `DOUDIAN_SMS_PROVIDER=mysql|fnyunhao`（默认 mysql）；蜂鸟路径先 `ensure_token`，再取点击发送后最早一条短信抽码。

**Architecture:** 业务侧 `doudian/browser/sms_code.py` 增加 provider 解析与「点击后最早一行」`fetch_row`；`phone_login.ensure_phone_sms_login` 记 `sent_at` 并分支调用 `common.sms` / `common.fnyunhao`。不改 `common/` 公共签名。

**Tech Stack:** Python、pytest、现有 `common.sms` / `common.fnyunhao`

## Global Constraints

- 默认 provider = `mysql`；未知值降级 mysql + warning  
- 不修改 `common.sms` / `common.fnyunhao` 公共 API  
- 讲解型中文注释（AGENTS.md）  
- 凭据不进仓库  

---

## File Structure

| 文件 | 职责 |
|------|------|
| `doudian/browser/sms_code.py` | `resolve_sms_provider`、`pick_earliest_sms_after`、`fetch_fnyunhao_row_after`、`wait_login_sms_code` |
| `doudian/browser/phone_login.py` | 记 `sent_at`、传 `sms_provider`、摘要字段 |
| `doudian/.env.example` | 注释 `DOUDIAN_SMS_PROVIDER` |
| `doudian/docs/LOGIN_YINGDAO.md` | 双通道说明 |
| `tests/test_doudian_sms_code.py` | provider / 筛选单测 |
| `tests/test_doudian_phone_login.py` | 登录分支接码 mock |

---

### Task 1: sms_code 业务辅助 + 单测

**Files:**
- Modify: `doudian/browser/sms_code.py`
- Modify: `tests/test_doudian_sms_code.py`
- Modify: `doudian/.env.example`

**Interfaces:**
- Produces:
  - `resolve_sms_provider(raw: str | None = None) -> str` → `"mysql"` | `"fnyunhao"`
  - `pick_earliest_sms_after(rows, sent_at: datetime) -> dict | None`
  - `fetch_fnyunhao_row_after(mobile, sent_at, *, client=None) -> dict | None`
  - `wait_login_sms_code(mobile, *, provider=None, sent_at=None, ...) -> str`

- [x] **Step 1: 写失败单测（provider + 最早行）**
- [x] **Step 2: 实现 sms_code 辅助并导出**
- [x] **Step 3: `pytest tests/test_doudian_sms_code.py -v` 通过**
- [x] **Step 4: 更新 `.env.example`**

### Task 2: phone_login 接线

**Files:**
- Modify: `doudian/browser/phone_login.py`
- Modify: `tests/test_doudian_phone_login.py`
- Modify: `doudian/docs/LOGIN_YINGDAO.md`

**Interfaces:**
- Consumes: Task 1 的 `resolve_sms_provider` / `wait_login_sms_code`
- Produces: `ensure_phone_sms_login(..., sms_provider: str | None = None)`，summary 含 `sms_provider`

- [x] **Step 1: 单测 mock 两通道**
- [x] **Step 2: phone_login 记 sent_at 并调用 wait_login_sms_code**
- [x] **Step 3: pytest phone_login + sms_code 通过**
- [x] **Step 4: 文档一句**

---
