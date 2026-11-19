"""用本机 Chrome 采集与 BI 站点一致的 deviceId。

为什么之前和页面里不一致？
    1. 旧实现在 about:blank 上加载 CDN 版 FingerprintJS，和站点自带的
       `/static/js/fp.esm-*.js` 不是同一套实现/版本。
    2. Playwright 默认用临时用户目录，和你日常 Chrome 配置（扩展、字体、
       已有 localStorage）不是同一个 profile，指纹必然不同。

正确做法
--------
1. 打开 `https://waai.ecbis.cn/?debug=off`（带官方关反调试参数）
2. 优先读 `localStorage.__ignore_device_id`（与 DevTools 里看到的一致）
3. 若还没有，则在**同源页面**里 import 站点自己的 fp.esm，按前端同样规则计算，
   并写回 localStorage

若要和你正在用的 Chrome 窗口完全一致：用 CDP 附着到该 Chrome
（`BIANJIE_CHROME_CDP`），不要新开临时配置。

第三方库
--------
- playwright：驱动本机 Chrome（channel=chrome）或 CDP 附着。
"""

from __future__ import annotations

import os
from pathlib import Path

# 与前端 index 包中的排除列表保持一致。
EXCLUDE_A = (
    "colorDepth,colorGamut,contrast,invertedColors,forcedColors,"
    "monochrome,screenFrame,screenResolution"
)
EXCLUDE_B = (
    "colorDepth,colorGamut,contrast,invertedColors,forcedColors,"
    "fontPreferences,monochrome,screenFrame,screenResolution"
)

SITE_ORIGIN = "https://waai.ecbis.cn"
SITE_ENTRY = f"{SITE_ORIGIN}/?debug=off"
STORAGE_KEY = "__ignore_device_id"
# 若站点发版改了哈希文件名，可在环境变量覆盖。
DEFAULT_FP_MODULE = "/static/js/fp.esm-aYV-DN2-.js"

# 在 BI 同源页面执行：先读 localStorage，没有再用站点 fp.esm 生成。
_COLLECT_FROM_SITE_JS = """
async ({ excludeA, excludeB, storageKey, fpModule }) => {
  const existing = (localStorage.getItem(storageKey) || '').trim();
  if (existing.includes(',')) {
    return { deviceId: existing, source: 'localStorage' };
  }

  const mod = await import(fpModule);
  const FingerprintJS = mod.default || mod;
  if (!FingerprintJS || typeof FingerprintJS.load !== 'function') {
    throw new Error('site FingerprintJS module invalid');
  }

  const agent = await FingerprintJS.load();
  const result = await agent.get();
  const components = { ...(result.components || {}) };

  if (components.canvas && components.canvas.value) {
    components.canvas = { ...components.canvas, value: { ...components.canvas.value, text: '' } };
  }
  if (components.webGlBasics && components.webGlBasics.value) {
    components.webGlBasics = {
      ...components.webGlBasics,
      value: { ...components.webGlBasics.value, rendererUnmasked: '' },
    };
  }
  if (components.fontPreferences && components.fontPreferences.value) {
    components.fontPreferences = {
      ...components.fontPreferences,
      value: { ...components.fontPreferences.value, min: '' },
    };
  }

  const hashWithExclude = (excludeCsv) => {
    const cloned = { ...components };
    for (const key of excludeCsv.split(',')) {
      delete cloned[key];
    }
    const hashed = FingerprintJS.hashComponents(cloned);
    return (hashed || '').toUpperCase();
  };

  const a = hashWithExclude(excludeA);
  const b = hashWithExclude(excludeB);
  if (!a || !b) throw new Error('device id hash empty');
  const deviceId = `${a},${b}`;
  try { localStorage.setItem(storageKey, deviceId); } catch (e) {}
  return { deviceId, source: 'site-fp' };
}
"""


def _fp_module_path() -> str:
    return os.getenv("BIANJIE_FP_MODULE", "").strip() or DEFAULT_FP_MODULE


def _persistent_profile_dir() -> Path | None:
    """可选持久化 Chrome 配置目录（仍不是你日常 Chrome，但比临时目录稳定）。"""
    raw = os.getenv("BIANJIE_CHROME_USER_DATA_DIR", "").strip()
    if raw:
        return Path(raw)
    # 默认不用系统登录配置（Chrome 已打开时会锁目录），用项目内独立目录。
    return Path(".bianjie_chrome_profile")


