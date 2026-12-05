# 天猫千牛手机短信登录 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现天猫/千牛手机号+短信登录（MySQL 接码），并落地 `tmall_publish` 一期骨架（登录到千牛首页为止）+ 登录单测。

**Architecture:** 对齐抖店分层：`tmall/browser` 负责页面登录；`apps/tmall_publish` 解析飞书上游 `shop_info`/`account_name` 后调用 `ensure_login`；接码复用 `common.sms.wait_sms_code`；浏览器复用 `.chrome_automation_profile` + CDP。

**Tech Stack:** Python 3、Playwright（page mock 单测）、pytest、`common.sms`、`common.browser.ensure_automation_chrome_cdp`、TaskHub apps 注册。

## Global Constraints

- 登录方式：仅手机短信（不做密码登录）
- 成功标准：进入千牛工作台首页 URL/特征
- 接码：只 MySQL（`common.sms.wait_sms_code`），不改其公共签名，不接蜂鸟
- 账号：来自任务 `shop_info.accounts` + `account_name`（对齐抖店）
- 运行期浏览器：统一 automation profile + CDP（`AGENTS.md`）
- 注释：业务代码加讲解型中文注释（`AGENTS.md`）
- 禁止提交真实账号/密码/完整 token
- 规格依据：`docs/superpowers/specs/2026-12-05-tmall-phone-login-design.md`

## File Map

| 文件 | 职责 |
|------|------|
| `tmall/browser/__init__.py` | 导出 `ensure_login` / `BrowserLoginError` |
| `tmall/browser/auth.py` | `ensure_login`：开首页、已登录短路、否则短信登录 |
| `tmall/browser/phone_login.py` | 短信登录步骤与选择器 |
| `tmall/browser/runtime.py` | 附着/拉起 automation Chrome，返回 browser/page |
| `apps/tmall_publish.py` | 任务骨架 + `_task_login_phone` |
| `apps/registry.py` | 注册加载 `tmall_publish` |
| `apps/feishu/prepare_product.py` | `platform=tmall/天猫` 最小加载 |
| `tmall/cli.py` | `login` 子命令（可选点测） |
| `tmall/.env.example` | `TMALL_LOGIN_URL` 等 |
| `tests/test_tmall_phone_login.py` | 登录路径单测 |
| `tests/test_tmall_publish_account.py` | 账号选择单测 |

---

### Task 1: 账号选择 `_task_login_phone`（TDD）

**Files:**
- Create: `apps/tmall_publish.py`（先只放账号选择 + 占位 `run`）
- Create: `tests/test_tmall_publish_account.py`
- Modify: `apps/registry.py`（ensure 加载）

**Interfaces:**
- Produces: `apps.tmall_publish._task_login_phone(data, shop_info) -> str | None`；`JOB_NAME = "tmall_publish"`；`run(payload) -> dict`（本任务可先返回未实现登录的占位，Task 4 补全）

- [ ] **Step 1: 写失败单测**

```python
# tests/test_tmall_publish_account.py
import pytest
from apps.tmall_publish import AutoPublishError, _task_login_phone

def test_requested_account_must_be_eligible():
    shop = {"accounts": [
        {"account_name": "13900000001", "enabled": True, "login_device_ids": ["box-a"]},
    ]}
    with pytest.raises(AutoPublishError):
        _task_login_phone({"account_name": "13900000001", "_worker_device_id": "box-b"}, shop)

def test_unique_device_account_selected():
    shop = {"accounts": [
        {"account_name": "13900000001", "enabled": True, "login_device_ids": ["box-a"]},
        {"account_name": "13900000002", "enabled": True, "login_device_ids": ["box-b"]},
    ]}
    assert _task_login_phone({"_worker_device_id": "box-b"}, shop) == "13900000002"
```

- [ ] **Step 2: 跑测确认失败**

Run: `pytest tests/test_tmall_publish_account.py -q --tb=short`  
Expected: FAIL（模块/函数不存在）

- [ ] **Step 3: 最小实现（对齐 `apps/doudian_publish._task_login_phone`，文案改「天猫」）**

