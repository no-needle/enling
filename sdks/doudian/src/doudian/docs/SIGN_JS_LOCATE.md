# msToken / a_bogus 对应 JS 定位

探索日期：2026-11-21；页面：`fxg.jinritemai.com`（登录页可观测 SDK；发布页需登录后 paths 不同）。
任务：`doudian-abogus-20261121`。

## 一句话

| 字段 | 生成位置 | 明文搜得到吗 |
|------|----------|--------------|
| **msToken** | `bdms` 调 `mssdk.bytedance.com` 换票 + 业务响应头 `x-ms-token` 刷新 | 接口 URL 里有；算法脚本里无字面量 |
| **a_bogus** | **`bdms.js` 内部**（`window.bdms.init` 之后挂钩 XHR/fetch 写入 query） | **没有**字面量 `a_bogus`（混淆） |

本仓仍**不实现**纯 Python 硬解；本文只标「代码在哪、怎么串起来」。

## 调用链（从页面到签名）

```text
页面 inline 脚本
  └─ window._SdkGlueInit({ bdms: { aid, pageId, paths, ... }, ... }, sdkInfo)
        │
        ├─ sdk-glue.js (1.0.0.66)
        │     加载 bdms.srcList → bdms.js
        │     case "bdms" / "mssdk" → window.bdms.init(options)
        │
        └─ bdms.js (1.0.1.20)   ★ a_bogus 计算体在这里（混淆）
              ├─ 按 options.paths.include 决定哪些 URL 要加签
              ├─ 请求 mssdk.bytedance.com 拿/刷 msToken
              └─ 挂钩 XMLHttpRequest / fetch，往匹配请求的 query 写入 msToken + a_bogus
```

旁路（**不是** a_bogus）：

- `secsdk-lastest.umd.js` → `x-secsdk-csrf-token`（CSRF）
- `securitySDK.cryptoSDK.sign` → Cookie/证书类签名，不是业务 `a_bogus` 稳定入口

## 脚本 URL（本页实抓）

| 角色 | URL |
|------|-----|
| 胶水加载器 | `https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/glue/1.0.0.66/sdk-glue.js` |
| **签名核心** | `https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/stable/1.0.1.20/bdms.js` |
| 备用 CDN | `https://lf-headquarters-speed.yhgfb-cn-static.com/obj/rc-client-security/web/stable/1.0.1.20/bdms.js` |
| CSRF | `https://lf*-cdn-tos.bytegoofy.com/obj/goofy/secsdk/secsdk-lastest.umd.js` |
| msToken 服务 | `https://mssdk.bytedance.com/web/common?ms_appid=4272&msToken=...` |
| | `https://mssdk.bytedance.com/web/r/token?ms_appid=4272&msToken=...` |

签名 JS 定位结论已写入本文；一次性探测脚本与本地 JS 缓存已清理，勿再往 `scripts/` 堆临时扫描产物。

## 页面如何 init（登录页 inline，实抓）

```js
window._SdkGlueInit({
  bdms: {
    aid: 4272,
    ddrt: 3,
    pageId: 47079,
    paths: { include: ["/ecomauth/loginv1/callback"] },  // 仅这些 path 加签
    track: { mode: 0 },
  },
  self: { aid: 4272, pageId: 47079 },
  verifyCenter: { /* 验证码 */ },
}, sdkInfo);
```

要点：

- `aid=4272` 与 `mssdk.bytedance.com?...ms_appid=4272` 一致。
- **`paths.include` 决定何时写 a_bogus**。登录页几乎只签登录回调；发布页 `/ffa/g/create` 登录后会有另一套 include（含 `/product/...`），需在已登录发布页再抓一份 inline。
- 导出面只有：`bdms.init`、`bdms.getReferer`（读 `window.__ac_referer`）。**没有**公开的 `get_a_bogus(url)`。

## sdk-glue 里与 mssdk 相关的片段（定位用）

`case"mssdk"` 把配置交给 **同一个** `bdms` 模块：

```js
case "mssdk":
  o = e.bdms;
  L({ aid: n.aid, paths: n.enablePathList, pageId: 1 }, o)
// → 最终 window.bdms.init(...)
```

加载器登记：

```js
bdms: {
  srcList: [
    "https://lf-c-flwb.bytetos.com/obj/rc-client-security/web/stable/" + bdmsVersion + "/bdms.js",
    // ...
  ],
  init: function (t) { return window.bdms.init(t); },
  isLoaded: function () { return !!window.bdms; },
}
```

版本常量：`bdmsVersion = "1.0.1.20"`，`sdkGlueVersion = "1.0.0.66"`。

## 在 bdms.js 里怎么继续挖（若要学逆向）

1. **不要**全文搜 `a_bogus`（0 命中）；在**已登录发布页**对匹配 `paths.include` 的请求做 XHR `open` hook，看 stack 是否落入 `bdms.js`。
2. 跟 `bdms.init` 入参里的 `paths` / `aid`，确认加签范围。
3. 字符串多半在自定义编码表 / 运行时解密；硬解成本高、版本一变就废。
4. JSReverser 建议下一阶段：`inject_hook`（Capture），不要一上来断点海。

## 和本包的关系

- 影刀 / CDP：拦截已带 `msToken`+`a_bogus` 的 URL → `set_risk_params`（见 `SIGN_DYNAMIC.md`、`scripts/yingdao_publish.py`）。
- 硬解 `bdms.js`：**可行但脆**，本仓不做。

## 待补证据（需商家已登录）

在 `/ffa/g/create` 再抓一份 `_SdkGlueInit({ bdms: { paths: { include: [...] }}})`，确认商品接口 path 列表是否包含：

- `/product/tproduct/getSchema`
- `/product/tproduct/addWithSchema`
- `/product/img/batchupload`
