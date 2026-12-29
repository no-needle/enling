# -*- coding: utf-8 -*-
"""拼多多 ``anti-content`` 反爬头的凭证对象与生成入口。

为什么单独一个模块
------------------
``anti-content`` 不是普通 token，它是**和同一次页面访问绑定的三元组**：

====================  ========================================================
字段                   说明
====================  ========================================================
``anti-content``      前端 JS 现算的密文（约 560 字符），服务端会校验
``x-visit-time``      该次页面访问的毫秒时间戳，**必须与密文内部时间一致**
``referer``           生成密文时所在的页面，服务端会校验来源页
====================  ========================================================

三者任一对不上，接口就返回 ``48143 非法请求``。三者也都有时效（实测几分钟到
半小时），且服务端**防重放**：同一个 ``anti-content`` 成功过一次后再用，
同样报 ``48143``。

因此本模块只做两件事：

1. ``AntiContent``：把三者打包成一个对象，避免调用方只传密文、忘了配对的
   时间戳和来源页。
2. ``parse_devtools()``：把从浏览器 DevTools 复制的请求头解析成对象——这是
   手工排查时的来源。

自动化场景的来源：``capture_via_cdp()`` / 本地生成器
---------------------------------------------------
旧链路用 ``capture_via_cdp()`` **借**浏览器已经算好的那一份：

1. 用 Playwright 附着已登录的 Chrome（``PDD_CHROME_CDP``，默认 9222）；
2. 新开一个后台页签打开 ``mms.pinduoduo.com/goods/list``；
3. 页面自己会发几十个 XHR，每个都带 ``anti-content``——监听请求头抄下来；
4. 缓存到 ``pdd/.tmp/.anti_content.json``（带采集时间），几分钟内可直接复用。

拼多多业务统一使用 ``sdks/pdd-publish/src/pdd/pdd-anti-content`` 里的本地生成器：
Node + jsdom 执行从当前站点 ``commons.*.js`` 提取的 ``fbeZ`` 模块，按服务器时间
生成新的 ``anti-content``。生成器由 ``generate_anti_content()`` 管理为常驻
Node worker（或配置 ``PDD_ANTI_SERVICE_URL`` 时使用 Docker HTTP 服务），
每次需要凭证时生成新值，避免复用缓存导致 48143。CDP 采集函数仅保留作手工调试，
``ensure_anti_content()`` 及客户端注入也统一走该生成器。

标准库 / 第三方依赖
------------------
- ``re``：从 DevTools 头文本里抽字段。
- ``json`` / ``time`` / ``os`` / ``pathlib``：缓存文件读写与时效判断。
- ``dataclasses``：三元组与缓存条目。
- ``playwright``（延迟导入）：旧链路附着 CDP 抓取前端现算的 ``anti-content``。
- ``sdks/pdd-publish/src/pdd/pdd-anti-content``：图片取签用的本地生成器；由 Node + jsdom 执行
  ``fbeZ`` 模块，Python 适配器通过常驻 JSONL worker 调用，不占用浏览器。
  也可以通过 ``PDD_ANTI_SERVICE_URL`` 调用独立的 HTTP Docker 服务。
- ``requests``：配置 ``PDD_ANTI_SERVICE_URL`` 时调用远程生成服务的 POST
  ``/generate``；未配置时使用本地 Node worker，不触发网络服务请求。
"""

from __future__ import annotations

# atexit：进程退出时关闭常驻 Node 生成器 worker，避免留下子进程。
import atexit

# importlib.util：按文件路径加载 pdd-anti-content 里的 Python 适配器；
# 该目录名带连字符，不能直接写普通 import。
import importlib.util

# json：缓存文件读写（含采集时间、来源页）。
import json

# os：读 ``PDD_CHROME_CDP`` / ``PDD_ANTI_FILE`` 等环境变量。
import os

# threading：本地 Node worker 的 stdin/stdout 是单通道，必须串行调用。
import threading

# shutil：在启动本地 worker 前检查 node 是否在 PATH 或显式路径中。
import shutil

# re：从 DevTools 复制的头文本里抽取字段，容忍大小写与多余空白。
import re

