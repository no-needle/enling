"use strict";

/**
 * 可选的真实验证：
 *   PowerShell:  $env:PDD_COOKIE='完整 Cookie'; npm run test:live
 *   bash:        PDD_COOKIE='完整 Cookie' npm run test:live
 *
 * 建议把 PDD_COOKIE 的内容从已登录浏览器复制到环境变量，不要写进仓库。
 */

const {
  AntiContentGenerator,
  getServerTime,
} = require("../generator/anti-content");

(async () => {
  const cookie = process.env.PDD_COOKIE;
  if (!cookie) {
    throw new Error("PDD_COOKIE is required for the live check");
  }

  const userAgent =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
    "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36";

  const serverTime = await getServerTime({ fallback: false });
  const generator = new AntiContentGenerator({ userAgent });
  const antiContent = generator.generate(serverTime);

  const response = await fetch(
    "https://mms.pinduoduo.com/galerie/business/get_signature",
    {
      method: "POST",
      headers: {
        accept: "*/*",
        "content-type": "application/json",
        "anti-content": antiContent,
        origin: "https://mms.pinduoduo.com",
        referer:
          "https://mms.pinduoduo.com/goods/category?id=209339761153&goods_id=1045185686137&type=add&sourcePage=goodsList",
        "user-agent": userAgent,
        cookie,
      },
      body: JSON.stringify({ bucket_tag: "mms-goods-image" }),
    },
  );

  const text = await response.text();
  let data = null;
  try {
    data = JSON.parse(text);
  } catch {
    // 保留下面统一的错误输出
  }

  if (
    !response.ok ||
    !data ||
    data.success !== true ||
    !data.result ||
    !data.result.signature
  ) {
    throw new Error(
      `get_signature failed: HTTP ${response.status} ${text.slice(0, 300)}`,
    );
  }

  console.log(
    JSON.stringify({
      ok: true,
      http_status: response.status,
      server_time: serverTime,
      anti_content_length: antiContent.length,
      anti_content_prefix: antiContent.slice(0, 24),
      signature_length: data.result.signature.length,
    }),
  );

  generator.close();
})().catch((error) => {
  console.error(String((error && error.stack) || error));
  process.exitCode = 1;
});
