# 动态获取 msToken / a_bogus（探索结论）

目标：上架链路里 `getSchema` / `addWithSchema` 等接口需要 query 上的 `msToken` + `a_bogus`。本包**只消费**，不在 Python 里硬解签名。

对应 **JS 文件与调用链**（`bdms.js` / `sdk-glue` / `mssdk.bytedance.com`）：见 [`SIGN_JS_LOCATE.md`](./SIGN_JS_LOCATE.md)。

JSReverser 任务：`doudian-abogus-20261121`（Observe → 下一步 Capture / inject_hook）。

## 结论（先看这个）

| 问题 | 答案 |
|------|------|
| 签名是否动态？ | **是**。`a_bogus` 基本一次一签（绑定当次 URL/参数/环境）；`msToken` 可复用一段时间，且常被响应头 `x-ms-token` 刷新 |
| 明文算法在哪？ | **不在业务 JS 明文里**。`bdms.js` / `sdk-glue.js` / `security-secsdk` 源码里搜不到字面量 `a_bogus` / `msToken`（混淆/拼接） |
| 真正注入点？ | 浏览器里的 **`securitySDK.secureProxy`** 已挂钩 `XMLHttpRequest` / `fetch`；业务请求发出前由 SDK 改 URL/加签 |
| 本仓库推荐做法？ | **挂钩/拦截已签名请求**（影刀优先），或 **在已登录页内由浏览器代发请求**；不要复用旧 `a_bogus`，也不要纯 Python 复刻 bdms |

## 页面上实际存在的 SDK 面

在 `fxg.jinritemai.com`（登录页与商品页同源安全脚本）观测到：

- 脚本：`sdk-glue.js`、`bdms.js`（`bdms.init`）、`security-secsdk` runtime/config
- 全局：`window.bdms`、`window.securitySDK`
- `securitySDK.secureProxy`：`nativeXMLHttpRequestOpen` / `Send` / `nativeFetch`（代理原生请求）
- `securitySDK.cryptoSDK`：`sign` / `pureSign` / `setSignValue*`（偏 Cookie/证书链路，**不是**直接给你业务 `a_bogus` 字符串的稳定公开 API）

因此：**稳定拿业务签名的方式是「看已签名的请求」或「让 SDK 自己签完再发」**，而不是猜 `cryptoSDK.sign(url)` 的入参约定。

## 三条可行路径（按推荐顺序）

### 路径 A — 影刀拦截（推荐，对齐现有分工）

影刀在**已登录**的抖店后台里，对即将调用的接口做请求监听：

1. 打开发布页 `/ffa/g/create`（或触发一次真实 `getSchema`）。
2. 监听 URL 含 `/product/tproduct/getSchema`（以及后续 `addWithSchema`）的 XHR/Fetch。
3. 从**最终发出的 URL query**解析：
   - `msToken`
   - `a_bogus`
   - 顺带：`__token`、`verifyFp`/`fp`、`_bid`、`_lid`
4. 请求头如有 `x-secsdk-csrf-token` 一并带走。
5. **临近**调用本包 `client.set_risk_params(...)`，立刻跑同方法/同关键参数的 Python 请求。

注意：

- `a_bogus` 与「方法 + path + query 关键字段 + UA/环境」绑定；换 body 或换接口要重新采。
- `getSchema` 成功后若响应头带 `x-ms-token`，本包 `get_schema` 已会写回 `msToken`；**下一刀的 `a_bogus` 仍要新采**（或走路径 B/C 让浏览器再签一次）。

影刀伪代码（概念）：

```text
on XHR/Fetch request:
  if url contains "/product/tproduct/getSchema":
    q = parseQuery(url)
    emit { msToken: q.msToken, a_bogus: q.a_bogus, csrf: headers[...] }
```

### 路径 B — CDP / Playwright：页内代发（签名不出浏览器）

本仓已有 `browser/`（CDP → Cookie）。可扩展为：附着**已登录** Chrome，在页面上下文执行：

```js
// 概念：不导出 a_bogus，直接让 secureProxy 签完再发
const res = await fetch("/product/tproduct/getSchema?...", {
  method: "POST",
  credentials: "include",
  headers: { "content-type": "application/json", /* csrf 等 */ },
  body: JSON.stringify(schemaBody),
});
return await res.json();
```

或最小 hook 只采参数（JSReverser 建议的 Capture / `inject_hook`）：

```js
const _open = XMLHttpRequest.prototype.open;
XMLHttpRequest.prototype.open = function (m, u, ...r) {
  if (String(u).includes("a_bogus=") || String(u).includes("/getSchema")) {
    window.__lastSignedUrl = String(u);
  }
  return _open.call(this, m, u, ...r);
};
```

然后在页面上点一次会打 `getSchema` 的操作（或 `page.evaluate` 触发业务函数），读 `__lastSignedUrl` → 解析 query → `set_risk_params`。

前提：CDP 浏览器必须是**商家已登录态**；Cursor 内置未登录页只能看到 SDK 加载，采不到有效业务签。

### 路径 C — 纯算法重建（不推荐 / 本仓不做）

- `bdms.js` 无明文参数名，体积大、版本常变（当前观测 `1.0.1.20`）。
- 与环境指纹、Cookie、时间相关；维护成本高于影刀拦截。
- 与 `README` / `AGENTS.md` 分工冲突：本包只编排业务。

## 和现有代码的衔接

```text
影刀/CDP 采到当次 msToken + a_bogus
        │
        ▼
client.set_risk_params(ms_token=..., a_bogus=..., csrf_token=...)
        │
        ▼
ProductPublisher.get_schema / add_with_schema / batch_upload …
        │
        ▼
若响应头有 x-ms-token → 自动刷新 msToken（a_bogus 仍需下次再采或页内再签）
```

无风控参数时，上架流水线会在需签名步骤停住并写报告（见 `publish.pipeline`）；正式跑走 `applications` / `yingdao_publish.py` 并注入当次签或 `execute_js`。

## 探索时踩到的坑

1. **未登录**打开 create 会跳到 `/login/common`；SDK 仍在，但没有商家 Cookie，签出来也不能用于上架。
2. 在页面里 `fetch(cdn 脚本)` 可能 CORS 失败；用本机 HTTP 拉 `bdms.js` 可确认无明文 `a_bogus`。
3. 复用抓包里的旧 `a_bogus` → 常见 HTTP 200 **空包**（本包已按此诊断）。

## 建议的下一步（实现侧）

1. **影刀**：按路径 A 对 `getSchema` / `addWithSchema` 各采一次，注入后跑通干跑剩余步骤。
2. **可选**：在 `browser/` 增加「CDP 页内 fetch 代理」或「hook 导出 lastSignedQuery」，供无影刀时本地联调。
3. **逆向深挖**（仅学习）：JSReverser 对 create 页 `inject_hook` 采样后再追 `bdms` 调用栈；**不**作为上架主路径。
