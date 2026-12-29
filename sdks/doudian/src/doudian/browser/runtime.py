# -*- coding: utf-8 -*-
"""上架用浏览器运行时：同步日常登录态 → 自动化 profile 拉起 Chrome（含 CDP）。

为什么
------
Chrome 136+ 对**默认 User Data** 禁用 DevTools（含 Playwright
``remote-debugging-pipe``），不能直接 ``launch_persistent_context`` 日常目录。

做法：首次（或显式强制）把日常 ``Default`` 拷到 ``.chrome_automation_profile``，
再启动独立的自动化 Chrome，并带 ``--remote-debugging-port``（与
``CHROME_CDP`` 对齐），供蜂鸟换票等 ``connect_over_cdp`` 附着同一进程。
登录态写在该目录里，**下次应复用**，不要每次强制从日常 Chrome 覆盖。

同步开关 ``DOUDIAN_CHROME_SYNC_PROFILE``：
- 默认 / ``0``：仅当自动化目录尚无 ``Default`` 时同步一次
- ``1``：仅在新启动 Chrome 时强制覆盖（会丢掉 profile 内已保存的登录，仅在要「重新灌日常态」时用）

降低「被控制」指纹（默认开启）
------------------------------
Playwright 默认会带 ``--enable-automation``。上架启动时：

- ``ignore_default_args`` 去掉 ``--enable-automation`` / ``--no-sandbox``
- 注入脚本弱化 ``navigator.webdriver``

**不要**再加 ``--disable-blink-features=AutomationControlled``：
Chrome 会顶栏黄条提示「不受支持的命令行标记」。
可用 ``DOUDIAN_CHROME_STEALTH=0`` 关闭全部隐身相关处理。

约束
----
- 若要从日常同步：请先完全退出日常 Chrome
- 正常上架结束只释放 Playwright 连接，Chrome 和抖店标签保留给下一单

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读超时 / 隐身开关。
import os

# Path：profile。
from pathlib import Path

# urlsplit 按域名解析标签页，防止把其它业务的页面当成抖店。
from urllib.parse import urlsplit

# typing：摘要。
from typing import Any

# time.sleep 用于短暂等待 Chrome 初始化调试端口，避免连续空转探测。
import time

# 复用启动器对 Windows 文件句柄和 Chrome 进程的联合检查。
from taskhub_browser import launch
from taskhub_browser.cdp import default_chrome_user_data_dir
from taskhub_browser.launch import (
    ChromeLaunchError,
    ensure_chrome_cdp,
    find_chrome_executable,
    parse_cdp_port,
    probe_cdp,
)
from taskhub_browser.profile_sync import (
    ProfileSyncError,
    automation_user_data_dir,
    sync_daily_default_profile,
)
from taskhub_core.runlog import get_logger

from ..client import (
    DEFAULT_API_BASE,
    DEFAULT_DOMAIN,
    DEFAULT_SESSION_PATH,
)
from ..session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    write_session_payload,
)
from .login import (
    DEFAULT_HOME_URL,
    BrowserLoginError,
    resolve_cdp_url,
    resolve_home_url,
)

__all__ = [
    "DoudianPublishBrowser",
    "stealth_enabled",
    "build_persistent_launch_kwargs",
    "STEALTH_INIT_SCRIPT",
]

# 在每个新文档加载前执行：去掉最醒目的 webdriver 标记
STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {
  get: () => undefined,
  configurable: true,
});
"""


