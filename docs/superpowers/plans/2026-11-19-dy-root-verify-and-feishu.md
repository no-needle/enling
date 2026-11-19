# 抖音词根单条验证 + 飞书多维表 Implementation Plan

> **For agentic workers:** Inline execution（用户已说开工）。Steps use checkbox syntax.

**Goal:** 落地可复用 `feishu` 多维表库；`bianjie verify dy-root` 手动单类目验词根+关键词（不写飞书）。

**Architecture:** 根目录 `feishu/`（tenant token + bitable CRUD）；`bianjie/verify.py` 编排 root→本地筛 demand→keyword；CLI 子命令。

**Tech Stack:** requests、pytest、responses；飞书开放平台 bitable v1

## Global Constraints

- 简体中文讲解型注释（AGENTS.md）
- 凭据只进 `.env`；本阶段不写飞书业务表
- 用户未要求不 commit

---

### Task 1: feishu 公共库

**Files:** Create `feishu/{__init__,auth,bitable,__main__}.py`；Test `tests/test_feishu.py`；Modify `.env.example`

- [ ] token + list/batch CRUD + mock 单测
- [ ] `python -m feishu list-records --app-token ... --table-id ...` 可选自检

### Task 2: bianjie 单条验证

**Files:** Create `bianjie/verify.py`；Modify `bianjie/cli.py`；Test `tests/test_verify.py`

- [ ] `filter_roots_by_demand` + `verify_dy_root_keywords`
- [ ] CLI `verify dy-root --cate-id ... --demand-type ...`
- [ ] README / AGENTS 补充

---
