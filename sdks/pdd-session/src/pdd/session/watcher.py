"""拼多多多账号 Cookie 守护：从已登录的 Chrome 定期把 Cookie 同步回 Session 文件。

本文件职责
----------
解决「账号在浏览器里活着，但本地 Session 文件是三天前的」这个具体问题：

1. 按账号配置的 CDP 地址（Chrome 调试端口）轮询拉取 ``pinduoduo.com`` 域 Cookie；
2. 与磁盘上已有 Session **合并**（浏览器可见的那部分 + 接口 ``Set-Cookie`` 新增的）；
3. 指纹没变就不写盘（不刷 revision、不动 mtime），变了立即原子落盘并更新索引；
4. 一个账号拉失败不影响其它账号（逐个 try，把原因记进索引的 ``last_error``）。

为什么要守护
------------
拼多多的 ``PASS_ID`` 会随浏览器活跃而滚动刷新。纯接口客户端自己不产生新值，
一旦本地文件里的旧值过期，就会在批量上架时集中报「登录态失效」。
浏览器里的登录态反而是最新的——所以让一个轻量进程持续「吸」过来最划算：
不用重新登录、不用碰人机校验，只是把浏览器已经拿到的 Cookie 抄一份。

相关知识点速览
--------------
- **CDP（Chrome DevTools Protocol）**：``http://127.0.0.1:9222/json`` 列出 target，
  ``Network.getAllCookies`` / ``Storage.getCookies`` 可读全量 Cookie。
  公共包 ``taskhub_browser.fetch_cookies_via_cdp`` 已把连接与解析封装好，这里只调它。
- **多账号 = 多 Chrome 实例**：一个 Chrome 进程只能登一个拼多多账号，
  所以要两个端口（例如 9222 / 9223），各自独立的 ``--user-data-dir``。
- **合并而非覆盖**：见 ``pdd/session/store.py::merge_cookies`` 的说明。

标准库依赖
----------
"""

from __future__ import annotations

# os：读 ``PDD_WATCH_INTERVAL_SEC`` 等默认值。
import os

# sys：CLI 模式下把进度打到 stderr（stdout 留给结果）。
import sys

# threading：守护循环 + 停止信号（Ctrl+C / 主线程收尾时用 Event 通知）。
import threading

# time：单调时钟计时，避免系统时间跳变导致间隔异常。
import time

# dataclass：一个账号的守护目标用不可变结构描述。
from dataclasses import dataclass, field

# pathlib：Session 文件路径。
from pathlib import Path

# typing：回调签名与返回结构标注。
from typing import Any, Callable, Iterable

from taskhub_browser import BrowserSessionError, fetch_cookies_via_cdp

from .import_cookies import SessionImportError
from .store import (
    STATUS_ACTIVE,
    STATUS_EXPIRED,
    STATUS_UNKNOWN,
    AccountStore,
    cookie_fingerprint,
    merge_cookies,
    normalize_alias,
)

__all__ = [
    "WatchTarget",
    "CookieWatcher",
    "parse_watch_targets",
    "DEFAULT_WATCH_INTERVAL_SEC",
]

# 默认轮询间隔（秒）。20 秒足够跟上 PASS_ID 的滚动节奏，又不至于把 Chrome 打满。
DEFAULT_WATCH_INTERVAL_SEC = 20.0


@dataclass
class WatchTarget:
    """一个账号 + 它对应的 Chrome 调试地址。"""

    alias: str
    cdp_url: str = ""
    shop_name: str = ""
    mall_id: str = ""

    def __post_init__(self) -> None:
        # 别名是主键，统一走归一化，避免 "哇爱 " 与 "哇爱" 变成两个账号。
        self.alias = normalize_alias(self.alias)
        self.cdp_url = (self.cdp_url or "").strip()