def _launch_or_attach(p, browser_id: str, *, headless: bool):
    """返回 (browser_or_context, mode)。

    mode:
      - "cdp"：附着已有 Chrome，关闭时不要 kill 浏览器
      - "persistent"：launch_persistent_context
      - "ephemeral"：临时 browser.launch
    """
    cdp = os.getenv("BIANJIE_CHROME_CDP", "").strip()
    if cdp and browser_id in {"chrome", "msedge", "chromium"}:
        return p.chromium.connect_over_cdp(cdp), "cdp"

    if browser_id == "chrome":
        profile = _persistent_profile_dir()
        if profile is not None:
            profile.mkdir(parents=True, exist_ok=True)
            # channel=chrome + user_data_dir：本机 Chrome + 可复用配置
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(profile.resolve()),
                channel="chrome",
                headless=headless,
            )
            return context, "persistent"
        browser = p.chromium.launch(channel="chrome", headless=headless)
        return browser, "ephemeral"

    if browser_id == "msedge":
        browser = p.chromium.launch(channel="msedge", headless=headless)
        return browser, "ephemeral"
    if browser_id == "chromium":
        browser = p.chromium.launch(headless=headless)
        return browser, "ephemeral"
    if browser_id == "firefox":
        browser = p.firefox.launch(headless=headless)
        return browser, "ephemeral"
    if browser_id == "webkit":
        browser = p.webkit.launch(headless=headless)
        return browser, "ephemeral"
    raise ValueError(f"unsupported browser for launch: {browser_id}")


def _new_page(target, mode: str):
    if mode == "persistent":
        # launch_persistent_context 本身就是 BrowserContext
        return target.new_page(), target
    if mode == "cdp":
        context = target.contexts[0] if target.contexts else target.new_context()
        return context.new_page(), target
    # ephemeral Browser
    return target.new_page(), target


def collect_device_id(browser: str = "chrome", *, headless: bool = True) -> str:
    """在 BI 站点同源环境下采集 deviceId，尽量与页面 DevTools 一致。

    环境变量：
      BIANJIE_CHROME_CDP          附着已运行 Chrome（最接近你手动检查的结果）
      BIANJIE_CHROME_USER_DATA_DIR 自定义持久化配置目录
      BIANJIE_FP_MODULE           站点 fp.esm 路径（发版变更时用）
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("缺少 playwright。请执行: pip install playwright") from exc

    from .device_store import normalize_browser

    browser_id = normalize_browser(browser)
    last_source = ""

    with sync_playwright() as p:
        try:
            target, mode = _launch_or_attach(p, browser_id, headless=headless)
        except Exception as exc:
            if browser_id == "chrome":
                raise RuntimeError(
                    "无法启动/附着本机 Google Chrome。"
                    "请确认已安装 Chrome；或用远程调试启动后设置 "
                    "BIANJIE_CHROME_CDP=http://127.0.0.1:9222。"
                    f" 原始错误: {exc}"
                ) from exc
            raise

        page = None
        try:
            page, owner = _new_page(target, mode)
            # 必须进站点源，localStorage 与 fp.esm 才和 DevTools 一致。
            page.goto(SITE_ENTRY, wait_until="domcontentloaded", timeout=60000)
            result = page.evaluate(
                _COLLECT_FROM_SITE_JS,
                {
                    "excludeA": EXCLUDE_A,
                    "excludeB": EXCLUDE_B,
                    "storageKey": STORAGE_KEY,
                    "fpModule": _fp_module_path(),
                },
            )
            device_id = (result or {}).get("deviceId")
            last_source = (result or {}).get("source") or ""
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if mode == "persistent":
                target.close()
            elif mode == "ephemeral":
                target.close()
            # cdp：不关闭用户浏览器

    if not isinstance(device_id, str) or "," not in device_id:
        raise RuntimeError(f"采集结果异常: {device_id!r}")
    # 把来源挂到返回值旁不够；调用方可看日志。这里仅返回 deviceId。
    os.environ["_BIANJIE_LAST_DEVICE_SOURCE"] = last_source
    return device_id.strip()


def ensure_device_id(
    *,
    explicit: str | None = None,
    machine: str | None = None,
    browser: str = "chrome",
    path: str | Path | None = None,
    headless: bool = True,
) -> str:
    """登录前确保有可用 deviceId：库里有就用，没有就自动采集并落库。

    流程：
        1. 若 BIANJIE_DEVICE_ID / explicit 有值 → 直接用
        2. 否则按 (machine, browser) 查 `.bianjie_devices.json`
        3. 没有记录 → 打开 BI 站点采集 → upsert 写入设备库 → 返回新指纹

    这样新电脑首次登录不必先手动跑 `device collect`。
    """
    from .device_store import (
        default_machine,
        normalize_browser,
        resolve_device_id,
        upsert_device,
    )

    browser_id = normalize_browser(browser)
    machine_id = (machine or default_machine()).strip()

    try:
        return resolve_device_id(
            explicit=explicit,
            machine=machine_id,
            browser=browser_id,
            path=path,
        )
    except LookupError:
        # 当前设备尚未落库：先采集再登录。
        device_id = collect_device_id(browser_id, headless=headless)
        source = os.getenv("_BIANJIE_LAST_DEVICE_SOURCE", "auto-collect")
        upsert_device(
            device_id=device_id,
            machine=machine_id,
            browser=browser_id,
            source=source,
            path=path,
        )
        return device_id