def stealth_enabled() -> bool:
    """是否启用降低自动化指纹；默认开，``DOUDIAN_CHROME_STEALTH=0`` 关闭。"""
    raw = (os.getenv("DOUDIAN_CHROME_STEALTH") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def build_persistent_launch_kwargs(
    *,
    user_data_dir: str | Path,
    headless: bool = False,
    chrome_exe: str | Path | None = None,
    stealth: bool | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """拼 ``launch_persistent_context`` 参数（含反「被控制」相关开关）。

    默认带 ``--remote-debugging-port``（来自 ``resolve_cdp_url``），
    供蜂鸟换票等 ``connect_over_cdp`` 附着**同一**自动化 Chrome。
    """
    use_stealth = stealth_enabled() if stealth is None else bool(stealth)
    profile = Path(user_data_dir)
    cdp = resolve_cdp_url(cdp_url)
    port = parse_cdp_port(cdp)

    # 基础参数：稳定打开 Default；关掉崩溃恢复气泡以免挡住登录；
    # 暴露 CDP 口，与全项目 CHROME_CDP 对齐。
    args = [
        "--profile-directory=Default",
        f"--remote-debugging-port={port}",
        "--disable-popup-blocking",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    # Playwright 默认会塞 --no-sandbox，Chrome 顶栏会提示
    # 「不受支持的命令行标记：--no-sandbox」；一律忽略该默认参数。
    ignore_default_args: list[str] = ["--no-sandbox"]
    if use_stealth:
        # 去掉 Playwright 默认的「正被自动化控制」相关开关（可消掉被控提示）
        # 注意：不要加 --disable-blink-features=AutomationControlled，
        # 否则 Chrome 顶栏黄条「不受支持的命令行标记」。
        ignore_default_args.extend(
            [
                "--enable-automation",
                "--enable-blink-features=IdleDetection",
            ]
        )
        args.append("--disable-infobars")

    kwargs: dict[str, Any] = {
        "user_data_dir": str(profile.resolve()),
        "headless": bool(headless),
        "args": args,
        "viewport": None,
        "timeout": 120_000,
        # 启用 Chromium 沙箱：等同不传 --no-sandbox，去掉顶栏黄条
        "chromium_sandbox": True,
        # 保留语言等由 profile 自身决定，更接近人工环境
        "locale": None,
    }
    if ignore_default_args:
        kwargs["ignore_default_args"] = ignore_default_args
    if chrome_exe is not None and str(chrome_exe).strip():
        kwargs["executable_path"] = str(chrome_exe)
    else:
        kwargs["channel"] = "chrome"
    return kwargs


class DoudianPublishBrowser:
    """在统一自动化 Chrome 中取用抖店标签，任务结束释放连接。"""

    def __init__(
        self,
        *,
        user_data_dir: str | Path | None = None,
        home_url: str | None = None,
        headless: bool = False,
        sync_from_daily: bool = True,
    ) -> None:
        # 默认走自动化目录（非 Chrome 默认路径），避免 DevTools 被拒
        self.user_data_dir = (
            Path(user_data_dir)
            if user_data_dir is not None and str(user_data_dir).strip()
            else automation_user_data_dir()
        )
        # 默认商家后台：ffa/mshop/homepage/index（可用 DOUDIAN_HOME_URL 覆盖）
        self.home_url = resolve_home_url(home_url)
        self.headless = headless
        self.sync_from_daily = sync_from_daily
        self._pw: Any = None
        self._context: Any = None
        self._page: Any = None
        self._browser_cdp: Any = None  # connect_over_cdp 时持有 browser，close 时断开
        self._attached_via_cdp = False
        self.cdp_url = resolve_cdp_url()
        self._last_sync: dict[str, Any] | None = None

    @property
    def page(self) -> Any:
        if self._page is None:
            raise BrowserLoginError("浏览器尚未 open()")
        return self._page

    @property
    def context(self) -> Any:
        if self._context is None:
            raise BrowserLoginError("浏览器尚未 open()")
        return self._context

    def open(self) -> "DoudianPublishBrowser":
        """同步日常登录态（可选）并拉起自动化 Chrome。"""
        log = get_logger("doudian.browser.runtime")
        profile = Path(self.user_data_dir)

        cdp = self.cdp_url = resolve_cdp_url()
        # 先附着已启动的统一 Chrome，避免同步 profile 时触碰运行中的登录态。
        if probe_cdp(cdp):
            log.info("步骤:复用已启动的抖店自动化 Chrome cdp=%s", cdp)
            return self._open_via_cdp(cdp)

        # 异常退出可能留下未占用的 lockfile。同步前先判断真实占用，避免覆盖
        # 正在启动的浏览器数据。等待期间只探测端口，不删锁、不结束其他任务。
        if launch._launch_profile_busy(profile, isolated=True):
            for _ in range(6):
                time.sleep(0.5)
                if probe_cdp(cdp, timeout_sec=0.3):
                    return self._open_via_cdp(cdp)
            if launch._launch_profile_busy(profile, isolated=True):
                raise BrowserLoginError(
                    f"自动化 Chrome 目录仍被占用或无法确认锁已释放，调试端口 {parse_cdp_port(cdp)} 未就绪"
                )

        daily = default_chrome_user_data_dir() if self.sync_from_daily else None
        if self.sync_from_daily and (daily is None or not (daily / "Default").is_dir()):
            # 新设备可能从未启动过日常 Chrome，直接使用自动化目录走正常登录。
            log.info("步骤:本机没有日常 Chrome Default，跳过同步并启动自动化 Chrome")
        elif self.sync_from_daily:
            try:
                self._last_sync = sync_daily_default_profile(profile)
            except ProfileSyncError as exc:
                raise BrowserLoginError(str(exc)) from exc
            log.info(
                "步骤:同步日常Chrome登录态 synced=%s dest=%s elapsed=%s",
                self._last_sync.get("synced"),
                self._last_sync.get("dest"),
                self._last_sync.get("elapsed_sec"),
            )

        if self.headless and launch._launch_profile_busy(profile, isolated=True):
            # 无头模式不经过公共启动器，需要单独复查同步期间是否出现新占用。
            if probe_cdp(cdp):
                return self._open_via_cdp(cdp)
            raise BrowserLoginError("自动化 Chrome 目录被占用，但统一 CDP 不可用")

        if not self.headless:
            try:
                # 独立进程不归 Playwright 管理，释放当前任务连接后仍能接下一单。
                ensure_chrome_cdp(
                    cdp, user_data_dir=profile, prefer_default_profile=False,
                )
            except ChromeLaunchError as exc:
                raise BrowserLoginError(str(exc)) from exc
            log.info("步骤:启动常驻抖店自动化 Chrome cdp=%s profile=%s", cdp, profile)
            return self._open_via_cdp(cdp)

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise BrowserLoginError(
                "缺少 playwright。请执行: pip install playwright"
            ) from exc

        exe = find_chrome_executable()
        use_stealth = stealth_enabled()
        port = parse_cdp_port(cdp)
        log.info(
            "步骤:拉起自动化Chrome(含日常登录拷贝) profile=%s chrome=%s stealth=%s cdp_port=%s",
            profile,
            exe or "(channel=chrome)",
            use_stealth,
            port,
        )

        self._pw = sync_playwright().start()
        try:
            profile.mkdir(parents=True, exist_ok=True)
            kwargs = build_persistent_launch_kwargs(
                user_data_dir=profile,
                headless=self.headless,
                chrome_exe=exe,
                stealth=use_stealth,
                cdp_url=cdp,
            )
            # locale=None 对 Playwright 无意义时去掉，避免传参报错
            if kwargs.get("locale") is None:
                kwargs.pop("locale", None)
            self._context = self._pw.chromium.launch_persistent_context(**kwargs)
            self._attached_via_cdp = False
            if use_stealth:
                # 每个 document 注入：弱化 webdriver；不替代人机行为
                self._context.add_init_script(STEALTH_INIT_SCRIPT)
        except Exception as exc:
            self.close()
            raise BrowserLoginError(
                f"无法打开自动化 Chrome（profile={profile}）: {exc}"
            ) from exc

        pages = list(self._context.pages)
        self._page = pages[0] if pages else self._context.new_page()
        return self

    def _select_cdp_page(self):
        """只复用抖店页或空标签，保留同窗其他业务正在使用的页面。"""
        pages = [page for page in self._context.pages if not page.is_closed()]
        home_host = urlsplit(self.home_url).hostname
        for page in pages:
            host = urlsplit(page.url).hostname
            if host and (host == home_host or host == "fxg.jinritemai.com" or host == "fxg-sso.jinritemai.com"):
                return page
        return next((page for page in pages if page.url == "about:blank"), None) or self._context.new_page()

    def _open_via_cdp(self, cdp: str) -> "DoudianPublishBrowser":
        """profile 已由带调试口的自动化 Chrome 占用时，CDP 附着复用。"""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise BrowserLoginError(
                "缺少 playwright。请执行: pip install playwright"
            ) from exc

        self._pw = sync_playwright().start()
        try:
            self._browser_cdp = self._pw.chromium.connect_over_cdp(cdp)
            contexts = list(self._browser_cdp.contexts or [])
            if not contexts:
                raise BrowserLoginError(
                    f"CDP {cdp!r} 无可用 context，请先打开自动化 Chrome 标签页。"
                )
            self._context = contexts[0]
            self._attached_via_cdp = True
            self._page = self._select_cdp_page()
        except BrowserLoginError:
            self.close()
            raise
        except Exception as exc:
            self.close()
            raise BrowserLoginError(f"附着自动化 CDP 失败 {cdp!r}: {exc}") from exc
        return self

    def close(self) -> None:
        # CDP 附着：只断开 Playwright，不关用户/自动化 Chrome 进程
        if self._attached_via_cdp:
            self._context = None
            self._browser_cdp = None
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:  # noqa: BLE001
                    pass
                self._pw = None
            self._page = None
            self._attached_via_cdp = False
            return

        if self._context is not None:
            try:
                self._context.close()
            except Exception:  # noqa: BLE001
                pass
            self._context = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
            self._pw = None
        self._page = None

    def __enter__(self) -> "DoudianPublishBrowser":
        return self.open()

    def __exit__(self, *args: Any) -> None:
        self.close()

    def collect_cookies(self) -> list[dict[str, Any]]:
        return [dict(c) for c in self.context.cookies()]

    def sync_session(
        self,
        session_path: str | Path | None = None,
        *,
        domain: str = DEFAULT_DOMAIN,
        api_base: str = DEFAULT_API_BASE,
    ) -> dict[str, Any]:
        path = (
            Path(session_path)
            if session_path is not None
            else DEFAULT_SESSION_PATH
        )
        try:
            payload = cookies_to_session_payload(
                self.collect_cookies(), domain=domain, api_base=api_base
            )
        except SessionImportError as exc:
            raise BrowserLoginError(str(exc)) from exc
        write_session_payload(payload, path)
        return payload

    def wait_until_logged_in(
        self,
        *,
        timeout_sec: float | None = None,
        poll_sec: float = 3,
        navigate: bool = True,
        session_path: str | Path | None = None,
        shop: str | None = None,
        switch_after: bool = True,
    ) -> dict[str, Any]:
        """打开商家后台并确保登录；实现见公共方法 ``auth.ensure_login``。

        上架等业务也可直接 ``from doudian import ensure_login``。
        """
        from .auth import ensure_login

        return ensure_login(
            self,
            shop=shop,
            timeout_sec=timeout_sec,
            poll_sec=poll_sec,
            navigate=navigate,
            session_path=session_path,
            switch_after=switch_after,
        )
