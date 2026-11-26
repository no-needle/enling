# 蜂鸟云号 Token 自动换票设计

日期：2026-11-26  
状态：已批准（聊天确认）

## 目标

在 `FNYUNHAO_TOKEN` 失效（接口 `code=50004`）时，自动走登录换票，保证 `common.fnyunhao` 查短信可用。

## 登录链路（抓包）

1. 腾讯验证码 `POST turing.captcha.qcloud.com/cap_union_new_verify` → `ticket` + `randstr`
2. `GET /kuka-pro/common/getCode?type=1&mobile=&ticket=&randstr=`（无需旧 token）
3. `POST /kuka-pro/web/login` body `{"code","mobile","type":2}` → `data.token`

不能纯协议绕过第 1 步；旧 ticket 不可复用。

## 方案

- **验证码**：CDP 附着本机 Chrome，打开登录页，人工过腾讯码；脚本监听 `getCode` 成功（或截获 ticket 后自行 getCode）。
- **登录短信**：`common.sms.wait_sms_code(FNYUNHAO_LOGIN_MOBILE)`，默认手机号 `19179655345`。
- **换票**：HTTP `web/login`；JWT 落盘 `common/fnyunhao/.fnyunhao_token`（gitignore），进程内更新；不写进 git。
- **探活**：用现 token 调短信列表；`200` 视为有效（空列表也算有效）；`50004` 触发换票。

## 配置

- `FNYUNHAO_TOKEN`：可选初始 token
- `FNYUNHAO_LOGIN_MOBILE`：默认 `19179655345`
- `CHROME_CDP` / `FNYUNHAO_CHROME_CDP`：登录页 CDP

## 非目标

- 不逆向腾讯验证码协议
- 不默认改抖店等业务的接码源（仍 MySQL）；仅保证蜂鸟包自身 token 可用
