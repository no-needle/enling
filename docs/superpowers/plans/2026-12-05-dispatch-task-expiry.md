# 调度任务过期时间 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 任务可设 `expires_at`；默认永不过期；快捷次日 0 点（上海）/ 时长 / 指定时刻；到期标失败 `error=expired`。

**Architecture:** DB 列 + `resolve_expires_at` + `expire_due_dispatch` 挂 maintenance/take；管理端创建表单快捷项。

**Tech Stack:** FastAPI、SQLite、Vue3 Element Plus、pytest。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-05-dispatch-task-expiry-design.md`
- 不改 `common/`；不自动 commit

## Tasks

1. `schedule_util.resolve_expires_at` + 单测  
2. DB 迁移 `expires_at`；`create`/`_dispatch_public`/`expire_due_dispatch`/`maintenance`/`take`  
3. `AdminCreateDispatch` + admin 创建传参  
4. `DispatchView` UI + 列表列  

---
