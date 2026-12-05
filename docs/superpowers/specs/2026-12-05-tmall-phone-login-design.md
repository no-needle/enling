# 天猫千牛手机短信登录 + 上架任务骨架设计

日期：2026-12-05  
状态：待用户审阅（聊天已确认：方案 1；登录方式 C；成功标准 A；账号来自飞书上游；交付 B + 登录单测）

## 目标

1. 在浏览器中完成**天猫/千牛工作台手机号 + 短信登录**，成功标准为进入千牛工作台首页（`myseller.taobao.com` / `QnworkbenchHome`），不再停在登录页。  
2. 验证码**只查 MySQL**（复用 `common.sms.wait_sms_code`），不接蜂鸟。  
3. 登录手机号来自调度任务的飞书上游链路：`shop_info.accounts` + `account_name`（对齐抖店 `_task_login_phone`）。  
4. 落地 `apps/tmall_publish` **一期骨架**：飞书准备上游 → 登录 → 本阶段到「已进首页」为止，不做填表提交。  
5. 补齐**登录单测**（mock，不打真站/真库）。

## 非目标

- 密码登录（影刀 process52 当前启用路径）；本期只做短信登录  
- 天猫完整上架（类目、规格、传图、提交）  
- 蜂鸟接码 / 修改 `common.sms` 公共签名  
- 拼多多式多账号 profile 目录；运行期仍用仓库统一 `.chrome_automation_profile` + CDP  
- 改动渠道队列「仅抖音可复制」策略（与本期登录无关）

## 背景

- 影刀应用「JYD-SJ101天猫商品上架」：入口 `QnworkbenchHome`；`process52` 天猫登录；`process37` MySQL `sms_verification_code` 接码。影刀现网启用的是密码登录，短信二次验证块被注释；**本期按产品选择做短信登录**，接码算法仍对齐 process37 / `common.sms`。  
- 本仓 `tmall/`：已有 Cookie Session 导入与发布页探活，**无浏览器登录**。  
- 抖店参考：`doudian/browser/phone_login.py`、`doudian/browser/auth.ensure_login`、`apps/doudian_publish._task_login_phone`、统一 automation Chrome。  
- 登录表单在 `#alibaba-login-box` iframe 内（影刀 selectorsV2：`fm-login-id`、密码/短信 Tab 等）。

## 模块划分

| 位置 | 职责 |
|------|------|
| `tmall/browser/` | 开千牛首页、判已登录/登录表单、`ensure_login` |
| `tmall/browser/phone_login.py` | 短信登录步骤与选择器 |
| `tmall/browser/runtime.py`（或薄封装） | 附着/拉起 automation Chrome + CDP，对齐抖店约定 |
| `apps/tmall_publish.py` | 任务入口：解析店铺账号 → `ensure_login` → 返回登录成功摘要 |
| `apps/feishu/prepare_product.py` | 增加 `platform in (tmall, 天猫)`；优先接天猫商品加载，若暂无则最小可用加载（登录可不依赖完整商品字段） |
| `tmall/cli.py` | 可选 `login` 子命令便于本地点测 |
| `tests/test_tmall_*.py` | 登录与账号选择单测 |

## 登录步骤

1. 打开 `https://myseller.taobao.com/home.htm/QnworkbenchHome/`（可用 `TMALL_LOGIN_URL` 覆盖）。  
2. 若已判定为工作台首页 → 成功返回。  
3. 若登录页（含 `alibaba-login-box` iframe）：切入**短信登录** Tab。  
4. 填手机号 → 点获取验证码。  
5. `common.sms.wait_sms_code(phone=...)`（根 `.env` 的 `MYSQL_*` / `SMS_*`）。  
6. 填验证码 → 点登录。  
7. 等到离开登录页并出现首页特征 → 成功；超时抛明确错误。

选择器优先用影刀稳定属性（iframe id、`name`/`placeholder`、Tab 文案），避免脆 CSS module 类名。若出现滑块，可复用现有公共滑块/云码能力做尽力处理；失败则明确报错（本期不承诺硬刚全部风控）。

## 任务入参（`tmall_publish`）

对齐抖店常用字段：

- `task_param` / `task_params` / 飞书准备结果  
- `shop` / `shop_info` / `account_name`  
- `ensure_login`（默认 `true`）  
- `cdp_url` 可选；默认走 `common.defaults.resolve_cdp_url`（含 `TMALL_CHROME_CDP` 回退链若需要）

账号解析：复制抖店 `_task_login_phone` 语义（指定账号须对本机启用；未指定则本机唯一启用账号）。  
返回：`ok=True` + 登录摘要（如 url / 是否已登录）；**不**调用发布提交。

## 单测范围

| 用例 | 期望 |
|------|------|
| 已在首页 | 不发短信，直接成功 |
| 完整短信路径 | mock 发码 + mock MySQL 回码 → 判首页成功 |
| 无手机号 | 明确失败 |
| 接码超时 | 明确失败 |
| `_task_login_phone` | 指定账号 / 设备绑定 / 歧义报错 |

禁止真站、真 MySQL、真 Webhook。

## 配置

- `tmall/.env.example`：补充 `TMALL_LOGIN_URL`、可选 `TMALL_CHROME_CDP`、说明手机号来自任务而非死写密码。  
- 接码继续用根 `.env` 的 `MYSQL_*` / `SMS_*`（与抖店共用表）。  
- 文档：`tmall/docs/` 增加简短登录说明，或在 README 链到本 spec。

## 验收

1. 单测通过。  
2. 有任务入参时：能选出手机号并走 mock 登录成功路径。  
3. 本机联调（可选）：真实千牛页 + MySQL 能进首页（不作为 CI 门槛）。  
4. 不扩大 `common/` 接码 API 面。

## 决策记录

- 登录方式：手机短信（非影刀当前启用的密码登录）  
- 成功标准：千牛工作台首页  
- 账号来源：飞书上游 / `shop_info`（对齐抖店）  
- 交付：上架任务骨架 + 登录单测；完整上架后续迭代  
- 实现结构：对齐抖店分层（方案 1），不抽过早的跨平台登录抽象  
