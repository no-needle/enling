# 拼多多发布商品页 · Anti-Content 还原

## 结论

`get_signature` 请求头里的 `Anti-Content` 已还原为可独立运行的生成器：

```text
GET  /api/server/_stm                    -> { server_time }
new fbeZ({ serverTime }).messagePack()   -> Anti-Content
POST /galerie/business/get_signature
     body: {"bucket_tag":"mms-goods-image"}
     header: Anti-Content: <上一步结果>
```

- 生成入口在页面加载的 `commons.*.js` 的 `fbeZ` 模块（`new (fbeZ.default)({ serverTime }).messagePack()`）。
- `fbeZ` 内部使用 pako deflate 和自定义 base64 编码，把浏览器环境/时序采集数据打包成最终字符串；源码经过强混淆。
- 这里直接加载从当前站点脚本提取出的原始 `fbeZ` 模块，在 jsdom 浏览器上下文中执行，因此不需要手抄整套混淆算法，也能随 `serverTime` 实时生成。
- `serverTime` 来自 `GET https://mms.pinduoduo.com/api/server/_stm` 的 `server_time`（毫秒时间戳）；生成器也支持直接传入时间戳。

## 验证结果

- 从当前打开的“发布新商品”页面文件输入触发并捕获到真实签名请求：
  - `POST https://mms.pinduoduo.com/galerie/business/get_signature`
  - body：`{"bucket_tag":"mms-goods-image"}`
  - 请求头：`Anti-Content`（499 字符）
  - 为不污染草稿，测试时拦截了后续 `/v3/store_image` 请求，并清空了文件输入。
- 将提取的 `fbeZ` 模块放回当前页面执行，生成头后请求 `get_signature`：HTTP 200，`success: true`，返回签名。
- 最终 Node + jsdom 生成器直接从 Node 请求 `_stm`，生成 `Anti-Content` 后直连 `get_signature`：HTTP 200，`success: true`，返回 664 字符签名。见 `evidence/verification.json`。

## 目录

```text
generator/anti-content.js         JS 生成器（推荐入口）
generator/cli.js                  命令行（单次 / JSONL 常驻批处理）
generator/pdd_anti_content.py     Python 客户端（后台复用 Node worker）
generator/vendor/fbeZ.factory.js  从页面 commons 脚本提取的原始模块
tests/generator.test.js           本地生成测试（含实时 _stm）
tests/live-get-signature.test.js  可选真实验证（需要 PDD_COOKIE）
evidence/verification.json        脱敏后的验证记录
```

## JS 用法

```js
const {
  AntiContentGenerator,
  getServerTime,
} = require("./generator/anti-content");

const generator = new AntiContentGenerator();

async function getUploadSignature(cookie) {
  const serverTime = await getServerTime(); // GET /api/server/_stm
  const antiContent = generator.generate(serverTime); // 每次请求前生成

  const res = await fetch(
    "https://mms.pinduoduo.com/galerie/business/get_signature",
    {
      method: "POST",
      headers: {
        accept: "*/*",
        "content-type": "application/json",
        "anti-content": antiContent,
        cookie,
      },
      body: JSON.stringify({ bucket_tag: "mms-goods-image" }),
    },
  );

  const data = await res.json();
  if (!data.success) throw new Error(JSON.stringify(data));
  return data.result.signature;
}
```

注意：`bucket_tag` 与业务上传场景有关；商品主图上传捕获到的值是 `mms-goods-image`。换接口/场景时以实际抓包为准。

## 命令行

```bash
# 自动请求 _stm 并输出纯 Anti-Content 字符串（便于 subprocess 调用）
node generator/cli.js

# 输出 {"server_time":...,"anti_content":"..."}
node generator/cli.js --json

# 指定 server_time
node generator/cli.js --server-time 1797900458915

# JSONL 批处理：每行 {"server_time": 179...} 或 {}；每行返回一个 JSON 结果
node generator/cli.js --batch
```

常驻批处理会比每次重新启动 Node/jsdom 快很多。Python 客户端已经封装了这条 JSONL 通道。

## Python 用法

```python
from pdd_anti_content import AntiContentGenerator

with AntiContentGenerator() as gen:
    anti_content, server_time = gen.generate()
    # requests.post(..., headers={"Anti-Content": anti_content, ...})
```

然后把 `generator` 目录加入 `sys.path`。它通过 `node generator/cli.js --batch` 启动常驻 worker 并复用 jsdom。

## 测试

```bash
npm install
npm test

# 可选真实请求，Cookie 只从环境变量读取，不落盘
$env:PDD_COOKIE='完整 Cookie'
npm run test:live
```

## 接入批量上传时的注意事项

1. `Anti-Content` 是实时风控参数，每次调用 `get_signature` 前重新生成；不要缓存、复用旧值。
2. 请求头名在 HTTP 中大小写不敏感，页面实际发送的是 `Anti-Content`。
3. 上传页的 `get_signature` 请求体里只有 `bucket_tag`；`crawlerInfo` 只对站点风控接口清单中的接口附加，此接口不在该清单里。
4. 后续 `file.pinduoduo.com` 的 `store_image` 使用的是 `upload_sign`（由 `get_signature` 返回）与图片 multipart，不再需要 `Anti-Content`。
5. 如果站点更新了前端脚本（`commons.*.js` 哈希变化或 `fbeZ` 模块重构），需要用新版脚本重新提取 `generator/vendor/fbeZ.factory.js`。

## Docker 服务与部署文档

当前仓库的图片取签会自动使用本地常驻 Node worker；多个应用共用时可使用本项目的 HTTP Docker 服务。部署、接入、验证和排障步骤见：

- [DEPLOY.md](./DEPLOY.md)
- `docker compose up -d --build`（在本目录执行，详见部署文档）
- 应用侧只需设置 `PDD_ANTI_SERVICE_URL`，可选 `PDD_ANTI_SERVICE_TOKEN`

## 后续

下一步可以直接基于这个生成器接上图片上传三段式：`get_signature` → `get_endpoint` → `store_image`，再做批量队列、重试和图片预处理。当前交付聚焦在还原 `Anti-Content` 本身。
