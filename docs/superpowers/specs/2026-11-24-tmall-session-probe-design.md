# 天猫上架一期：Session 探活设计

日期：2026-11-24  
状态：已批准（用户确认 Cookie Session 路线 + 一期仅探活）  
动机：模仿本仓抖店上架链路，先为天猫/千牛商家后台建立可复用登录态，再抓发布页接口。

## 目标

1. 新增业务包 `tmall/`，结构对齐 `doudian/`（Client + Cookie 导入 + CLI）。
2. Cookie → `.tmall_session.json` 落盘（gitignore），可 `load_session` 复用。
3. CLI：`import-cookie` / `whoami` / `probe-publish`，区分已登录与失效。
4. 维护 `tmall/docs/PUBLISH_PROBE.md`：发布页候选接口清单（抓包后填写）。

## 非目标（一期不做）

- 正式上架提交 / getSchema 类编排
- 天猫开放平台 appkey
- 飞书「当前商品」对接
- H5 签名算法（`_m_h5_tk` 等）硬解；仅预留 Session 与带 Cookie 请求

## 方案

**Cookie Session（与抖店一致）**：浏览器登录千牛/卖家中心后导入 Cookie，HTTP 客户端只消费 Session。

默认：

| 项 | 值 |
|----|-----|
| domain | `sell.publish.tmall.com`（可用环境变量覆盖；卖家首页仍可能是 myseller） |
| api_base | `https://sell.publish.tmall.com` |
| Session 文件 | `tmall/.tmall_session.json` |
| 登录态 Cookie（优先） | `cookie2`；缺则接受 `_tb_token_` / `unb` 之一作为导入通过条件 |

域过滤：`taobao.com` / `tmall.com`（CDP 导入时丢掉无关站）。

## 成功标准

- `python -m tmall session import-cookie --cookie "..."` 写出 Session
- `python -m tmall session whoami` 能给出登录/失效判断（不抛未捕获异常）
- `python -m tmall probe publish` 对配置的探测 URL 打请求并摘要状态码/是否像登录页
- 单测覆盖导入与 Session 读写（不打外网）

## 后续（二期及以后）

类目 → 传图 → 属性 → 提交；对照 `doudian/docs/PUBLISH_FLOW.md` 另开设计。
