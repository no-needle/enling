"use strict";

/**
 * pdd-anti-content 的可选 HTTP 服务。
 *
 * 进程内保留一个 AntiContentGenerator/jsdom 实例，供多个应用/容器通过
 * HTTP 共享；每次 POST /generate 都生成新的 anti-content，不缓存结果。
 * 服务只负责生成请求头，不接收 Cookie，也不发起 get_signature 或图片上传。
 */

const http = require("node:http");
const {
  AntiContentGenerator,
  DEFAULT_URL,
  DEFAULT_USER_AGENT,
  getServerTime,
} = require("../generator/anti-content");

const HOST = process.env.PDD_ANTI_HOST || "0.0.0.0";
const PORT = Number(process.env.PDD_ANTI_PORT || "8080");
const SERVICE_TOKEN = process.env.PDD_ANTI_SERVICE_TOKEN || "";
const MAX_BODY_BYTES = 16 * 1024;

if (!Number.isInteger(PORT) || PORT < 1 || PORT > 65535) {
  throw new Error(`invalid PDD_ANTI_PORT: ${process.env.PDD_ANTI_PORT}`);
}

let generator = new AntiContentGenerator();

function sendJson(res, status, body) {
  const payload = Buffer.from(JSON.stringify(body), "utf8");
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "content-length": payload.length,
  });
  res.end(payload);
}

async function readJsonBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY_BYTES) {
      const error = new Error("body_too_large");
      error.statusCode = 413;
      throw error;
    }
    chunks.push(chunk);
  }
  const text = Buffer.concat(chunks).toString("utf8").trim();
  if (!text) return {};
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    const error = new Error("invalid_json");
    error.statusCode = 400;
    throw error;
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    const error = new Error("invalid_json_body");
    error.statusCode = 400;
    throw error;
  }
  return body;
}

function normalizeServerTime(value) {
  if (value === undefined || value === null) return undefined;
  const serverTime = Number(value);
  if (!Number.isFinite(serverTime) || serverTime <= 0) {
    const error = new Error("invalid_server_time");
    error.statusCode = 400;
    throw error;
  }
  return serverTime;
}

function authorized(req) {
  if (!SERVICE_TOKEN) return true;
  return String(req.headers["x-anti-token"] || "") === SERVICE_TOKEN;
}

async function handleRequest(req, res) {
  try {
    const url = new URL(req.url || "/", "http://127.0.0.1");
    if (req.method === "GET" && url.pathname === "/health") {
      sendJson(res, 200, { ok: true, service: "pdd-anti-content" });
      return;
    }
    if (req.method !== "POST" || url.pathname !== "/generate") {
      sendJson(res, 404, { ok: false, error: "not_found" });
      return;
    }
    if (!authorized(req)) {
      sendJson(res, 401, { ok: false, error: "unauthorized" });
      return;
    }

    const body = await readJsonBody(req);
    const requestedServerTime = normalizeServerTime(body.server_time);
    const serverTime =
      requestedServerTime !== undefined
        ? requestedServerTime
        : await getServerTime();

    let antiContent;
    try {
      antiContent = generator.generate(serverTime);
    } catch (error) {
      // jsdom 实例异常时重建一次，让后续请求不继承损坏状态。
      try {
        generator.close();
      } catch {
        // 清理旧实例失败不覆盖原始生成异常。
      }
      generator = new AntiContentGenerator();
      throw error;
    }

    sendJson(res, 200, {
      ok: true,
      anti_content: antiContent,
      server_time: serverTime,
      referer: DEFAULT_URL,
      user_agent: DEFAULT_USER_AGENT,
    });
  } catch (error) {
    const status =
      Number.isInteger(error && error.statusCode) && error.statusCode >= 400
        ? error.statusCode
        : 500;
    if (status >= 500) {
      console.error(
        `[pdd-anti-content] generate failed: ${(error && error.stack) || error}`,
      );
    }
    if (!res.headersSent) {
      sendJson(res, status, {
        ok: false,
        error:
          status >= 500
            ? "generation_failed"
            : String((error && error.message) || "bad_request"),
      });
    } else {
      res.end();
    }
  }
}

const server = http.createServer(handleRequest);
server.listen(PORT, HOST, () => {
  console.log(`pdd-anti-content service listening on ${HOST}:${PORT}`);
});

let shuttingDown = false;
function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  console.log(`pdd-anti-content received ${signal}, shutting down`);
  server.close(() => {
    try {
      generator.close();
    } finally {
      process.exit(0);
    }
  });
  // 防止长连接拖住退出；超时后由容器运行时回收。
  setTimeout(() => process.exit(1), 10000).unref();
}

process.on("SIGTERM", () => shutdown("SIGTERM"));
process.on("SIGINT", () => shutdown("SIGINT"));
