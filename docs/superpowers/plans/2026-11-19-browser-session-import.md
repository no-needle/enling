# Browser Session Import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** CDP 附着 Chrome，导出 ecbis.cn Cookie 写入 `.bianjie_session.json`，测试时免 login。

**Architecture:** `session_import.py` 纯函数过滤/组装 + CDP 拉取；CLI `session import-browser`；格式对齐 `BianjieClient.save_session`。

**Tech Stack:** Playwright `connect_over_cdp`、pytest、现有 client session JSON。

## Global Constraints

- 简体中文讲解型注释（AGENTS.md）
- 禁止整段打印 JWT/Cookie value
- 不调用 login；CDP URL 来自 `--cdp` 或 `BIANJIE_CHROME_CDP`

---

## File map

| 文件 | 职责 |
|------|------|
| `bianjie/session_import.py` | 过滤、payload、CDP、写文件 |
| `bianjie/cli.py` | `session import-browser` |
| `tests/test_session_import.py` | mock 单测 |
| `bianjie/docs/README.md` / `.env.example` | 用法 |

## Task 1: 纯函数 + 单测

- [ ] 写 `test_filter_ecbis_cookies` / `test_cookies_to_session_payload` / `test_missing_auth_cookies`
- [ ] 实现 `filter_ecbis_cookies`、`cookies_to_session_payload`、`SessionImportError`
- [ ] `pytest tests/test_session_import.py` 通过

## Task 2: CDP 导入 + CLI

- [ ] `fetch_cookies_via_cdp` + `import_browser_session`
- [ ] CLI 子命令与错误提示
- [ ] README / `.env.example` 旁注
- [ ] 全量相关单测通过
