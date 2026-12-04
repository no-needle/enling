# 抖店真实浏览器登录（对照影刀「全渠道登录指令」）

来源：影刀应用 `全渠道登录指令`（`activity_5639cd3f`）流程 **抖店登录 / process8**  
本仓定位：用**真实 Chrome**保持/恢复登录，并把 Cookie 同步到 `.doudian_session.json`。

## 分工

| 环节 | 影刀 process34 / 37 | 本仓 `doudian` |
|------|---------------------|----------------|
| 打开/刷新商家页 | ✅ | 上架浏览器导航首页 |
| 判断是否已登录 | ✅ UI 选择器 | Cookie `sessionid` + URL 非 passport |
| 切到「手机登录」 | ✅ | **`phone_login`**：扫码切换 / 点手机登录 Tab |
| 勾选协议、填手机号 | ✅ | **`phone_login`** + `DOUDIAN_LOGIN_PHONE` |
| 滑块验证码 | ✅ jfbym type=20225 | 识别用 **`common.jfbym`**；未接自动拖时仍可 `human_gate` |
| 短信验证码 | ✅ process37 查 MySQL | **`DOUDIAN_SMS_PROVIDER`**：默认 **`mysql`**（`common.sms`）；可选 **`fnyunhao`**（先换票，再取点击发送后最早一条） |
| 选择/切换店铺 | ✅ process44 / 35 / 36 | 公共 **`switch_shop`** / **`ensure_login(shop=...)`** |
| 登录成功后导出 Cookie | 影刀 get_cookies | Session 落盘（`ensure_login` / CDP ensure-login） |

包内公共 API（上架及其他业务共用）::

```python
from doudian import DoudianPublishBrowser, ensure_login, switch_shop

browser = DoudianPublishBrowser()
browser.open()
# 打开入口后自动分支：未登录→短信；已进主页→按 shop 切店
ensure_login(browser, shop="哇爱昶安母婴专卖店")
# 仅主页切店：
switch_shop(browser.page, "哇爱昶安母婴专卖店")
```

`ensure_login` 分支（优先级从高到低）：

0. **已停在「请选择店铺」**：跳过填号，直接 `select_account_shop`  
1. **未登录**：填手机号 → 获取验证码（其后可能滑块）→ 填验证码 → 点登录 → 需要则选店  
2. **已进账号主页**（顶栏店名等关键元素 / Cookie+URL）：当前店 ≠ 任务 `shop` → `switch_shop`

配置：`doudian/.env` 的 `DOUDIAN_LOGIN_PHONE`、可选 `DOUDIAN_SMS_PROVIDER=mysql|fnyunhao`；根 `.env` 的 `MYSQL_*`（默认接码 / 蜂鸟换票短信）与可选 `FNYUNHAO_*`（蜂鸟业务接码）。

单独调接通码（不打开浏览器）::

```bash
python -m doudian sms probe
python -m doudian sms fetch --phone 19179655345 --lookback 1440
python -m doudian sms fetch --phone 19179655345 --wait
```

## 影刀 process8 算法摘要

```text
1. 记录当前 URL，刷新页面
2. 等待任一元素：
   - 「抖音登录块」→ 走手机号登录
   - 「精选_登录」→ 点联盟登录后再走手机号登录
   - 已登录相关元素 → 若店铺名不含目标店铺则切换店铺
3. 手机号登录支路：
   - 轮询点「商家」/ 从「扫码」切到「手机登录」
   - 勾选协议 → 输入手机号 → 点获取验证码
   - 若有滑块 → slider_captcha
   - 接码扩展取验证码 → 填入 → 点登录
   - 出现选店 UI → process9(选择店铺, 原网址)
4. 已登录但店铺不对：点店铺名 → 切换店铺 → process9/process11
```

参数：`web_page`、`目标元素`（已登录检测）、`账号`（手机号）、`登录店铺`（店铺名子串）。

## 本仓推荐用法

### A. 影刀登完后同步 Session

影刀登录成功后：

```bash
python -m doudian session ensure-login --cdp http://127.0.0.1:9222
# 或影刀导出 Cookie JSON：
python -m doudian session import-cookie --from-json cookies.json
```

### B. 定时保活（浏览器真源）

影刀定时：激活已登录抖店标签 → 刷新商家首页 → 再调：

```bash
python -m doudian session keepalive --cdp http://127.0.0.1:9222
```

会：CDP 刷新/打开首页 → 检查仍登录 → 重写 `.doudian_session.json` → 可选探活 `__token`。

### C. CDP 前提

Chrome 需带调试端口（**非默认 user-data-dir** 时新版 Chrome 才稳定认端口），见 `browser` 包说明。  
影刀自带浏览器若已开 CDP，把地址传给 `--cdp` / `DOUDIAN_CHROME_CDP`。

## 代码入口

| 能力 | 模块 / CLI |
|------|------------|
| 等待登录 + 落盘 | `doudian.browser.login.ensure_browser_login` → `session ensure-login` |
| 登完立刻同步 | `sync_session_from_cdp_once` → `session sync-once` |
| 定时保活 | `keepalive_browser_session` → `session keepalive` |
| 影刀 Python 节点模板 | [`../scripts/yingdao_sync_session.py`](../scripts/yingdao_sync_session.py) |

判定已登录：Cookie 含非空 `sessionid`，且当前 URL 不含 `passport` / `/login` 等。

## 任务 shop → 切店

上架任务（taskhub / payload）带：

```json
{ "shop": "哇爱昶安母婴专卖店", "task_params": { "销售店铺": "哇爱昶安母婴专卖店" } }
```

## 手机号 + 接码（对照 process34 / 37 / 36）

分支 1 且配置了 `DOUDIAN_LOGIN_PHONE` 时：

1. 切到手机登录 → 勾选协议 → 填号 → 点发送/获取验证码  
2. 若出滑块 → 人工在 Chrome 完成  
3. `common.sms.wait_sms_code` 轮询接码表  

4. 填验证码 → 点登录 → 若有「请选择店铺」则按 `shop` 选店  
5. 进入主页后若仍带 `shop` → 再 `switch_shop` 核对顶栏  

关闭自动登录：`DOUDIAN_PHONE_LOGIN=0`。

## 明确不做

- 纯 HTTP 账密登录（无浏览器）
- 浏览器内自动拖滑块轨迹（影刀 dy_slider 有；识别已在 `common.jfbym`，拖动待业务接）
- 飞书「验证码获取次数」配额计数（影刀 process34 有；本仓暂不接）
