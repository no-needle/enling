# -*- coding: utf-8 -*-
"""拼多多详情图 ``file_id`` 有界并发登记。

为什么需要这个模块
------------------
详情图保存前要逐张调 ``POST /garner/mms/file/create`` 拿 ``file_id``。原实现
在 ``build_draft_from_task_params`` 里用 ``for url in detail_urls`` 串行调用，
而 ``PddClient`` 默认每次请求随机等 3~5 秒；11 张详情图实测会占约 91 秒，且
整段都在保存商品的关键路径上。

这里提供一个有界并发登记池：

- 默认并发 ``1``（``PDD_FILE_ID_CONCURRENCY``，1~4；1 走主流程串行登记，
  2~4 才启用本线程池），先小流量验证；
- 每个任务使用独立 ``PddClient`` / ``requests.Session``，不跨线程共享 Session；
- 所有登记请求和主线程的请求共享同一个 ``SharedRequestGate``，按账号统一节拍；
- 单张失败只记录；但**连续 3 次失败**会置 ``aborted=True`` 并停止后续登记，
  调用方（pipeline）据此把本次上架判为失败，并由 Worker 回写飞书「数据异常」；
- 返回的 ``file_ids`` 按输入 URL 首次出现的顺序排列，调用方再用 URL 取 ``file_id``，
  因此不会改乱详情图顺序。

测试店升级到 3 并发前，应先看 ``failures`` / 日志里是否出现 40002、54001。
"""

from __future__ import annotations

# concurrent.futures：用固定大小线程池并发登记；as_completed 收集完成项但最终按 URL 原序组装结果。
import concurrent.futures

# os：读 PDD_FILE_ID_CONCURRENCY 等环境变量。
import os

# threading：统一限流闸门的互斥锁。
import threading

# time：限流节拍与登记耗时统计。
import time

# dataclasses：结果对象，便于报告和单测读取。
from dataclasses import dataclass, field

# typing：类型标注。
from typing import Any, Callable, Sequence

# requests.cookies：重建独立 Session 的 Cookie 罐；不共享主客户端的可变 CookieJar。
from requests.cookies import RequestsCookieJar, create_cookie

from taskhub_core.runlog import get_logger
from ..client import PddClient
from ..galerie import GalerieError, PddGalerie

logger = get_logger("pdd.publish.file_id_registry")

# 2026-12-16 生产日志：2 并发 + 3s 启动间隔时 17 张详情图全部 40002
# （操作太过频繁），且客户端内部重试把整段拖到 243s。因此默认退回
# **1 并发**（主流程走原有串行登记路径）；2 并发仅作为验证后的显式开启项，
# 并且默认启动间隔提高到 6s，仍遇到频控时由熔断器快速停止后续请求。
DEFAULT_CONCURRENCY = 1
DEFAULT_MIN_INTERVAL_MS = 6000
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 4
MIN_INTERVAL_MS = 0
MAX_INTERVAL_MS = 15000
# 连续失败熔断阈值（2026-12-19）：任一原因连续登记失败 3 次就停止本次上架，
# 不再把后续详情图全部打一遍（生产日志里 17 张连续 40002 耗了 396 秒）。
FILE_ID_FAILURE_ABORT_THRESHOLD = 3


def _env_int(name: str, default: int, *, low: int, high: int) -> int:
    """读取一个整数环境变量并夹到合法范围；配置写错时回退默认值。"""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


def resolve_file_id_concurrency() -> int:
    """登记并发度：默认 1（串行兜底）；只有验证过频控阈值后才显式调高。"""
    return _env_int(
        "PDD_FILE_ID_CONCURRENCY",
        DEFAULT_CONCURRENCY,
        low=MIN_CONCURRENCY,
        high=MAX_CONCURRENCY,
    )