# time：缓存时效判断（毫秒）与采集耗时统计。
import time

# dataclass：把三元组做成不可变值对象，避免调用方零散传参传漏。
from dataclasses import dataclass, field

# Path：缓存文件路径。
from pathlib import Path

# typing：类型标注。
from typing import Any

# requests：可选的 HTTP 生成服务客户端；仅配置 PDD_ANTI_SERVICE_URL 时使用。
import requests

# logger 走 taskhub_core.runlog（``app.*`` 那棵树的 handler + INFO 级别）。
# 直接 ``logging.getLogger(__name__)`` 会拿到 ``pdd.anti_content``，
# 不在这棵树下、没人设级别，``logger.info`` 全被丢掉（pipeline.py 踩过同一个坑）。
from taskhub_core.runlog import get_logger

logger = get_logger("pdd.anti_content")

__all__ = [
    "AntiContent",
    "AntiContentMissing",
    "CAPTURE_PAGE_URL",
    "DEFAULT_ANTI_TTL_MS",
    "capture_via_cdp",
    "ensure_anti_content",
    "generate_anti_content",
    "load_cached_anti",
    "parse_devtools",
    "resolve_anti_cache_path",
    "save_cached_anti",
    "DEFAULT_REFERER",
]

# 采集 anti-content 时打开的页面：商品列表页请求最密集（一次加载几十个 XHR），
# 几乎必带 anti-content，成功率最高。
CAPTURE_PAGE_URL = "https://mms.pinduoduo.com/goods/goods_list"

# 缓存默认有效期（毫秒）。实测同一份 anti-content 约 10 分钟后开始报 48143，
# 取 8 分钟留出余量；过期就重新抓（抓一次约 8 秒）。
DEFAULT_ANTI_TTL_MS = 8 * 60 * 1000

# 缓存文件默认位置：pdd/.tmp 已 gitignore，不会把凭证带进仓库。
# 外部运行环境由设备维护，升级 Python 应用时继续使用设备的原有目录。
from taskhub_core.envload import platform_state_dir

_PACKAGE_DIR = platform_state_dir("pdd")
DEFAULT_ANTI_CACHE_PATH = _PACKAGE_DIR / ".tmp" / ".anti_content.json"

# pdd-anti-content 是独立 Node 项目，目录名带连字符，因此按文件路径加载其
# Python 适配器；适配器内部会启动 `node generator/cli.js --batch` 常驻 worker。
from taskhub_core.envload import repo_root

# 本地适配器属于平台工具，旧 Worker 仍可沿用已有安装。
_LOCAL_ANTI_PROJECT_DIR = repo_root() / "sdks/pdd-publish/src/pdd/pdd-anti-content"
if not _LOCAL_ANTI_PROJECT_DIR.is_dir():
    _LOCAL_ANTI_PROJECT_DIR = repo_root() / "pdd/pdd-anti-content"
_LOCAL_ANTI_ADAPTER_PATH = _LOCAL_ANTI_PROJECT_DIR / "generator" / "pdd_anti_content.py"

# 与 pdd-anti-content/generator/anti-content.js 的默认页面和 UA 对齐。
# 生成的 anti-content 内含浏览器环境信息，所以 HTTP 请求头也要使用同一组值，
# 否则可能被判定为「密文与请求环境不匹配」。
_LOCAL_ANTI_REFERER = "https://mms.pinduoduo.com/goods/category?id=1"
_LOCAL_ANTI_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
)

# 常驻 worker 生命周期由本模块管理：所有生成调用共享同一个 Node 进程，
# 通过锁串行化 stdin/stdout；退出时 atexit 负责 close，避免孤儿进程。
_local_anti_lock = threading.Lock()
_local_anti_worker: Any | None = None

# 素材/商品页的默认来源页。第一版按抓包固定，将来可按业务动作切换。
DEFAULT_REFERER = "https://mms.pinduoduo.com/"


class AntiContentMissing(Exception):
    """调用需要 ``anti-content`` 的接口，但没注入任何凭证。"""