在 `apps/tmall_publish.py` 实现同构 `_task_login_phone` + `AutoPublishError` + `JOB_NAME` + 占位 `run` 返回 `{"ok": False, "error": "login not implemented"}`，并 `register`。  
`apps/registry.ensure_builtin_jobs_loaded` 增加 `from . import tmall_publish`。

- [ ] **Step 4: 跑测确认通过**

Run: `pytest tests/test_tmall_publish_account.py -q --tb=short`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add apps/tmall_publish.py apps/registry.py tests/test_tmall_publish_account.py
git commit -m "feat(tmall): 任务账号选择与 tmall_publish 注册骨架"
```

---

### Task 2: `phone_login` 核心（TDD，mock page）

**Files:**
- Create: `tmall/browser/__init__.py`
- Create: `tmall/browser/phone_login.py`
- Create: `tests/test_tmall_phone_login.py`

**Interfaces:**
- Produces:
  - `BrowserLoginError`
  - `on_qianniu_homepage(page) -> bool`
  - `login_form_visible(page) -> bool`
  - `ensure_phone_sms_login(page, *, phone: str, wait_sms_code=..., timeout_sec: float = 120) -> dict`
- Consumes: `common.sms.wait_sms_code`（可注入 `wait_sms_code` 便于单测）

选择器约定（iframe `#alibaba-login-box` 内优先）：

```python
LOGIN_URL = "https://myseller.taobao.com/home.htm/QnworkbenchHome/"
FRAME = "#alibaba-login-box"
# 短信 Tab：文案「短信登录」或 class 含 sms
# 手机：input[name=fm-sms-login-id], input[placeholder*='手机']
# 发码：button/a 含「获取验证码」
# 验证码：input[name=fm-sms-login-checkcode] 等
# 登录按钮：button 含「登录」
```

实现时用 `page.frame_locator(FRAME)`；若无 iframe 再回退主 frame。首页判定：URL 含 `QnworkbenchHome` / `myseller.taobao.com` 且登录 iframe/表单不可见。

- [ ] **Step 1: 写失败单测（假 page 对象）**

```python
# tests/test_tmall_phone_login.py
class FakeLocator:
    def __init__(self, *, visible=False, value=""):
        self._visible = visible
        self._value = value
        self.clicks = 0
        self.fills = []
    def first(self):
        return self
    def is_visible(self, timeout=0):
        return self._visible
    def click(self, timeout=0):
        self.clicks += 1
    def fill(self, text, timeout=0):
        self.fills.append(text)
        self._value = text
    def input_value(self, timeout=0):
        return self._value
    def count(self):
        return 1 if self._visible else 0

# 用简易 FakePage：url、locator/get_by_text/frame_locator 按用例切换
# 1) 已在首页 → ensure 不调用 wait_sms
# 2) 表单路径 → wait_sms 被调用一次且填码
# 3) phone 空 → BrowserLoginError
```

具体 FakePage 按 `tmall/browser/phone_login.py` 实际调用的 API 精简实现（只 mock 用到的方法）。

- [ ] **Step 2: 跑测确认失败**

Run: `pytest tests/test_tmall_phone_login.py -q --tb=short`  
Expected: FAIL

- [ ] **Step 3: 实现 `phone_login.py` + 包导出**

含讲解型中文注释（模块 docstring、第三方/标准库 import 注释）。  
`ensure_phone_sms_login`：无 phone 抛错；已首页直接返回；否则切短信 Tab → 填手机 → 点发码 → `wait_sms_code(phone=phone)` → 填码 → 点登录 → 轮询首页。

- [ ] **Step 4: 跑测确认通过**