def resolve_file_id_interval_ms() -> int:
    """账号级登记节拍（毫秒）。

    优先 ``PDD_FILE_ID_MIN_INTERVAL_MS``；未设置时沿用全局请求随机区间的下界
    ``PDD_REQUEST_DELAY_MIN_MS``；都没有时使用 6000ms（2026-12-16 实测 3s 会
    触发 file/create 的 40002，先把默认值调保守）。这是**所有登记线程和主线程
    共享**的请求启动间隔，不是每个线程各自 sleep。
    """
    raw = (os.getenv("PDD_FILE_ID_MIN_INTERVAL_MS") or "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = DEFAULT_MIN_INTERVAL_MS
    else:
        fallback = (os.getenv("PDD_REQUEST_DELAY_MIN_MS") or "").strip()
        try:
            value = int(fallback) if fallback else DEFAULT_MIN_INTERVAL_MS
        except ValueError:
            value = DEFAULT_MIN_INTERVAL_MS
    return max(MIN_INTERVAL_MS, min(MAX_INTERVAL_MS, value))


class SharedRequestGate:
    """账号级统一起跑节拍。

    只限制请求的**启动时间间隔**，不在请求进行中占锁，因此网络等待可以重叠；
    锁内只计算/预订下一个可启动时刻，睡眠在锁外完成，不会把并发变成串行。
    由主客户端与登记线程共享，避免“线程池 2 路 + 主线程 1 路”各自节流导致
    对平台的实际请求频率翻倍。
    """

    def __init__(self, min_interval_ms: int) -> None:
        self.min_interval_ms = max(0, int(min_interval_ms))
        self._lock = threading.Lock()
        self._next_start = 0.0

    def wait(self) -> None:
        if self.min_interval_ms <= 0:
            return
        interval_sec = self.min_interval_ms / 1000.0
        with self._lock:
            now = time.monotonic()
            scheduled = max(now, self._next_start)
            self._next_start = scheduled + interval_sec
            delay = scheduled - now
        if delay > 0:
            time.sleep(delay)


@dataclass
class FileIdRegistrationResult:
    """一次批量登记的结果。``file_ids`` 的键按输入 URL 首次出现顺序排列。"""

    file_ids: dict[str, int] = field(default_factory=dict)
    failures: list[dict[str, Any]] = field(default_factory=list)
    requested: int = 0
    unique: int = 0
    concurrency: int = 1
    interval_ms: int = 0
    duration_sec: float = 0.0
    started_at: str = ""
    finished_at: str = ""
    aborted: bool = False
    abort_reason: str | None = None


class _ClientSnapshot:
    """从主客户端拷贝出只用于只读请求的不可变快照，供每个工作线程重建独立 Session。"""

    def __init__(self, client: PddClient) -> None:
        # 先在主线程遍历 CookieJar 并转成普通列表；工作线程不再碰主客户端/Harness。
        self.cookies: list[dict[str, Any]] = []
        for cookie in client.session.cookies:
            self.cookies.append(
                {
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain or "",
                    "path": cookie.path or "/",
                    "secure": bool(cookie.secure),
                    "expires": cookie.expires,
                }
            )
        self.domain = client.domain
        self.api_base = client.api_base
        self.timeout = client.timeout
        self.anti_content = getattr(client, "_anti_content", None)
        self.anti_headers = dict(getattr(client, "_anti_headers", {}) or {})

    def new_cookie_jar(self) -> RequestsCookieJar:
        jar = RequestsCookieJar()
        for spec in self.cookies:
            jar.set_cookie(
                create_cookie(
                    name=spec["name"],
                    value=spec["value"],
                    domain=spec["domain"],
                    path=spec["path"],
                    secure=spec["secure"],
                    expires=spec["expires"],
                )
            )
        return jar


def _build_worker_client(snapshot: _ClientSnapshot, gate: SharedRequestGate) -> PddClient:
    """为一个线程构造独立客户端：独立 Session、只读、不落盘、不并发采 anti-content。"""
    cli = PddClient(
        domain=snapshot.domain,
        api_base=snapshot.api_base,
        timeout=snapshot.timeout,
        min_interval_ms=0,
        delay_range_ms=(0, 0),
        auto_persist=False,
    )
    # 构造函数会按 PDD_ACCOUNT 环境变量绑定账号存储；登记线程只读请求，显式解绑，
    # 防止 _touch_checked / _note_expired 并发写 accounts.json 或 Session 文件。
    cli._store = None
    cli.account = None
    cli.session_path = None
    cli.session.cookies = snapshot.new_cookie_jar()
    cli.set_anti_content(snapshot.anti_content)
    cli._anti_headers = dict(snapshot.anti_headers)
    cli._request_gate = gate
    # 重试时不从 CDP 重新采集 anti-content：多线程同时驱动同一个浏览器会互相打架，
    # 这里沿用主线程开始时拿到的快照；采集失败也只影响本张的重试。
    cli._disable_anti_refresh = True
    # 关闭客户端内部 4 次重试（0/2/5/12s）：并发登记时每个失败都各自重试会
    # 把 40002 放大成 17×4 次请求，日志实测拖了 243s。这里让首轮错误立刻返回，
    # 由登记池统一做频控熔断；需要重试时由调用方显式降并发/拉间隔后重跑。
    cli.retry_backoff_ms = ()
    return cli


def _error_code(exc: BaseException) -> Any:
    """`PddGalerie` 会把底层异常包一层，码可能在异常本身或 __cause__ 上。"""
    for item in (exc, getattr(exc, "__cause__", None)):
        if item is None:
            continue
        code = getattr(item, "code", None)
        if code is not None:
            return code
    return None


class FileIdRegistrationJob:
    """在后台登记一批详情图 URL 的 ``file_id``。

    典型用法（pipeline）::

        job = FileIdRegistrationJob(detail_urls, cli)
        job.start()          # 立刻开始并发登记，并把主客户端挂到统一节拍闸门
        ...                  # 期间主线程继续 create_new / 白底图登记
        result = job.wait()  # 等待全部结束，恢复主客户端原节流策略
        mapping = result.file_ids
    """

    def __init__(
        self,
        urls: Sequence[str],
        client: PddClient,
        *,
        concurrency: int | None = None,
        min_interval_ms: int | None = None,
        register_fn: Callable[[PddClient, str], int | None] | None = None,
    ) -> None:
        self._urls = [str(u or "").strip() for u in (urls or []) if str(u or "").strip()]
        self._unique_urls: list[str] = []
        seen: set[str] = set()
        for url in self._urls:
            if url not in seen:
                seen.add(url)
                self._unique_urls.append(url)

        self._client = client
        self.concurrency = (
            resolve_file_id_concurrency()
            if concurrency is None
            else max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, int(concurrency)))
        )
        self.min_interval_ms = (
            resolve_file_id_interval_ms()
            if min_interval_ms is None
            else max(MIN_INTERVAL_MS, min(MAX_INTERVAL_MS, int(min_interval_ms)))
        )
        # register_fn 仅用于单测注入；正式路径使用 PddGalerie.create_file_id。
        self._register_fn = register_fn

        self._snapshot: _ClientSnapshot | None = None
        self.gate: SharedRequestGate | None = None
        self._previous_main_gate: Any = None
        self._had_gate_attr = False
        self._pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._futures: dict[concurrent.futures.Future, str] = {}
        self._started = False
        self._closed = False
        self._result: FileIdRegistrationResult | None = None
        self._start_mono = 0.0
        self._started_at = ""
        # 连续失败熔断：连续 3 次登记失败（不限错误码）就停止后续 URL，
        # 并把整单上架判失败，由调用方回写飞书「数据异常」。
        self._abort_event = threading.Event()
        self._streak_lock = threading.Lock()
        self._failure_streak = 0
        self._abort_reason: str | None = None

    def start(self) -> "FileIdRegistrationJob":
        """启动后台登记（非阻塞）。重复调用无副作用。"""
        if self._started or self._closed:
            return self
        self._started = True
        self._started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self._start_mono = time.monotonic()

        if not self._unique_urls:
            self._result = FileIdRegistrationResult(
                requested=len(self._urls),
                unique=0,
                concurrency=self.concurrency,
                interval_ms=self.min_interval_ms,
                started_at=self._started_at,
                finished_at=self._started_at,
            )
            return self

        self._snapshot = _ClientSnapshot(self._client)
        self.gate = SharedRequestGate(self.min_interval_ms)
        # 统一节拍：登记期间主客户端的 mms 请求也过同一个闸门；登记结束/关闭时恢复。
        self._had_gate_attr = hasattr(self._client, "_request_gate")
        self._previous_main_gate = getattr(self._client, "_request_gate", None)
        self._client._request_gate = self.gate

        workers = max(1, min(self.concurrency, len(self._unique_urls)))
        try:
            self._pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=workers,
                thread_name_prefix="pdd-fileid",
            )
            logger.info(
                "步骤:详情图 file_id 并发登记开始 requested=%s unique=%s concurrency=%s interval_ms=%s",
                len(self._urls),
                len(self._unique_urls),
                workers,
                self.min_interval_ms,
            )
            for url in self._unique_urls:
                fut = self._pool.submit(self._register_one, url)
                self._futures[fut] = url
        except Exception:
            # 启动半途失败时不能把限流闸门泄漏在主客户端上；让调用方回退串行路径。
            self._restore_main_gate()
            if self._pool is not None:
                self._pool.shutdown(wait=False, cancel_futures=True)
            self._closed = True
            raise
        return self

    def _register_one(self, url: str) -> dict[str, Any]:
        """单个 URL 的登记任务；异常转换成失败记录，连续失败达到阈值则熔断。"""
        assert self._snapshot is not None and self.gate is not None
        if self._abort_event.is_set():
            return {
                "url": url,
                "file_id": None,
                "error": "已检测到连续登记失败，停止后续 file_id 登记",
                "error_code": "FILE_ID_ABORTED",
            }
        try:
            if self._register_fn is not None:
                fid = self._register_fn(self._client, url)
            else:
                cli = _build_worker_client(self._snapshot, self.gate)
                fid = PddGalerie(cli).create_file_id(url)
            if not fid:
                raise GalerieError("create_file_id 未返回有效 file_id", body={})
            # 成功就清零连续失败计数（仅当熔断尚未触发）。
            with self._streak_lock:
                if not self._abort_event.is_set():
                    self._failure_streak = 0
            return {"url": url, "file_id": int(fid), "error": None, "error_code": None}
        except Exception as exc:  # noqa: BLE001 — 单张失败先记录，连续 3 次才熔断
            code = _error_code(exc)
            message = f"{type(exc).__name__}: {exc}"
            with self._streak_lock:
                self._failure_streak += 1
                streak = self._failure_streak
                if (
                    streak >= FILE_ID_FAILURE_ABORT_THRESHOLD
                    and not self._abort_event.is_set()
                ):
                    self._abort_event.set()
                    self._abort_reason = (
                        f"连续 {streak} 次详情图 file_id 登记失败"
                        f"（最近 code={code}: {message[:160]}），停止后续登记"
                    )
                    logger.warning(
                        "步骤:详情图 file_id 连续 %d 次登记失败，熔断停止后续登记 code=%s",
                        streak,
                        code,
                    )
            logger.warning(
                "步骤:详情图 file_id 登记失败 url=...%s code=%s 连续失败=%d/%d %s",
                url[-48:],
                code,
                streak,
                FILE_ID_FAILURE_ABORT_THRESHOLD,
                message[:300],
            )
            return {"url": url, "file_id": None, "error": message, "error_code": code}

    def _restore_main_gate(self) -> None:
        if self._had_gate_attr:
            self._client._request_gate = self._previous_main_gate
        else:
            try:
                delattr(self._client, "_request_gate")
            except AttributeError:
                pass

    def wait(self) -> FileIdRegistrationResult:
        """等待本批登记结束并返回结果；重复调用返回同一结果。"""
        if self._result is not None:
            return self._result
        if not self._started:
            self.start()

        outcomes: dict[str, dict[str, Any]] = {}
        try:
            for fut in concurrent.futures.as_completed(list(self._futures)):
                url = self._futures[fut]
                try:
                    outcomes[url] = fut.result()
                except Exception as exc:  # noqa: BLE001 — 兜底：线程内部异常也不拖垮整单
                    outcomes[url] = {
                        "url": url,
                        "file_id": None,
                        "error": f"{type(exc).__name__}: {exc}",
                        "error_code": _error_code(exc),
                    }
        finally:
            self._restore_main_gate()
            if self._pool is not None:
                self._pool.shutdown(wait=True)

        file_ids: dict[str, int] = {}
        failures: list[dict[str, Any]] = []
        # 按输入 URL 的首次出现顺序组装，保证调用方按 URL 取值时稳定、可预期。
        for url in self._unique_urls:
            item = outcomes.get(url) or {
                "url": url, "file_id": None, "error": "登记任务未返回结果", "error_code": None
            }
            if item.get("file_id"):
                file_ids[url] = int(item["file_id"])
            else:
                failures.append(
                    {
                        "url": url,
                        "error": item.get("error") or "未知错误",
                        "error_code": item.get("error_code"),
                    }
                )

        duration = round(time.monotonic() - self._start_mono, 3)
        self._result = FileIdRegistrationResult(
            file_ids=file_ids,
            failures=failures,
            requested=len(self._urls),
            unique=len(self._unique_urls),
            concurrency=self.concurrency,
            interval_ms=self.min_interval_ms,
            duration_sec=duration,
            started_at=self._started_at,
            finished_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            aborted=self._abort_event.is_set(),
            abort_reason=self._abort_reason,
        )
        logger.info(
            "步骤:详情图 file_id 并发登记结束 requested=%s unique=%s registered=%s failed=%s "
            "concurrency=%s interval_ms=%s aborted=%s 耗时=%.1fs",
            self._result.requested,
            self._result.unique,
            len(file_ids),
            len(failures),
            self.concurrency,
            self.min_interval_ms,
            self._result.aborted,
            duration,
        )
        return self._result

    def close(self) -> None:
        """主流程异常退出时取消未开始的任务、恢复主客户端节流；可重复调用。"""
        if self._closed:
            return
        self._closed = True
        if self._result is not None:
            return
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
        self._restore_main_gate()
