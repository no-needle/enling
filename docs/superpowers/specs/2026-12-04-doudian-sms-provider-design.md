# 抖店登录短信双通道（MySQL / 蜂鸟云号）设计

日期：2026-12-04  
状态：已批准（聊天确认方案 1）

## 目标

抖店商家后台手机号登录在「获取/发送验证码」后，支持两种接码来源，由参数控制：

1. **mysql**（默认）：现有 `common.sms.wait_sms_code` 查接码表  
2. **fnyunhao**：先保证蜂鸟 token 可用，再按登录手机号查蜂鸟短信列表，只采纳**点击发送时刻之后最早一条**并抽码

默认行为与线上一致（直接查库），显式切到蜂鸟才走 HTTP 接码。

## 非目标

- 不修改 `common.sms` / `common.fnyunhao` 的公共函数签名  
- 不把「点击后最早一条」提升为 `common.fnyunhao` 公共 API（筛选逻辑落在抖店业务侧）  
- 不改变滑块/云码（`human_gate` / JFBYM）逻辑  
- 不默认把全站其它业务接码源改成蜂鸟  

## 背景与现状

- 登录编排：`doudian/browser/phone_login.ensure_phone_sms_login`  
  点发送 → `_maybe_wait_slider` → `common.sms.wait_sms_code(mobile)` → 填码登录  
- 手机号：`phone` 参数 > `DOUDIAN_LOGIN_PHONE`  
- 蜂鸟换票已具备：`common.fnyunhao.ensure_token()`  
  - 登录号默认 `19179655345`（`FNYUNHAO_LOGIN_MOBILE`）  
  - 换票短信走 MySQL `common.sms`，与本次「业务验证码 provider」正交  
- 蜂鸟列表：`FnyunhaoClient.fetch_sms_page` / `wait_sms_code`；后者支持注入 `fetch_row`

## 配置与入口

| 项 | 约定 |
|----|------|
| 环境变量 | `DOUDIAN_SMS_PROVIDER`：`mysql`（默认）或 `fnyunhao`（大小写不敏感；未知值按 `mysql` 并打 warning） |
| 函数参数 | `ensure_phone_sms_login(..., sms_provider: str \| None = None)` |
| 解析优先级 | 显式 `sms_provider` > `DOUDIAN_SMS_PROVIDER` > `mysql` |
| 业务手机号 | 不变：`phone` > `DOUDIAN_LOGIN_PHONE` |
| 文档 | `doudian/.env.example`、`doudian/docs/LOGIN_YINGDAO.md` 各补说明 |

根 `.env` 仍只放公共 `FNYUNHAO_*` / `MYSQL_*`；`DOUDIAN_SMS_PROVIDER` 写在 `doudian/.env`。

## 流程

```text
切手机登录 Tab → 勾选协议 → 填 DOUDIAN_LOGIN_PHONE
    → 点「发送/获取验证码」
    → 立刻 sent_at = datetime.now()   # 仅 fnyunhao 路径使用
    → _maybe_wait_slider（现有）
    → 按 provider 取码
         mysql     → common.sms.wait_sms_code(mobile)
         fnyunhao  → ensure_token()
                   → common.fnyunhao.wait_sms_code(
                         mobile,
                         fetch_row=挑 time>=sent_at 的最早一行
                       )
    → 填验证码 → 点登录 → 选店（现有）
```

### 蜂鸟 `fetch_row` 语义（业务侧）

1. 调用已有 `FnyunhaoClient.fetch_sms_page(mobile)`（或等价封装，不新增公共签名）  
2. 解析 `data.rows`；跳过无法解析 `time` 的行  
3. 保留 `sms_time >= sent_at` 的行；在其中取 **time 最早** 的一条（并列时可用较小 `smsId` 打破平局）  
4. 无合格行 → 返回 `None`（继续轮询）；有行 → 返回该 dict，由现有 `extract_sms_code` 抽码  
5. Token 失效：`ensure_token()` 在轮询前执行一次；若轮询中仍收到过期错误，允许再调一次 `ensure_token` 后重试（实现时保持简单：前置换票 + 失败抛清错误即可）

`sent_at` 使用本机本地时间，与蜂鸟接口 `time` 字段（形如 `2026-11-25 17:59:20`）按 naive datetime 比较；不做时区转换（与现有 `_parse_sms_time` 一致）。

## 组件边界

| 单元 | 职责 |
|------|------|
| `resolve_sms_provider` | 规范化 `mysql` / `fnyunhao` |
| `_fetch_fnyunhao_row_after` | 给定 `sent_at` + mobile，返回点击后最早一行或 `None` |
| `ensure_phone_sms_login` | 记 `sent_at`、分支接码、摘要里带 `sms_provider` |
| `common.fnyunhao` / `common.sms` | **只调用，不改公共 API** |

辅助函数放在 `doudian/browser/phone_login.py` 或 `doudian/browser/sms_code.py`（业务包内），禁止扩 `common/` 公共面。

## 错误处理

- `mysql` 接码失败：保持现有 `BrowserLoginError` 文案（提示核对 MYSQL / 接码表）  
- `fnyunhao`：`ensure_token` 失败、HTTP/token 错误、超时无码 → `BrowserLoginError`，文案区分「蜂鸟换票/查询」与「未抽到码」  
- 未知 provider：降级 `mysql` + warning，避免静默改行为失败

## 测试

- 解析：默认 / env / 显式参数优先级；非法值 → mysql  
- mysql 路径：mock `wait_sms_code`，断言仍被调用（回归）  
- fnyunhao 路径：mock `ensure_token` + `fetch_row`/`wait_sms_code`；构造点击前旧短信 + 点击后两条，断言取最早且 `time >= sent_at` 的那条抽码  
- 不引入外网；不提交真实 token / 手机号以外的已有测试号常量

## 风险与取舍

- **时钟偏差**：本机与蜂鸟短信时间差过大可能导致漏码；缓解：点发送后现有 sleep + 轮询窗口；若线上偏差明显再单独加小额 clock skew（本次不做）。  
- **公共复用**：其它业务若也要「点击后最早一条」，再提案抽到 `common.fnyunhao`（需另批）。  
- **换票成本**：仅 `fnyunhao` provider 才会 `ensure_token`；默认 mysql 零额外开销。