Run: `pytest tests/test_tmall_phone_login.py -q --tb=short`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tmall/browser tests/test_tmall_phone_login.py
git commit -m "feat(tmall): 千牛手机短信登录（MySQL 接码）"
```

---

### Task 3: `ensure_login` + runtime 附着 Chrome

**Files:**
- Create: `tmall/browser/auth.py`
- Create: `tmall/browser/runtime.py`
- Modify: `tmall/browser/__init__.py`
- Modify: `tests/test_tmall_phone_login.py`（补 `ensure_login` 用例）

**Interfaces:**
- Produces:
  - `ensure_login(page, *, phone: str, timeout_sec: float = 600, wait_sms_code=...) -> dict`
  - `open_login_page(page, url: str | None = None) -> None`
  - `TmallAutomationBrowser` 或函数 `launch_tmall_page(*, cdp_url: str | None = None) -> tuple[browser, page]`：内部 `ensure_automation_chrome_cdp` + playwright `connect_over_cdp`，新开/复用标签打开登录 URL

- [ ] **Step 1: 单测 `ensure_login` 已登录短路 / 转短信登录**

- [ ] **Step 2: 跑测失败 → 实现 → 跑通**

- [ ] **Step 3: Commit**

```bash
git add tmall/browser tests/test_tmall_phone_login.py
git commit -m "feat(tmall): ensure_login 与 automation Chrome 附着"
```

---

### Task 4: 接通 `tmall_publish.run` + CLI + env 示例

**Files:**
- Modify: `apps/tmall_publish.py`
- Modify: `tmall/cli.py`
- Modify: `tmall/.env.example`
- Create: `tmall/docs/LOGIN.md`（简短：入口 URL、账号来源、MySQL 接码、CLI）
- Modify: `tests/test_tmall_publish_account.py`（`run` mock ensure_login 成功）

**Interfaces:**
- `run(payload)`：
  1. `load_envs("tmall")`
  2. 解析 `shop_info` / `shop` / `ensure_login`
  3. `_task_login_phone` → phone
  4. 若 `ensure_login`：`launch_tmall_page` → `ensure_login(page, phone=phone)` → 关闭/保留浏览器按抖店惯例（一期可不强制关）
  5. 返回 `{"ok": True, "login": summary, "shop": ...}`
- CLI: `python -m tmall login --phone 139...`（可选 `--cdp`）

单测：`monkeypatch` `launch_tmall_page` / `ensure_login`，断言 `run` 传入正确 phone 且 `ok`。

- [ ] **Step 1–4: 测 → 实现 → 通过 → Commit**

```bash
git commit -m "feat(tmall): tmall_publish 登录骨架与 CLI login"
```

---

### Task 5: 飞书准备 `platform=tmall`

**Files:**
- Modify: `apps/feishu/prepare_product.py`
- Create/Modify: `tests/test_feishu_prepare_tmall.py`（或扩现有 prepare 测）

**行为：**
- `platform in ("tmall", "天猫")`：若暂无独立 loader，最小实现为：用现有 bitable 客户端按 `record_id` 拉一行转成 `task_param` 字典（字段保持飞书原样即可）；**不得**再落入「该平台尚未配置」。
- 登录链路不依赖完整商品字段；有 `record_id` 能返回 `ok/task_param` 即可。

- [ ] **Step 1: 测 platform=tmall 返回 ok（mock loader）**
- [ ] **Step 2: 实现分支**
- [ ] **Step 3: Commit**

```bash
git commit -m "feat(feishu): prepare_product 支持天猫 platform"
```

---

### Task 6: 回归与收尾

- [ ] **Step 1: 跑相关测试**

```bash
pytest tests/test_tmall_phone_login.py tests/test_tmall_publish_account.py tests/test_feishu_prepare_tmall.py tests/test_apps_registry.py -q --tb=short
```

Expected: PASS（registry 若断言 job 列表，补上 `tmall_publish`）

- [ ] **Step 2: 更新设计文档状态为「已实施」一行（可选）**
- [ ] **Step 3: Commit**

```bash
git commit -m "test(tmall): 登录与准备任务回归通过"
```

---

## Spec Coverage Checklist

| Spec 项 | Task |
|---------|------|
| 短信登录 + MySQL | Task 2 |
| 千牛首页成功标准 | Task 2–3 |
| shop_info 账号 | Task 1、4 |
| tmall_publish 骨架 | Task 1、4 |
| feishu platform=tmall | Task 5 |
| 登录单测 | Task 1–2、4、6 |
| automation profile/CDP | Task 3 |
| 不做密码/完整上架/蜂鸟 | 全局约束，无任务实现它们 |

## Placeholder Scan

无 TBD/TODO；单测与接口名前后一致。
