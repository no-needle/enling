# 天猫千牛账号密码登录 + 上架默认走密码设计

日期：2026-12-05  
状态：已通过（用户确认「通过」）  
依据聊天确认：密码框账号用 `account_name`；无密码回退短信；方案 A（旁路 `password_login.py`）；§1–§3 均 OK。

## 目标

1. 千牛浏览器登录**兼容账号 + 密码**（对齐影刀密码 Tab / `fm-login-id`）。  
2. **`tmall_publish` 上架流程默认优先密码登录**（消费 TaskHub 注入的 `shop_info.accounts[].password`）。  
3. 无密码时**回退现有短信登录**（MySQL `common.sms`，不接蜂鸟）。  
4. 成功标准不变：进入 `myseller.taobao.com` 且 path 含 `QnworkbenchHome`，登录表单不可见。

## 非目标

- 修改 `common/` 公共签名  
- 蜂鸟换票 / 接码  
- 完整上架填表、传图、提交  
- 管理端密码哈希或加密升级（仍本机 SQLite 明文落库 + 列表脱敏，与现店铺账号一致）  
- 拼多多式多账号 Chrome profile  

## 背景

- 短信登录已可用：`tmall/browser/phone_login.py` + `auth.ensure_login(phone=…)`。  
- 影刀现网启用密码登录；短信实现时刻意列为非目标。  
- 店铺账号已支持 `account_name` / `password` / `phone`（`login_id`）；调度注入 `shop_info` 已含 `password`，但上架未消费。  
- 表单在 `#alibaba-login-box`；`login_form_visible` 已识别 `fm-login-id`。

## 决策记录

| 项 | 选择 |
|----|------|
| 密码框「账号」 | `account_name` |
| 无密码 | 回退短信（需能解析出手机号） |
| 结构 | 方案 A：新 `password_login.py`，不并入 `phone_login.py` |
| 上架默认 | 有密码走密码 |

## 模块划分

| 位置 | 职责 |
|------|------|
| `tmall/browser/password_login.py`（新） | 切密码 Tab → 填账号/密码 → 提交；复用滑块与首页判定 |
| `tmall/browser/auth.ensure_login` | 已登录跳过；有非空 password → 密码；否则短信 |
| `tmall/browser/phone_login.py` | 短信逻辑保持；可导出共用 `_form` / 等待 / 首页判定供密码模块复用 |
| `apps/tmall_publish.py` | 选账号后传入 `account_name`、`password`、回退用 `phone` |
| `tmall/cli.py` | 可选 `--password`；有密码时可不强制 `--phone` |
| `tmall/docs/LOGIN.md` / `PUBLISH.md` | 说明双路径与上架优先密码 |
| `tests/test_tmall_password_login.py` 等 | mock 密码路径 + 上架分支 |

## 登录编排（`ensure_login`）

```text
open / wait → 已在 QnworkbenchHome？
  → yes: {ok, already_logged_in: true}
  → no:
      password 非空？
        → yes: ensure_password_login(account_name, password)
               → {ok, method: "password"}
        → no:  ensure_phone_sms_login(phone=…)
               → {ok, method: "sms"}（或等价字段）
      两者都缺：抛 BrowserLoginError / AutoPublishError
```

建议签名（关键字参数，兼容旧调用方仅传 `phone`）：

```python
ensure_login(
    page,
    *,
    phone=None,
    account_name=None,
    password=None,
    timeout_sec=600,
    wait_sms_code=…,
)
```

- 密码路径：`account_name` 必填且非空。  
- 短信路径：`phone` 必填（解析规则仍：`phone` > `login_id` > `account_name`）。

## 密码登录步骤

1. 确保在登录页（可复用 `open_login_page` / 表单可见等待）。  
2. 切入**密码登录** Tab（`a.password-login-tab-item` / 文案「密码登录」），直到 `fm-login-id` 可见。  
3. 填 `input[name=fm-login-id]` = `account_name`。  
4. 填密码：`input[name=fm-login-password]`（及 `input[type=password]` 等兜底）。  
5. 点登录：优先非 `sms-login` 的 `button.fm-button.fm-submit`。  
6. 提交后人机：复用 `_maybe_handle_slider`（天猫云码 20226）。  
7. 等到 `on_qianniu_homepage`；超时抛可读错误。  
8. **不**在日志中打印密码全文。

## 上架接线（`tmall_publish`）

1. 按现有设备绑定选出账号 dict。  
2. `account_name` = 账号名；`password` = `account.password`（可允许 payload 顶层覆盖，可选）。  
3. `phone` = `_account_login_phone(account)`（仅作无密码回退）。  
4. `ensure_login(page, account_name=…, password=…, phone=…)`。  
5. 后续不变：`export_session` → `open_category_page`。

无密码且解析不出手机号 → 任务失败（明确提示补密码或手机号）。

## CLI

- `python -m tmall login --account NAME --password …`（命名以实现时 argparse 为准）  
- 或 `--password` + 现有账号参数；有密码可不强制 `--phone`  
- 仅短信时行为与现网一致

## 单测

| 用例 | 期望 |
|------|------|
| 密码路径 | mock 切 Tab、填 `fm-login-id`/密码、点登录 |
| `ensure_login` 有 password | 不调用短信接码 |
| `ensure_login` 无 password | 走短信（现测可扩展） |
| `tmall_publish` 注入 password | 调用 ensure_login 时带上 account_name + password |
| 无密码无手机 | 抛错 |

禁止真站 / 真库作为 CI 门槛。

## 验收

1. 相关 mock 单测通过。  
2. 可选联调：店铺账号配置密码后，上架进工作台 → Session → 类目页。  
3. 文档说明双路径与上架优先密码。

## 边界

- 不改 TaskHub 账号 CRUD（已支持 password/phone）。  
- 不改 `common.sms`。  
- 运行期仍统一 automation Chrome + CDP。  