def parse_watch_targets(
    pairs: Iterable[str] | None,
    *,
    default_cdp: str = "",
) -> list[WatchTarget]:
    """解析 CLI 的 ``--account 别名=CDP`` 形式。

    容忍三种写法：
    - ``别名=http://127.0.0.1:9222``（完整 URL）
    - ``别名=9222``（只给端口，自动补 ``http://127.0.0.1:``）
    - ``别名``（用 ``default_cdp`` 或环境变量 ``PDD_CHROME_CDP``）
    """
    out: list[WatchTarget] = []
    for raw in pairs or []:
        text = (raw or "").strip()
        if not text:
            continue
        if "=" in text:
            alias, cdp = text.split("=", 1)
        else:
            alias, cdp = text, default_cdp
        cdp = cdp.strip()
        if cdp.isdigit():
            cdp = f"http://127.0.0.1:{cdp}"
        out.append(WatchTarget(alias=alias, cdp_url=cdp))
    return out


class CookieWatcher:
    """Cookie 守护进程：定时把浏览器 Cookie 同步进各账号的 Session 文件。

    典型用法::

        watcher = CookieWatcher(
            [WatchTarget("哇爱-旗舰店", "http://127.0.0.1:9222"),
             WatchTarget("哇爱-二店", "http://127.0.0.1:9223")],
            interval_sec=20,
        )
        watcher.run_forever()      # Ctrl+C 停
        # 或单轮： watcher.tick()
    """

    def __init__(
        self,
        targets: Iterable[WatchTarget],
        *,
        store: AccountStore | None = None,
        interval_sec: float | None = None,
        on_change: Callable[[str, int], None] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.targets = list(targets)
        self.store = store or AccountStore()
        if interval_sec is None:
            raw = (os.getenv("PDD_WATCH_INTERVAL_SEC") or "").strip()
            interval_sec = float(raw) if raw else DEFAULT_WATCH_INTERVAL_SEC
        self.interval_sec = max(1.0, float(interval_sec))
        # on_change(alias, cookie_count)：给上层挂告警/日志用，可选。
        self.on_change = on_change
        self.log = log or (lambda text: print(text, file=sys.stderr, flush=True))
        self._stop = threading.Event()
        # 每个账号上一次同步时的指纹，用来判断「这轮有没有变化」。
        self._fingerprints: dict[str, str] = {}
        self.rounds = 0

    # ------------------------------------------------------------ 单轮同步

    def sync_one(self, target: WatchTarget) -> dict[str, Any]:
        """同步一个账号。返回结构化的结果，**不抛异常**（由调用方汇总）。"""
        alias = target.alias
        cdp = target.cdp_url or (os.getenv("PDD_CHROME_CDP") or "").strip()
        if not cdp:
            reason = "未配置 CDP 地址（--account 别名=端口 或 PDD_CHROME_CDP）"
            self._record_failure(alias, reason)
            return {"alias": alias, "ok": False, "changed": False, "reason": reason}

        try:
            raw_cookies = fetch_cookies_via_cdp(cdp)
        except BrowserSessionError as exc:
            self._record_failure(alias, f"CDP 拉取失败: {exc}")
            return {"alias": alias, "ok": False, "changed": False, "reason": str(exc)}

        try:
            from .import_cookies import cookies_to_session_payload, filter_pdd_cookies

            pdd_cookies = filter_pdd_cookies(raw_cookies)
            if not pdd_cookies:
                reason = "浏览器里没有 pinduoduo.com 域 Cookie（该账号是否已登录？）"
                self._record_failure(alias, reason, status=STATUS_EXPIRED)
                return {"alias": alias, "ok": False, "changed": False, "reason": reason}
            payload = cookies_to_session_payload(pdd_cookies)
        except SessionImportError as exc:
            # 缺 PASS_ID 是明确的「没登录」，其它解析问题按未知处理。
            status = STATUS_EXPIRED if "PASS_ID" in str(exc) else STATUS_UNKNOWN
            self._record_failure(alias, str(exc), status=status)
            return {"alias": alias, "ok": False, "changed": False, "reason": str(exc)}

        # 与磁盘上的旧 Cookie 合并后算指纹：合并结果没变就不写盘。
        merged = self._merged_cookies(alias, payload.get("cookies") or [])
        fingerprint = cookie_fingerprint(merged)
        previous = self._fingerprints.get(alias)
        if previous is None:
            previous = self._stored_fingerprint(alias)
        self._fingerprints[alias] = fingerprint
        if fingerprint == previous:
            self.store.update_meta(alias, status=STATUS_ACTIVE, last_error="")
            return {
                "alias": alias,
                "ok": True,
                "changed": False,
                "cookie_count": len(merged),
            }

        payload["cookies"] = merged
        meta = self.store.write_payload(
            alias,
            payload,
            shop_name=target.shop_name or None,
            mall_id=target.mall_id or None,
            status=STATUS_ACTIVE,
            cdp_url=cdp,
            merge=True,
        )
        if self.on_change:
            try:
                self.on_change(alias, meta.cookie_count)
            except Exception:  # noqa: BLE001 — 回调异常不该弄死守护进程
                pass
        return {
            "alias": alias,
            "ok": True,
            "changed": True,
            "cookie_count": meta.cookie_count,
            "revision": meta.revision,
        }

    def tick(self) -> list[dict[str, Any]]:
        """对所有目标跑一轮。返回每账号的结果列表（顺序与 targets 一致）。"""
        self.rounds += 1
        results: list[dict[str, Any]] = []
        for target in self.targets:
            result = self.sync_one(target)
            results.append(result)
            if result.get("ok") and result.get("changed"):
                self.log(
                    f"[watch] {target.alias}: Cookie 已更新 "
                    f"({result.get('cookie_count')} 条)"
                )
            elif not result.get("ok"):
                self.log(f"[watch] {target.alias}: 同步失败 — {result.get('reason')}")
        return results

    def run_forever(self, *, stop_event: threading.Event | None = None) -> None:
        """守护循环，直到 ``stop()`` / Ctrl+C。

        注意：单轮里的异常已经被 ``sync_one`` 吞掉，这里再包一层是防
        「清理索引时磁盘只读」这类外围异常把进程打挂。
        """
        event = stop_event or self._stop
        if not self.targets:
            self.log("[watch] 没有任何账号目标，退出")
            return
        self.log(
            f"[watch] 守护 {len(self.targets)} 个账号，间隔 {self.interval_sec:g}s："
            + "、".join(t.alias for t in self.targets)
        )
        try:
            while not event.is_set():
                started = time.monotonic()
                try:
                    self.tick()
                except Exception as exc:  # noqa: BLE001 — 守护进程不能因为一轮失败就退出
                    self.log(f"[watch] 本轮异常（继续）: {type(exc).__name__}: {exc}")
                elapsed = time.monotonic() - started
                wait = max(0.5, self.interval_sec - elapsed)
                event.wait(wait)
        except KeyboardInterrupt:
            self.log("[watch] 收到 Ctrl+C，停止")

    def stop(self) -> None:
        """请求停止（线程安全，可被信号处理或其它线程调用）。"""
        self._stop.set()

    # --------------------------------------------------------------- 内部

    def _merged_cookies(self, alias: str, incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """与磁盘现有 Cookie 合并（读失败就当没有旧值）。"""
        try:
            existing = self.store.load_payload(alias).get("cookies") or []
        except (OSError, ValueError, FileNotFoundError):
            existing = []
        return merge_cookies(existing, incoming)

    def _stored_fingerprint(self, alias: str) -> str | None:
        """读磁盘现存 Cookie 的指纹（首轮没有内存指纹时用它做基线）。"""
        try:
            existing = self.store.load_payload(alias).get("cookies") or []
        except (OSError, ValueError, FileNotFoundError):
            return None
        if not existing:
            return None
        return cookie_fingerprint(existing)

    def _record_failure(
        self,
        alias: str,
        reason: str,
        *,
        status: str = STATUS_UNKNOWN,
    ) -> None:
        """把失败原因写进索引（不写 Session 文件，避免把 Cookie 写坏）。"""
        self._fingerprints.pop(alias, None)
        try:
            self.store.update_meta(alias, status=status, last_error=reason[:500])
        except OSError:
            return