@dataclass(frozen=True)
class AntiContent:
    """一次页面访问的反爬凭证三元组。

    用法::

        anti = parse_devtools(devtools_text)
        client.apply_anti_content(anti)      # 同时注入头和 x-visit-time
        client.api_post("/galerie/business/get_signature", json_body={...})
    """

    # 前端算出的密文，原样回传，不要做任何 URL 编码或截断。
    value: str
    # 与密文配对的毫秒时间戳，字符串形态（后端按字符串比较）。
    visit_time: str
    # 生成密文时所在的页面地址。
    referer: str = DEFAULT_REFERER
    # 预留：来源标记（devtools / generator），便于日志区分。
    source: str = "devtools"
    # 预留：附加头（将来若算法要求更多配对头，放这里，不用改调用方）。
    extra_headers: dict[str, str] = field(default_factory=dict)

    def headers(self) -> dict[str, str]:
        """返回这次凭证需要追加到请求上的头。

        ``x-visit-time`` 只在真有值时才带：CDP 采集到的那些 XHR 里，部分接口
        根本不带这个头（例如商品列表），硬塞一个空串反而会被判非法请求。
        """
        out: dict[str, str] = {"anti-content": self.value}
        if self.visit_time:
            out["x-visit-time"] = self.visit_time
        if self.referer:
            out["referer"] = self.referer
        out.update(self.extra_headers)
        return out


# 兼容 DevTools 的三种粘贴形态：cURL 全文、逐行头列表、只有密文。
# 逐行匹配而不是整段正则：cURL 有续行反斜杠、有无引号都可能出现，行内抽取更稳。
_HEADER_LINE = re.compile(
    r"(?i)\b(anti-content|x-visit-time|referer)\s*:\s*(\S+)"
)

# cURL 的续行写法 ``\`` + 换行，先摊平成单行再逐行扫。
_CONTINUATION = re.compile(r"\\\s*\n")

# 值两侧可能残留的引号与反斜杠。
_TRIM = "'\"\\ \t"


def parse_devtools(text: str) -> AntiContent:
    """从 DevTools 请求头文本里解析出 ``AntiContent``。

    支持三种粘贴形态：

    1. cURL 全文（``curl --url ... -H 'anti-content: ...'``）
    2. 逐行的 ``Name: Value`` 头列表
    3. 只有 ``anti-content`` 密文本身（此时 ``visit_time`` 必须另外给）

    ``x-visit-time`` 缺失时抛 ``AntiContentMissing``——它是配对字段，缺了
    服务端一定按 ``48143 非法请求`` 拒绝，与其带病运行不如早失败。
    """
    raw = (text or "").strip()
    if not raw:
        raise AntiContentMissing("anti-content 文本为空")

    found: dict[str, str] = {}
    for name, value in _HEADER_LINE.findall(_CONTINUATION.sub("\n", raw)):
        found[name.lower()] = value.strip(_TRIM)

    # 只有裸密文（无冒号、单行）时，容忍直接粘贴
    value = found.get("anti-content") or (raw.strip(_TRIM) if len(raw.splitlines()) == 1 else "")
    if not value:
        raise AntiContentMissing("文本里没有 anti-content 字段")

    visit_time = found.get("x-visit-time", "")
    if not visit_time:
        raise AntiContentMissing(
            "缺少 x-visit-time。它与 anti-content 是配对字段，"
            "请连同该请求头一起复制：-H 'x-visit-time: 1795651079729'"
        )

    return AntiContent(
        value=value,
        visit_time=visit_time,
        referer=found.get("referer") or DEFAULT_REFERER,
    )


