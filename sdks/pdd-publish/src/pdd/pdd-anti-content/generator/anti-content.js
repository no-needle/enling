"use strict";

/**
 * 拼多多商家后台 Anti-Content 生成器。
 *
 * 当前页面 commons.js 中的调用链：
 *   new (fbeZ.default)({ serverTime }).messagePack()
 * serverTime 来自 GET https://mms.pinduoduo.com/api/server/_stm。
 *
 * 本模块在 jsdom 中加载从当前站点脚本提取出的 fbeZ.factory.js，并调用其真实实现，
 * 因此生成结果与页面的加密/压缩/编码逻辑一致。
 */

const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const FACTORY_PATH = path.join(__dirname, "vendor", "fbeZ.factory.js");
const FACTORY_CODE = fs.readFileSync(FACTORY_PATH, "utf8");

const DEFAULT_USER_AGENT =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
  "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36";

const DEFAULT_URL = "https://mms.pinduoduo.com/goods/category?id=1";
const SERVER_TIME_URL = "https://mms.pinduoduo.com/api/server/_stm";

class AntiContentGenerator {
  constructor(options = {}) {
    this.userAgent = options.userAgent || DEFAULT_USER_AGENT;
    this.url = options.url || DEFAULT_URL;
    this._dom = null;
    this._window = null;
    this._constructor = null;
  }

  _ensureWindow() {
    if (this._dom) return;

    const dom = new JSDOM(
      '<!doctype html><html><body><canvas width="300" height="150"></canvas></body></html>',
      {
        url: this.url,
        userAgent: this.userAgent,
        pretendToBeVisual: true,
        runScripts: "outside-only",
      },
    );

    // fbeZ.factory.js 是站点 webpack bundle 里的模块工厂：
    //   fbeZ: function(module, exports, require) { ...; module.exports = innerBundle(...) }
    // 内层 webpack 只依赖浏览器全局对象；这里提供一个空的 8oxB require 占位。
    const script = `(function () {
      var module = { exports: {} };
      var exports = module.exports;
      var require = function () { return {}; };
      ${FACTORY_CODE}
      var outerFactory = module.exports;
      var innerModule = { exports: {} };
      outerFactory(innerModule, innerModule.exports, require);
      return innerModule.exports;
    })()`;

    const constructor = dom.window.eval(script);
    if (typeof constructor !== "function") {
      dom.window.close();
      throw new Error("fbeZ module did not export a constructor");
    }

    dom.window.__pddAntiContentCtor = constructor;
    this._dom = dom;
    this._window = dom.window;
    this._constructor = constructor;
  }

  /**
   * 生成用于请求头 Anti-Content 的字符串。
   * @param {number} [serverTime] 毫秒时间戳；建议传 _stm 返回的 server_time。
   * @returns {string}
   */
  generate(serverTime = Date.now()) {
    this._ensureWindow();

    const ts = Number(serverTime);
    if (!Number.isFinite(ts) || ts <= 0) {
      throw new TypeError(`invalid serverTime: ${serverTime}`);
    }

    const instance = new this._window.__pddAntiContentCtor({ serverTime: ts });
    const antiContent = instance.messagePack();
    if (typeof antiContent !== "string" || antiContent.length === 0) {
      throw new Error("fbeZ returned an empty anti-content value");
    }
    return antiContent;
  }

  /** 释放 jsdom 窗口，进程退出前可调用。 */
  close() {
    if (this._dom) {
      this._dom.window.close();
    }
    this._dom = null;
    this._window = null;
    this._constructor = null;
  }
}

/**
 * 获取拼多多服务器时间。失败时回退到本机时间。
 * @param {{ fetchImpl?: typeof fetch, timeoutMs?: number, fallback?: boolean }} [options]
 * @returns {Promise<number>}
 */
async function getServerTime(options = {}) {
  const fetchImpl = options.fetchImpl || fetch;
  const timeoutMs = options.timeoutMs || 10000;
  const fallback = options.fallback !== false;

  try {
    const response = await fetchImpl(SERVER_TIME_URL, {
      method: "GET",
      headers: {
        accept: "*/*",
        "content-type": "application/json; charset=utf-8",
      },
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    const serverTime = Number(data && data.server_time);
    if (!Number.isFinite(serverTime) || serverTime <= 0) {
      throw new Error("missing server_time");
    }
    return serverTime;
  } catch (error) {
    if (!fallback) throw error;
    return Date.now();
  }
}

/** 每次请求前重新生成，不要长期缓存。 */
async function makeAntiContent(options = {}) {
  const generator = options.generator || new AntiContentGenerator(options);
  const serverTime =
    options.serverTime !== undefined
      ? options.serverTime
      : await getServerTime(options);
  return {
    serverTime,
    antiContent: generator.generate(serverTime),
  };
}

module.exports = {
  AntiContentGenerator,
  getServerTime,
  makeAntiContent,
  DEFAULT_USER_AGENT,
  DEFAULT_URL,
  SERVER_TIME_URL,
};