def _load_local_anti_generator_class() -> type:
    """按路径加载 pdd-anti-content 的 ``AntiContentGenerator`` 类。

    这里不把项目目录永久塞进 ``sys.path``，而是用 importlib 从文件加载，
    避免多个业务包出现同名 Python 模块时互相覆盖。
    """
    if not _LOCAL_ANTI_ADAPTER_PATH.is_file():
        raise AntiContentMissing(
            f"找不到 pdd-anti-content Python 适配器: {_LOCAL_ANTI_ADAPTER_PATH}"
        )
    spec = importlib.util.spec_from_file_location(
        "_pdd_anti_content_worker", _LOCAL_ANTI_ADAPTER_PATH
    )
    if spec is None or spec.loader is None:
        raise AntiContentMissing(
            f"无法加载 pdd-anti-content Python 适配器: {_LOCAL_ANTI_ADAPTER_PATH}"
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    generator_cls = getattr(module, "AntiContentGenerator", None)
    if not isinstance(generator_cls, type):
        raise AntiContentMissing("pdd-anti-content 适配器缺少 AntiContentGenerator")
    return generator_cls


def _create_local_anti_worker() -> Any:
    """创建常驻 Node worker；Node 可执行文件可用 ``PDD_ANTI_NODE`` 覆盖。

    启动前先检查 Node 与 jsdom 是否存在。这样其他机器拉取源码后忘记安装
    ``pdd-anti-content`` 依赖时，日志能直接指出要执行 ``npm ci``，而不是只
    看到笼统的 AntiContentMissing。
    """
    generator_cls = _load_local_anti_generator_class()
    jsdom_marker = _LOCAL_ANTI_PROJECT_DIR / "node_modules" / "jsdom" / "package.json"
    if not jsdom_marker.is_file():
        raise AntiContentMissing(
            "pdd-anti-content 缺少 Node 依赖：请在该目录执行 npm ci，"
            "或设置 PDD_ANTI_SERVICE_URL 使用 Docker 服务"
        )
    node_command = (os.getenv("PDD_ANTI_NODE") or "node").strip() or "node"
    if shutil.which(node_command) is None:
        raise AntiContentMissing(
            f"未找到 Node 可执行文件：{node_command}；请安装 Node 或设置 PDD_ANTI_NODE"
        )
    return generator_cls(node_command=node_command)


def _local_anti_error_summary(exc: Exception) -> str:
    """把本地 worker 的异常归类成可安全写入日志的简短原因。"""
    text = str(exc)
    lowered = text.lower()
    if "cannot find module 'jsdom'" in lowered or "module_not_found" in lowered:
        return "Node 依赖缺失，请在 sdks/pdd-publish/src/pdd/pdd-anti-content 执行 npm ci"
    if "worker has exited" in lowered:
        return "Node worker 提前退出"
    if "worker returned no data" in lowered:
        return "Node worker 未返回结果（检查 Node 依赖和 stderr）"
    if isinstance(exc, FileNotFoundError):
        return "未找到 Node 可执行文件"
    if "invalid servertime" in lowered or "invalid server_time" in lowered:
        return "server_time 参数无效"
    return type(exc).__name__


def _close_local_anti_worker() -> None:
    """关闭常驻 Node worker；由 ``atexit`` 注册，普通退出时释放子进程。"""
    global _local_anti_worker
    with _local_anti_lock:
        worker = _local_anti_worker
        _local_anti_worker = None
        if worker is not None:
            try:
                worker.close()
            except Exception:  # noqa: BLE001 — 退出清理失败不覆盖主流程异常
                pass


atexit.register(_close_local_anti_worker)


def _generate_anti_content_remote(
    service_url: str,
    server_time: int | None = None,
) -> AntiContent:
    """向 Docker 版 pdd-anti-content 服务请求一份新的 anti-content。

    ``service_url`` 是服务根地址（例如 ``http://127.0.0.1:18089``），实际
    请求 ``POST {service_url}/generate``。服务只返回生成结果，不接触平台
    Cookie；可选令牌通过 ``X-Anti-Token`` 发送。
    """
    base = service_url.strip().rstrip("/")
    endpoint = base if base.endswith("/generate") else base + "/generate"
    headers = {"content-type": "application/json"}
    token = (os.getenv("PDD_ANTI_SERVICE_TOKEN") or "").strip()
    if token:
        headers["X-Anti-Token"] = token
    payload: dict[str, Any] = {}
    if server_time is not None:
        payload["server_time"] = int(server_time)
    try:
        timeout = float(os.getenv("PDD_ANTI_SERVICE_TIMEOUT_SEC") or "15")
        if timeout <= 0:
            timeout = 15.0
    except ValueError:
        timeout = 15.0
    try:
        response = requests.post(
            endpoint,
            json=payload,
            headers=headers,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise AntiContentMissing(
            f"远程生成 anti-content 请求失败：{type(exc).__name__}"
        ) from exc
    if response.status_code != 200:
        raise AntiContentMissing(
            f"远程生成 anti-content 失败：HTTP {response.status_code}"
        )
    try:
        body = response.json()
    except ValueError as exc:
        raise AntiContentMissing("远程生成 anti-content 返回非 JSON") from exc
    if not isinstance(body, dict) or body.get("ok") is not True:
        raise AntiContentMissing("远程生成 anti-content 返回失败")
    value = str(body.get("anti_content") or "")
    if not value:
        raise AntiContentMissing("远程生成 anti-content 结果为空")
    return AntiContent(
        value=value,
        visit_time="",
        referer=str(body.get("referer") or _LOCAL_ANTI_REFERER),
        source="generator",
        extra_headers={
            "user-agent": str(body.get("user_agent") or _LOCAL_ANTI_USER_AGENT)
        },
    )


def generate_anti_content(server_time: int | None = None) -> AntiContent:
    """用 ``pdd-anti-content`` 生成一份新的抗风控头和浏览器上下文。

    默认在当前 Python 进程内启动/复用常驻 Node worker（首次调用时自动启动，
    不需要手工起服务）。如果设置 ``PDD_ANTI_SERVICE_URL``，则改为调用
    Docker 版的 HTTP 生成服务，便于多个应用共用同一个 Node/jsdom worker。

    ``server_time`` 缺省时由生成器请求 ``/api/server/_stm``；每次调用都会
    生成新值，不写缓存，因为图片取签每次都必须使用新的 anti-content。

    本地 worker 失败时关闭并重试一次；失败原因只带异常类型，避免把可能的
    请求头/凭据内容带进日志。
    """
    service_url = (os.getenv("PDD_ANTI_SERVICE_URL") or "").strip()
    if service_url:
        return _generate_anti_content_remote(service_url, server_time)

    global _local_anti_worker
    with _local_anti_lock:
        last_error: Exception | None = None
        for attempt in range(2):
            worker = _local_anti_worker
            try:
                if worker is None:
                    worker = _create_local_anti_worker()
                    _local_anti_worker = worker
                value, _generated_server_time = worker.generate(server_time)
                text = str(value or "")
                if not text:
                    raise RuntimeError("本地 anti-content 为空")
                return AntiContent(
                    value=text,
                    # 新生成器只返回 anti-content；x-visit-time 属于旧 CDP 采集
                    # 链路的配对头，这里留空，让客户端不要再发旧值。
                    visit_time="",
                    referer=_LOCAL_ANTI_REFERER,
                    source="generator",
                    extra_headers={"user-agent": _LOCAL_ANTI_USER_AGENT},
                )
            except AntiContentMissing:
                # 依赖/Node 配置错误重试没有意义，直接带明确原因向上抛出。
                raise
            except Exception as exc:
                last_error = exc
                if _local_anti_worker is not None:
                    try:
                        _local_anti_worker.close()
                    except Exception:  # noqa: BLE001 — 清理旧 worker 失败继续重建
                        pass
                _local_anti_worker = None
                if attempt == 0:
                    continue
                raise AntiContentMissing(
                    f"本地生成 anti-content 失败：{_local_anti_error_summary(exc)}"
                ) from exc
        raise AntiContentMissing(
            f"本地生成 anti-content 失败：{_local_anti_error_summary(last_error) if last_error else '未知原因'}"
        )


# ───────────────────────────────────────── 从浏览器「借」现算的 anti-content


def resolve_anti_cache_path(path: str | Path | None = None) -> Path:
    """缓存文件路径：显式参数 → ``PDD_ANTI_FILE`` → ``pdd/.tmp/.anti_content.json``。"""
    if path is not None:
        return Path(path)
    env = (os.getenv("PDD_ANTI_FILE") or "").strip()
    return Path(env) if env else DEFAULT_ANTI_CACHE_PATH


def resolve_cdp_url_for_anti(cdp_url: str | None = None) -> str:
    """采集用的 CDP 地址：显式参数 → ``PDD_CHROME_CDP`` → ``CHROME_CDP`` → 9222。"""
    for candidate in (
        cdp_url,
        os.getenv("PDD_CHROME_CDP"),
        os.getenv("CHROME_CDP"),
    ):
        text = (candidate or "").strip()
        if text:
            if text.isdigit():
                return f"http://127.0.0.1:{text}"
            return text
    return "http://127.0.0.1:9222"


def capture_via_cdp(
    cdp_url: str | None = None,
    *,
    page_url: str = CAPTURE_PAGE_URL,
    wait_ms: int = 9000,
    headless: bool = True,
) -> AntiContent:
    """从已登录 Chrome 的页面请求头里抄一份 ``anti-content``。

    实现要点（为什么这么写）
    ------------------------
    - **必须新开 page**：直接接管用户正在看的页面会干扰他操作；
      新 page 用完即关，``page.close()`` 不会影响原标签。
    - **监听全部 mms 请求**，不限定某个接口：页面加载时侧边栏/权限/导航
      会发几十个带 anti-content 的 XHR，随便抓到一个就够用，命中率远高于
      死等某一个业务接口。
    - **用 ``page.wait_for_timeout``** 而不是 ``time.sleep``：sync Playwright
      的事件是在调用 API 时泵出的，纯 sleep 期间回调不会触发。
    - 拿不到就抛 ``AntiContentMissing``，交给上层决定是降级还是提示用户先开浏览器。

    :param wait_ms: 最多等多久（毫秒）。抓到会提前返回，不用等满。
    """
    # 延迟导入：不采集 anti-content 的场景（主上架链路）完全不需要 playwright。
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - 未装依赖时才走
        raise AntiContentMissing(
            "需要 playwright 才能从浏览器采集 anti-content：pip install playwright"
        ) from exc

    cdp = resolve_cdp_url_for_anti(cdp_url)
    found: dict[str, str] = {}

    # **先确保 Chrome 在跑，再连**（2026-12-07 加）。
    #
    # 早先这里直接 ``connect_over_cdp``：只要浏览器没开，就抛
    #   连接 Chrome CDP 失败（http://127.0.0.1:9222）：ECONNREFUSED
    # 然后把整个上架流程卡死在「刷新 anti-content」这一步。
    #
    # 现在先走 ``ensure_automation_chrome_cdp``：CDP 已在就直接返回（不重复启动），
    # 不在就按项目约定用**自动化专用 profile**（``.chrome_automation_profile``）
    # 后台拉起一个带 ``--remote-debugging-port`` 的 Chrome，最多等 45 秒。
    # 为什么用这个函数而不是日常 User Data：AGENTS.md 明确「运行期操作窗不得落
    # 日常目录」，只有一次性的 Cookie 同步才允许读日常 User Data。
    #
    # 拉不起来（比如本机没装 Chrome）时只打日志不抛：下面 connect 会给出
    # 真正可读的失败原因，比在这里吞掉更有诊断价值。
    try:
        from taskhub_browser.launch import ensure_automation_chrome_cdp

        launched = ensure_automation_chrome_cdp(cdp, auto_launch=True)
        if launched.get("launched"):
            logger.info("步骤:已自动拉起 Chrome CDP=%s", cdp)
    except Exception as exc:  # noqa: BLE001 — 起不来就往下走，让 connect 报真因
        logger.warning("步骤:自动拉起 Chrome 失败 %s: %s", type(exc).__name__, exc)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(cdp)
            contexts = browser.contexts
            ctx = contexts[0] if contexts else browser.new_context()
            page = ctx.new_page()

            def on_request(req: Any) -> None:
                if found.get("value"):
                    return
                if "mms.pinduoduo.com" not in req.url:
                    return
                try:
                    headers = req.all_headers()
                except BaseException:  # noqa: BLE001 — 页面销毁时读头会抛 CancelledError
                    # 注意 asyncio.CancelledError 继承 BaseException，只捕 Exception 会漏。
                    return
                value = headers.get("anti-content") or ""
                if not value:
                    return
                found["value"] = value
                found["visit_time"] = headers.get("x-visit-time", "")
                found["referer"] = headers.get("referer", "") or DEFAULT_REFERER
                found["ua"] = headers.get("user-agent", "")

            page.on("request", on_request)
            try:
                page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
            except PlaywrightError:
                # 反调试/慢加载都当警告：只要页面后续还发请求就能抓到
                pass

            deadline_ms = max(1000, int(wait_ms))
            step = 250
            waited = 0
            while waited < deadline_ms and not found.get("value"):
                page.wait_for_timeout(step)
                waited += step

            # 先摘监听再关页面：否则关闭瞬间的 in-flight 请求会回调到这里，
            # req.all_headers() 抛 CancelledError，刷一屏无用的 playwright traceback。
            try:
                page.remove_listener("request", on_request)
            except Exception:  # noqa: BLE001
                pass
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass
    except AntiContentMissing:
        raise
    except Exception as exc:  # noqa: BLE001 — CDP 连不上/Chrome 没开
        raise AntiContentMissing(
            f"连接 Chrome CDP 失败（{cdp}）：{type(exc).__name__}: {exc}。"
            f"请确认 Chrome 已带 --remote-debugging-port 启动并登录商家后台"
        ) from exc

    if not found.get("value"):
        raise AntiContentMissing(
            f"在 {cdp} 的页面里等了 {wait_ms} ms 没抓到 anti-content；"
            "确认该 Chrome 已登录 mms.pinduoduo.com，或换一个已登录的端口"
        )

    extra: dict[str, str] = {}
    if found.get("ua"):
        # 把页面真实 UA 一起带回：UA 与 anti-content 不匹配同样会被判非法。
        extra["user-agent"] = found["ua"]
    return AntiContent(
        value=found["value"],
        visit_time=found.get("visit_time", ""),
        referer=found.get("referer", DEFAULT_REFERER),
        source="cdp",
        extra_headers=extra,
    )


def save_cached_anti(
    anti: AntiContent,
    path: str | Path | None = None,
) -> Path:
    """把采集结果写进缓存（含采集时间），返回路径。

    权限上等同于临时凭证，所以默认落在已 gitignore 的 ``pdd/.tmp``，
    并且只存头值，不存 Cookie。
    """
    target = resolve_anti_cache_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "value": anti.value,
        "visit_time": anti.visit_time,
        "referer": anti.referer,
        "source": anti.source,
        "extra_headers": anti.extra_headers,
        "captured_at_ms": int(time.time() * 1000),
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def load_cached_anti(
    path: str | Path | None = None,
    *,
    ttl_ms: int = DEFAULT_ANTI_TTL_MS,
    now_ms: int | None = None,
) -> AntiContent | None:
    """读缓存；不存在 / 损坏 / 过期都返回 ``None``（不抛异常）。

    返回 ``None`` 的语义是「需要重新采集」，而不是「出错了」。
    """
    target = resolve_anti_cache_path(path)
    if not target.is_file():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = str(payload.get("value") or "")
    if not value:
        return None
    captured = int(payload.get("captured_at_ms") or 0)
    current = int(now_ms if now_ms is not None else time.time() * 1000)
    if ttl_ms > 0 and captured and current - captured > ttl_ms:
        return None
    return AntiContent(
        value=value,
        visit_time=str(payload.get("visit_time") or ""),
        referer=str(payload.get("referer") or DEFAULT_REFERER),
        source=str(payload.get("source") or "cache"),
        extra_headers=dict(payload.get("extra_headers") or {}),
    )


def ensure_anti_content(
    cdp_url: str | None = None,
    *,
    path: str | Path | None = None,
    ttl_ms: int = DEFAULT_ANTI_TTL_MS,
    force_refresh: bool = False,
    wait_ms: int = 9000,
) -> AntiContent:
    """兼容旧调用：统一通过 ``pdd-anti-content`` 生成新值。

    旧参数 ``cdp_url`` / ``path`` / ``ttl_ms`` / ``force_refresh`` / ``wait_ms``
    仅为兼容外部脚本保留；业务不再调用 CDP 抓取或复用 anti-content 缓存。
    每次调用都返回一份新的 anti-content，避免一次性凭证过期导致 48143。
    """
    return generate_anti_content()

