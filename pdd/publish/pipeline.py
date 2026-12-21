# -*- coding: utf-8 -*-
"""拼多多上架编排：素材分流 → 规格与属性校验 → 传图 → 保存 → 提交 → 核验。

有中文属性时先取得草稿 ID 查询当前类目的属性表，避免传完图才发现字段缺失。
没有属性待检查的任务仍在传图后建壳，保留详情图登记与建壳并行的流程。

这一层只做「串流程 + 容错」，具体协议都在别的模块里：

| 步骤 | 实际干活 |
|------|----------|
| 图片上传 | ``pdd.galerie.PddGalerie.upload_image``（签名→入口→收图） |
| 建壳 | ``pdd.publish.commit.create_goods``（create_new，拿 goods_id） |
| 保存 | ``pdd.publish.commit.GoodsCommit.save``（edit，157 字段整包） |
| 提交 | ``pdd.publish.commit.GoodsCommit.submit``（v2 submit） |
| 校验 | ``pdd.goods.verify_published``（商品页 + 素材状态） |

对照影刀流程
------------
影刀的 ``xbot_robot`` 流程按「登录 → 类目 → 规格模板 → 价格库存 → 图片 →
提交 → 打开手机端商品页核对」走，本模块是它的接口版：同样的顺序，但把浏览器
操作换成 HTTP 调用，一步不少、一步不多。

设计取舍
--------
- **入参用中文键**：``task_params`` 直接吃飞书表/影刀变量里的字段名（``商品标题`` /
  ``售价`` / ``主图`` …），业务侧不用先翻译成英文字段。
- **可注入**：``client`` / ``galerie`` / ``commit`` / ``verify`` 都可传入替身，
  单测不需要网络（见 ``tests/test_pdd_pipeline.py``）。
- **失败可追踪**：预检不通过返回带原因的失败报告，让单笔和队列入口都能回写；
  其它异常记录后原样抛给调用方。
- **建壳幂等**：``task_params`` 里已经带 ``goods_id`` + ``goods_commit_id`` 时
  跳过 create_new，直接走保存/提交（重试不会重复建商品）。

标准库 / 第三方依赖
------------------
- ``dataclasses``：``PublishOptions`` 收参数。
- ``json`` / ``pathlib``：报告落盘。
- ``logging``：关键步骤日志（走 ``common.runlog`` 的 logger）。
- ``tempfile``：远程图片需要先落成临时文件再走 multipart 上传。
- ``urllib.parse``：判断图片是不是已经托管在拼多多的图床。
- ``requests``：下载远程图片（飞书素材 URL 需要 Bearer，靠 ``headers`` 传）。
"""

from __future__ import annotations

# dataclass：参数对象，避免十几个关键字的函数签名。
from dataclasses import dataclass, field

# decimal：金额换算。分↔元必须用 Decimal，float 会把 19.9 变成 19.899999…，
# 再 ×100 取整就可能差 1 分。ROUND_HALF_UP 与业务口径（四舍五入到分）一致。
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# concurrent.futures：图片并发上传。
#   ThreadPoolExecutor(max_workers=N)  → N 个线程同时跑上传任务
#   as_completed(futures)              → 谁先传完先收谁（不阻塞在慢的那张上）
#   Future.result()                    → 取结果，内部异常会在这里重新抛出
# 为什么用线程而不是 asyncio：整条链路（requests / CookieJar / galerie）都是同步阻塞风格，
# 改成 async 要重写 client 层；上传是 IO 密集型，线程池足够，GIL 在等网络时不占 CPU。
import concurrent.futures

# json：报告落盘。
import json

# logging：标准库日志。这里只用来兜底，**真正输出走 common.runlog**。
# 原因见下面 logger 的赋值——`logging.getLogger(__name__)` 会得到一个
# `pdd.publish.pipeline` 的独立 logger，而 runlog 只配置 `app.*` 这一棵树，
# 独立 logger 没人设级别，effective level 落到 root 的 WARNING，
# 于是全链路 22 个 `logger.info("步骤:…")` 一条都打不出来。
import logging

# os：读 PDD_RATE_COOLDOWN_SEC（频控长冷却秒数）。
import os

# random：上传间隔与提交前等待都取随机值。固定节拍在平台上像机器打点，
# 随机区间更接近人工；多台设备同跑时也不会同一秒打出相同请求。
import random

# tempfile：远程图先落临时目录再上传。
import tempfile

# threading：图片并发上传的**信号量**。
#   Semaphore(n) 限制「同时最多 n 个线程在跑上传」，比线程池大小更精确——
#   线程池只决定排几个队，真正打平台的速率由信号量控。
#   实测 store_image 瞬时并发一过 3 就回 401/48143。
import threading

# time：报告里的耗时统计。
import time

# Path：本地图片 / 报告路径。
from pathlib import Path

# typing：标注。
from typing import Any, Callable, Sequence

# urllib.parse：urlparse 分离图床地址与查询参数，unquote 还原 URL 编码的中文文件名。
from urllib.parse import unquote, urlparse

# requests：下载远程图片（不带登录态的公开 URL 也能拉）。
import requests

from ..attribute_fields import PDD_ATTRIBUTE_METADATA_FIELDS
from ..client import PddApiError, PddClient, PddRateLimited
from ..galerie import GalerieError, PddGalerie
from ..goods import GoodsVerifyResult, verify_published
from .commit import (
    CommitError,
    GoodsCommit,
    GoodsDraft,
    Sku,
    build_body,
    create_goods,
)
# 错误码表以 commit.py 为权威：编排层的 ERROR_HINTS 复用这张表再补几条，
# 避免同一个码在两层写出两种说法（平台加了新码也只改一处）。
from .commit import ERROR_HINTS as COMMIT_ERROR_HINTS

# 调度租约守卫（2026-12-08 从 origin/main 合入）。
# ``_check_lease`` 在每次平台写入前确认「本任务仍持有该商品的所有权」，
# 失权就抛 ``_LeaseLost`` 终止后续写入——防止换手后重复发品。
# ``_guard_lease`` 是它对应的上下文管理器（给队列/批处理注册额外检查用）。
from ._lease import _LeaseLost, _check_lease, _guard_lease

# 抖店准备产物 → pdd 字段（标题/类目/素材）。抖店和 pdd 共用同一份准备数据。
from .taskparam import looks_like_doudian_task, normalize_doudian_task

# 素材目录分流：电脑端主图 / 详情页切片 / 规格图 / 白底图（按子目录名认）。
from .images import AssetImageError, split_asset_images

# 详情图 file_id 并发登记池：上传完成后后台启动，与建壳/白底图登记重叠执行。
from .file_id_registry import (
    FILE_ID_FAILURE_ABORT_THRESHOLD,
    FileIdRegistrationJob,
    FileIdRegistrationResult,
    resolve_file_id_concurrency,
)

# 运费模板名 → cost_template_id（先按店铺写死，渠道模板接口出来再换在线查）。
from .freight import resolve_cost_template_id
from .upload_trace import FAILURE_LIMIT as UPLOAD_FAILURE_LIMIT, UploadAttempt, UploadBatch, UploadStopped

# logger 必须走 common.runlog，不能直接 ``logging.getLogger(__name__)``。
#
# ``common.runlog.get_logger("pdd.publish.pipeline")`` 返回的是
# ``logging.getLogger("app.pdd.publish.pipeline")``——runlog 只在 ``app``
# 这一棵树下挂了 FileHandler/StreamHandler 并把级别设成 INFO。
# 早先这里写的是 ``logging.getLogger(__name__)``（即 ``pdd.publish.pipeline``），
# 那个 logger 不在 ``app`` 树下、没人给它设级别，effective level 就落回 root 的
# WARNING，于是 ``logger.info("步骤:…")`` 全被丢弃：报告里 11 个步骤都有记录，
# 日志里却只剩 ``draft`` 之后 368 秒的空白（2026-12-07 排查「耗时到底花在哪」
# 时才发现）。改完之后每个步骤的耗时都能在 logs/pdd_publish/*.log 里按时间差读出来。
from common.runlog import get_logger

logger = get_logger("pdd.publish.pipeline")

# 已经托管在拼多多图床的地址不需要再上传一次（省一次配额，也避免重复转码）。
PDD_IMAGE_HOSTS = ("pfs.pinduoduo.com", "img.pddpic.com", "promo.pddpic.com")

# 单张图片下载上限：防止误传超大文件把内存打满。
MAX_IMAGE_BYTES = 20 * 1024 * 1024

# 扫目录时认的图片后缀（飞书素材 zip 解压后主要是 jpg/png）
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

__all__ = [
    "PublishOptions",
    "PublishError",
    "publish_from_task_params",
    "build_draft_from_task_params",
    "resolve_image_urls",
    "dump_report",
    "BRAND_PROPERTY_PID",
]

# 抓包里「品牌」属性的 pid=5、template_pid=5（婴童尿裤类目）。
# 换类目后这个值可能不同 —— 这是本模块最需要抓包补充的一处。
# 若类目的品牌 pid 不是 5，请在 task_params 里直接给 ``goods_properties``，
# 或给 ``品牌属性pid``，以免用错模板。
BRAND_PROPERTY_PID = 5

# 所有 SKU 的统一库存（2026-12-05 业务决定：库存全默认 2000）。
# 不读飞书「现货库存」的原因见 ``_default_stock`` 的 docstring。
DEFAULT_STOCK = 2000


class PublishError(Exception):
    """编排层失败（入参不全 / 图片处理失败 / 建壳失败等）。"""


class _PreflightError(PublishError):
    """只携带可写入飞书的业务原因，避免把请求地址、凭据或本地路径写入备注。"""


# 编排层错误码：**直接复用** commit.py 的权威表，只补编排层专属的几条。
# 两份表各写各的会有两个问题：同一错误码两处文案不一致；平台新增码要改两个地方。
# commit.py 那张表覆盖 3000000/4000000/2000000/100027/600123/600114/610003/
# 1000132/40002/600101/43001/48143/40010/54001，编排层不再重抄。
ERROR_HINTS: dict[str, str] = {
    **{str(code): hint for code, hint in COMMIT_ERROR_HINTS.items()},
    # 编排层特有：错误发生在飞书取数阶段，commit.py 那边看不到。
    "1254043": "飞书记录不存在（record_id 可能已被删除，需重新选品或修表）",
    "1254290": "飞书接口限流：稍后重试，网关会退避重排",
}


@dataclass
class PublishOptions:
    """一次上架的可选行为。默认值对齐「安全优先」。"""

    # 是否正式提交审核/发布；False 只保存草稿（调试与人工复核用）
    do_submit: bool = True
    # 提交后是否抓一次公开商品页做校验
    verify: bool = True
    # 允许「页面打不开但已提交」判为 pending 成功（审核期常态）
    allow_pending: bool = True
    # 本地图片缓存目录
    asset_dir: Path | None = None
    # 网络类失败的重试次数（不含业务校验失败）
    retries: int = 2
    # 重试间隔（秒），指数退避起点
    retry_backoff_sec: float = 1.5
    # 报告落盘路径（None 不落盘）
    report_path: Path | None = None
    # 下载远程素材时带的额外头（飞书素材需要 Authorization: Bearer）
    download_headers: dict[str, str] = field(default_factory=dict)
    # 详情图桶：不同图片位可能用不同的 bucket_tag（抓包补齐前先用主图桶）
    gallery_bucket_tag: str | None = None
    # ── 克隆路径（2026-12-02 实测打通）─────────────────────────────
    # 给一个源商品 goods_id 就走「克隆 → 部分更新 → 提交」而不是「建壳 → 整包 edit → 提交」。
    # 为什么需要它：整包 edit 会覆盖掉商品详情图（157 字段里没有可用的详情图字段），
    # 导致 submit 报「商品详情图数量必须在1-100张之间」。克隆体自带详情图/素材/短标题，
    # 之后只用 update_goods_commit_info 改标题/价格/库存，submit 只传两个 ID 即可。
    clone_from: int | None = None
    # 源商品的提交单号（copyGoodsCommit 不带它偶尔回 HTTP 500，建议带上）
    clone_commit_id: str | int | None = None
    # ── 节奏控制（2026-12-05 加，对齐抖店 anti_risk 的思路）────────────
    # 逐张上传之间的等待（秒，随机区间）。一次性把几十张图打上去会回
    # 54001「操作太过频繁」；拼多多接口比抖店轻，1.5–3 秒足以把突发打散。
    # 设成 (0, 0) 关掉（批量测试用）。
    #
    # **并发模式下这个值失效**：多线程下「第 N 张再等」没有意义（线程本来就在
    # 交替跑），等待时间改由平台信号量 ``upload_platform_limit`` 控制。
    upload_interval_sec: tuple[float, float] = (1.5, 3.0)
    # 图片并发上传的线程数。
    #
    # 为什么能并发：上传三段式里前两段在 ``mms.pinduoduo.com``（要 Cookie），
    # 真正耗时的是第三段 ``file.pinduoduo.com/v3/store_image``——它是个纯文件域，
    # 只认 ``upload_sign`` 不认登录态，所以多张图可以同时往里灌字节。
    # 串行跑 22 张实测要 265 秒（占整单 88%）。
    #
    # 取值：1 = 退化成原来的串行（保留这条路径便于排查风控问题）；
    # 默认 **10**（线程池/排队窗口）；环境变量 ``PDD_UPLOAD_CONCURRENCY`` 可覆盖
    # （夹在 1~32）。注意：线程池调到 10 **不等于**平台瞬时并发 10；真正同时
    # 向平台发 store_image 的数量由 ``upload_platform_limit`` 信号量控制，默认仍
    # 为 3（下面的 2026-12-07 实测上限）。
    #
    # 2026-12-07 实测的并发上限
    # ------------------------
    # 内置「瞬时并发上限 = 3」的模型跑 26 张，结果：
    #
    #     并发=2    成功 26/26   14.3s   平台拒绝 0
    #     并发=3    成功 26/26   10.9s   平台拒绝 0
    #     并发=4    失败 10 张    7.1s   平台拒绝 10   ← 一过 3 就崩
    #     并发=10   失败 11 张    7.4s   平台拒绝 11
    #
    # 和真机日志完全对得上（并发 10 跑 26 张固定失败 10 张左右，集中在中后段）。
    # 结论：``file.pinduoduo.com/v3/store_image`` 的**瞬时并发上限就是 3**，
    # 超过之后平台直接回 401 / 48143（不是排队等待，是拒绝）。
    # 配置成 10 只会换来「失败的 7 秒」+「重试的 40 秒」，比并发 3 更慢。
    #
    # 顺带确认的两条事实（都实测过，写下来省得下次再查）：
    #   ① ``upload_sign`` 是**一次性**的 —— 同一签名传第二张图必回 401；
    #   ② 每次 ``get_signature`` 返回的签名是**唯一**的（完整字符串不重复，
    #      只是前 52 字符是时间片公共前缀），所以并发取签本身不是失败主因。
    #
    # 真要提速只能从「少传」下手（已托管的 URL 直接复用），不要把平台信号量
    # 往上加；线程池可以保留较大的排队窗口（默认 10），但实际并发仍卡 3。
    upload_concurrency: int = field(
        default_factory=lambda: _env_int("PDD_UPLOAD_CONCURRENCY", 10, low=1, high=32)
    )
    # 图片传完到 save 之间的缓冲（秒，随机区间）。抖店默认等 60–120 秒再提交，
    # pdd 是纯接口、风控面小，默认 0；要和抖店同节奏时传 (60, 120)。
    post_upload_wait_sec: tuple[float, float] = (0.0, 0.0)
    # 详情图**额外**走 ``decoration/commit/save`` 单独提交。
    #
    # **注意语义**：这个开关控制的是「要不要再调一次独立接口」，
    # **不是**「要不要把详情图放进 ``gallery``」。后者是硬约束，见
    # ``build_draft_from_task_params`` 里 gallery 构造处的说明——
    # 2026-12-07 实测：gallery 不带 type=2 时 submit 必回
    # ``100143 商品详情图数量必须在1-100张之间``，即使独立接口写楼层成功。
    #
    # True（默认）：gallery 带 type=2 **且** 额外调 ``decoration/commit/save``。
    #   两处都写，submit 的数量校验和详情页的楼层渲染各自满足。
    #   独立接口失败不阻断 submit（见 ④.5 的 try/except）。
    #
    # False：只靠 body 里的 ``decorationDetail``，不调独立接口。
    #   设 ``PDD_DETAIL_VIA_DECORATION=0``，用于独立接口不稳定时少一个失败点。
    detail_via_decoration: bool = field(
        default_factory=lambda: _env_bool("PDD_DETAIL_VIA_DECORATION", True)
    )
    # **平台瞬时并发上限**（不是线程池大小）。
    #
    # 这两个数要分开看：
    #   ``upload_concurrency``    —— 线程池大小，决定「排几个队」；
    #   ``upload_platform_limit`` —— 信号量大小，决定「同时有几个真正在打平台」。
    #
    # 实测 ``file.pinduoduo.com/v3/store_image`` 的瞬时并发一过 3 就回
    # 401 / 48143（不是排队，是拒绝）。所以线程池可以开大、这个必须卡 3。
    #
    # 分开的收益：线程池 10 + 信号量 3 时，某个线程等待重试期间，
    # 其它排队线程能立刻接上，减少空转；但**对平台的瞬时压力始终是 3**。
    #
    # 想验证「并发越大越快」是错觉：线程池开 10 而信号量仍 3，总耗时和
    # 线程池 3 基本一样——瓶颈在平台侧，不在本地调度。
    upload_platform_limit: int = field(
        default_factory=lambda: _env_int("PDD_UPLOAD_PLATFORM_LIMIT", 3, low=1, high=10)
    )
    # 只控制详情图文件登记，不影响上传、白底图或详情页楼层。
    file_id_enabled: bool = field(default_factory=lambda: _env_bool("PDD_FILE_ID_ENABLED", False))



def _now() -> str:
    """报告里的时间戳（本地时间，人看）。"""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _step(report: dict[str, Any], name: str, **detail: Any) -> None:
    """记录一个**刚完成**的步骤，耗时写在当前步骤自己的 ``elapsed_sec``。

    调用约定：先完成业务动作，再调用 ``_step``。耗时 = 本次调用到上一次
    ``_step`` 的间隔，即刚完成的这个步骤花了多久。报告创建时应写入
    ``_last_step_mono = time.monotonic()`` 作为第一步起点。

    2026-12-16 修正：旧实现把间隔写到 ``steps[-1]``（上一条），导致每个步骤的
    ``elapsed_sec`` 实际描述的是下一步的耗时，最后一步还常常缺值。现在写入
    当前步骤；显式传入 ``elapsed_sec`` 时保留调用方给的值。

    用 ``monotonic`` 而不是 ``time.time()``：NTP 校时会让墙钟跳变，monotonic
    保证只增不减。``at`` 保留人类可读时间，方便和平台侧日志对齐。
    """
    now_mono = time.monotonic()
    previous = report.get("_last_step_mono")
    steps = report.setdefault("steps", [])
    entry: dict[str, Any] = {"step": name, "at": _now()}
    if previous is not None:
        entry["elapsed_sec"] = round(now_mono - float(previous), 3)
    entry.update(detail)
    steps.append(entry)
    report["_last_step_mono"] = now_mono
    logger.info("步骤:%s %s", name, json.dumps(detail, ensure_ascii=False)[:400])


# ─────────────────────────────────────────────────────── 入参归一化


def _first(task: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按顺序取第一个非空值（中文键优先，兼容英文键）。"""
    for key in keys:
        if key in task:
            value = task.get(key)
            if value not in (None, "", [], {}):
                return value
    return default


def _as_cents(value: Any, *, key: str) -> int:
    """金额 → 分，**只接受整分**（2026-12-07 收紧）。

    约定：``售价`` / ``价格`` / ``price`` / ``skus[].price`` 这类裸键**一律按分**，
    与 ``apps/jobs/pdd_publish.example.json`` 一致；要按元给，用带单位的键
    ``售价元`` / ``price_yuan``（走 :func:`_yuan_to_cents`）。

    为什么要收紧：以前字符串分支会 ×100 当元解析，于是同一个值
    ``售价=1990``（分）与 ``售价="1990"``（被当成 1990 元 → 199000 分）差 100 倍，
    仅因为上游 JSON 类型变化就静默错价。现在两种写法都必须满足「整分」，
    带小数（``"19.9"``）直接报错并提示改用 ``售价元``。

    - 空值 → 0
    - 整数 / 整值 float / 整数字符串（含千分位）→ 该整数分
    - 带小数、非数字 → ``PublishError``
    """
    if value in (None, ""):
        return 0
    text = str(value).strip().replace(",", "")
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise PublishError(f"{key} 不是合法金额（分）: {value!r}") from exc
    if not amount.is_finite():
        raise PublishError(f"{key} 不是合法金额（分）: {value!r}")
    if amount != amount.to_integral_value():
        raise PublishError(
            f"{key} 按「分」计价，必须是整数分（收到 {value!r}）；"
            f"要按元给请改成 {key}元（如 19.9）"
        )
    return int(amount)


def _yuan_to_cents(value: Any, *, key: str) -> int:
    """元 → 分（四舍五入到分）。只给 ``售价元`` / ``市场价元`` 这类带单位的键用。"""
    text = str(value).strip().replace(",", "")
    try:
        return int(
            (Decimal(text) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
    except (InvalidOperation, ValueError) as exc:
        raise PublishError(f"{key} 不是合法金额（元）: {value!r}") from exc


def _as_int(value: Any, *, key: str, default: int = 0) -> int:
    if value in (None, ""):
        return default
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError) as exc:
        raise PublishError(f"{key} 不是整数: {value!r}") from exc


def _env_int(name: str, default: int, *, low: int, high: int) -> int:
    """读整数型环境变量并夹到 ``[low, high]``；读不懂就用默认值。

    为什么不用 ``int(os.getenv(...))``：环境变量是人工填的，写错（空串、
    ``10个``、``1O``）不该让整单上架崩在 dataclass 默认值求值这一步——
    默认值是在**导入模块时**求值的，那里抛异常会连 ``import`` 都过不去。
    """
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        logger.warning("环境变量 %s=%r 不是整数，回退默认值 %d", name, raw, default)
        return default
    return max(low, min(high, value))


def _env_bool(name: str, default: bool) -> bool:
    """读布尔型环境变量。

    接受 ``1/0``、``true/false``、``yes/no``、``on/off``（大小写不敏感）。
    其它值一律回退默认并告警——环境变量写错了应该看得见，不该静默取反。
    """
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    logger.warning("环境变量 %s=%r 不是布尔值，回退默认 %s", name, raw, default)
    return default


def _as_list(value: Any) -> list[Any]:
    """标量/None/列表 统一成列表（飞书多行文本、单选都会给标量）。"""
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return value
    return [value]


def _money(
    task: dict[str, Any],
    *,
    cents_keys: tuple[str, ...],
    yuan_keys: tuple[str, ...],
    key: str,
) -> int:
    """金额取分。

    两套键并存是为了不猜：「售价」这类裸键**按分**（和 ``apps/jobs/pdd_publish.example.json``
    一致），要按元给就用「售价元」这类带单位的键。隐式判断（>=100 当分、否则当元）
    在批量场景会静默错价，所以这里显式分流。
    """
    for yuan_key in yuan_keys:
        value = task.get(yuan_key)
        if value not in (None, ""):
            return _yuan_to_cents(value, key=yuan_key)
    return _as_cents(_first(task, *cents_keys), key=key)


def _load_property_map() -> dict[str, Any]:
    """读属性映射表 ``pdd/data/property_map.json``。

    飞书只给「属性名 → 值」，拼多多要 ``pid`` / ``vid``，这张表补中间那层。
    读不到就当空表，调用方退回品牌兜底，不阻断主链路。
    """
    try:
        path = Path(__file__).resolve().parents[1] / "data" / "property_map.json"
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — 映射表坏了不该让发布挂掉
        return {}


def _attrs_to_properties(
    attrs: dict[str, Any],
    property_map: dict[str, Any],
    cat_id: int,
) -> list[dict[str, Any]]:
    """飞书「上架属性」→ ``goods_properties``。

    飞书给的形态（见属性模版表）::

        {"品牌": "哇爱", "材质": "珊瑚绒", "包装": "简装"}

    拼多多要的形态（抓包）::

        [{"template_pid": 342227, "template_module_id": 55533, "ref_pid": 310,
          "pid": 5, "vid": 14557, "value": "", "value_unit": "", "content": "哇爱"}]
    """
    categories = property_map.get("categories") or {}
    cat = categories.get(str(cat_id)) or {}
    props = cat.get("props") or {}
    module_id = cat.get("template_module_id") or 0
    value_ids = property_map.get("value_ids") or {}
    if not props:
        return []

    out: list[dict[str, Any]] = []
    for name, meta in props.items():
        if not isinstance(meta, dict):
            continue
        raw = attrs.get(name)
        if raw in (None, "", [], {}):
            continue
        # 飞书多选/关联记录都可能给数组，取第一个可读值
        if isinstance(raw, list):
            vals = [str(v).strip() for v in raw if str(v or "").strip()]
        else:
            vals = [str(raw).strip()]
        if not vals:
            continue
        text = vals[0]
        pid = int(meta.get("pid") or 0)
        vid_map = value_ids.get(str(pid)) or {}
        vid = vid_map.get(text)
        if vid is None:
            # 值不在映射表：仍然提交，vid 留 0，后台会要求人工确认
            vid = 0
        out.append(
            {
                "template_pid": int(meta.get("template_pid") or 0),
                "template_module_id": int(module_id),
                "ref_pid": int(meta.get("ref_pid") or 0),
                "pid": pid,
                "vid": int(vid),
                "value": "",
                "value_unit": "",
                "content": text,
            }
        )
    return out


def _build_properties(task: dict[str, Any]) -> list[dict[str, Any]]:
    """组装类目属性数组 ``goods_properties``。

    优先级：

    1. ``goods_properties`` —— 抓包拿到的完整结构，直接透传，最稳；
    2. ``商品属性模板`` + ``上架属性`` —— 用**接口实时拉的类目模板**做映射（正路）；
    3. ``上架属性`` + ``property_map.json`` —— 本地映射表离线兜底；
    4. ``品牌`` + ``品牌属性pid`` —— 只填品牌一条的老兜底。

    第 2 条和第 3 条干的是同一件事，区别只在 ID 从哪来：

    - 第 2 条：``GET /draco-ms/mms/template/mall`` 返回该类目全部属性，
      含 ``template_pid`` / ``pid`` / ``ref_pid`` 和各属性的 ``vid`` 候选值。
      **类目一换自动跟着变，不用维护任何表。**
    - 第 3 条：靠 ``pdd/data/property_map.json`` 手工维护。接口拉不到时兜底。

    ``template_pid`` 一定随类目变化——同一个「品牌」属性，口水巾类目是
    ``342227``、婴童尿裤类目是 ``121407``。所以第 2 条永远是首选。
    """
    explicit = task.get("goods_properties")
    if isinstance(explicit, list) and explicit:
        return [dict(item) for item in explicit if isinstance(item, dict)]

    attrs = _platform_attributes(task)

    # 第 2 条：接口拉来的类目模板（调用方在 _run_once 里塞进 task）
    template = task.get("商品属性模板")
    if isinstance(template, dict) and template and isinstance(attrs, dict) and attrs:
        from ..attr import AttrError, build_properties

        try:
            built = build_properties(template, attrs)
        except AttrError as exc:
            # 多选属性 / 形态不支持：attr 层抛 ValueError 子类，这里翻成编排层错误，
            # 让它带着可读原因中止，而不是被后面的兜底路径吞成「空属性」。
            raise PublishError(str(exc)) from exc
        if built:
            return built

    # 第 3 条：本地映射表
    if isinstance(attrs, dict) and attrs:
        # cat_id 可能缺失或不是数字（业务表填错），这里不能因此中断发布
        cat_id = 0
        try:
            cat_id = _as_int(_first(task, "cat_id", "类目id", default=0), key="cat_id", default=0)
        except PublishError:
            cat_id = 0
        if not cat_id:
            cats = task.get("cat_ids") or []
            if isinstance(cats, list) and cats:
                # 取最后一个非 0 的，即末级类目
                for c in reversed(cats):
                    try:
                        v = _as_int(c, key="cat_ids", default=0)
                    except PublishError:
                        continue
                    if v:
                        cat_id = v
                        break
        mapped = _attrs_to_properties(attrs, _load_property_map(), cat_id)
        if mapped:
            return mapped

    brand = _first(task, "品牌", "brand")
    if not brand:
        return []

    pid = _as_int(
        _first(task, "品牌属性pid", "brand_pid", default=BRAND_PROPERTY_PID),
        key="品牌属性pid",
        default=BRAND_PROPERTY_PID,
    )
    # 结构来自抓包：每条属性是 {template_pid, template_module_id, ref_pid, pid, vid, content}
    return [
        {
            "template_pid": pid,
            "template_module_id": 0,
            "ref_pid": pid,
            "pid": pid,
            "vid": 0,
            "content": str(brand),
        }
    ]


def _price_multipliers(task: dict[str, Any]) -> tuple[float, float, float]:
    """三档价格的倍数：``拼单价 / 单买价 / 参考价`` 相对**原价**的倍率。

    业务口径（2026-12-04 定）：拼单价 = 原价 × 2，单买价 = 原价 × 4，
    商品参考价 = 原价 × 8。想改口径就传 ``价格倍数``：

    - 列表：``[2, 4, 8]``（依次是 拼单/单买/参考）；
    - 字典：``{"拼单": 2, "单买": 4, "参考": 8}``；
    - 单值：``1.5`` 表示三档同倍率（一般不这么用）。

    传 ``价格倍数: [1, 1, 1]`` 就退化成「三档都等于原价」（平台会因
    「单买价必须 ≥ 拼单价 + 1 元」自动纠偏，见 :func:`_price_tiers`）。
    """
    default = (2.0, 4.0, 8.0)
    raw = task.get("价格倍数")
    if raw in (None, "", [], {}):
        raw = task.get("price_multipliers")
    if raw in (None, "", [], {}):
        return default
    try:
        if isinstance(raw, dict):
            multi = raw.get("拼单", raw.get("multi", raw.get("multi_price", default[0])))
            single = raw.get("单买", raw.get("single", raw.get("price", default[1])))
            market = raw.get("参考", raw.get("market", raw.get("market_price", default[2])))
            return float(multi), float(single), float(market)
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            return float(raw[0]), float(raw[1]), float(raw[2])
        value = float(raw)
        return value, value, value
    except (TypeError, ValueError):
        return default


def _price_tiers(
    base_cents: int,
    task: dict[str, Any],
    *,
    ratio: float = 1.0,
) -> tuple[int, int, int]:
    """原价（分）→ ``(拼单价, 单买价, 参考价)``，单位分。

    平台两条硬规则在这里兜住（踩过 ``4000000``）：

    1. 单买价 ≥ 拼单价 + 100 分（1 元）——倍率写得再离谱也不会被拒；
    2. 参考价 > 单买价——否则 submit 报「规格单买价格必须小于参考价」。

    :param ratio: 规格倍率（如「2 件装」= 2），在乘三档倍率之前先放大原价。
    """
    base = max(0, int(base_cents or 0))
    m_multi, m_single, m_market = _price_multipliers(task)
    scaled = base * max(0.0, float(ratio))
    multi = int(round(scaled * m_multi))
    single = int(round(scaled * m_single))
    market = int(round(scaled * m_market))
    if multi > 0:
        single = max(single, multi + 100)
        market = max(market, single + 100)
    return multi, single, market


def _build_skus(task: dict[str, Any]) -> list[Sku]:
    """组装 SKU 列表。

    - ``skus`` 显式给出时（``[{price, quantity, weight, spec}]``）直接用；
    - 否则用单 SKU：**原价** = 售价，再按 :func:`_price_tiers` 展开成三档。

    三档价语义（2026-12-04 定，替代旧的「单买价 = 拼单价 + 1 元」）：

    ==============  ==========================  ==================================
    字段             含义                        口径 / 平台校验
    ==============  ==========================  ==================================
    ``multi_price`` 拼单价（两人团价）         **原价 × 2**，必须 > 0
    ``price``       单买价                     **原价 × 4**，必须 ≥ 拼单价 + 100 分
    ``market_price`` 商品参考价（商品级）      **原价 × 8**，必须 > 单买价
    ==============  ==========================  ==================================

    倍率可用 ``价格倍数`` 覆盖（见 :func:`_price_multipliers`）；缺省 2/4/8。
    """
    raw_skus = task.get("skus")
    if isinstance(raw_skus, list) and raw_skus:
        return [
            Sku(
                price=_as_cents(_first(item, "price", "单买价"), key="skus.price"),
                multi_price=_as_cents(_first(item, "multi_price", "拼团价", "售价"), key="skus.multi_price"),
                quantity=_as_int(_first(item, "quantity", "库存"), key="skus.quantity"),
                weight=_as_int(_first(item, "weight", "重量克"), key="skus.weight"),
                out_sku_sn=str(_first(item, "out_sku_sn", "聚水潭_编码", "编码", default="") or ""),
                thumb_url=str(_first(item, "thumb_url", "规格图", default="") or ""),
            )
            for item in raw_skus
            if isinstance(item, dict)
        ]

    price = _money(task, cents_keys=("售价", "价格", "price"), yuan_keys=("售价元", "price_yuan"), key="售价")
    # 库存统一 2000（见 ``_default_stock``）；不再读 task 里的「库存/现货库存」
    quantity = _default_stock()
    weight_g = _as_int(_first(task, "重量克", "sku_weight_g", "weight_g"), key="重量克")

    # 三档价：原价 = 售价；拼单价 = 原价×2、单买价 = 原价×4、参考价 = 原价×8（可配置）。
    multi, single, _market = _price_tiers(price, task)
    return [
        Sku(
            price=single,
            multi_price=multi,
            quantity=quantity,
            weight=weight_g,
        )
    ]



def _default_stock() -> int:
    """所有 SKU 统一使用的库存数（默认 2000）。

    2026-12-05 业务决定：**库存全默认 2000**，不再读飞书的「现货库存」。
    原因：飞书那列写 1000，`quantity_delta` 也发了 1000，但上架后商家后台
    显示库存 0 —— 那列的值和平台真实库存对不上，继续透传只是把错的数字
    搬到平台。统一铺一个保守备货量，缺货了后台再调。

    需要临时改数量时用环境变量 ``PDD_DEFAULT_STOCK``，别改代码。
    """
    raw = os.getenv("PDD_DEFAULT_STOCK")
    if raw:
        try:
            value = int(float(raw))
            if value > 0:
                return value
        except (TypeError, ValueError):
            logger.warning("步骤:PDD_DEFAULT_STOCK=%r 不是正整数，回退 2000", raw)
    return DEFAULT_STOCK


def _spec_row_index(task: dict[str, Any], width: int) -> dict[tuple[str, ...], dict[str, Any]]:
    """把飞书的「规格模板_list」建成「取值元组 → 规格行」索引。

    飞书表里**一行 = 一个规格组合**，每行带自己的 ``聚水潭_编码``、
    ``现货库存``、``规格图``。这几项都是逐 SKU 独立的：

    - 编码：聚水潭里每个 SKU 一个独立编码，不是主编码加后缀
    - 库存：每个组合各自的实际库存，不能按总数均分
    - 规格图：每个组合自己的图

    早期生成多 SKU 时没回查这张表，导致编码全空、库存靠均分、规格图缺失。
    """
    specs = task.get("规格模板_list")
    if not isinstance(specs, dict) or not specs:
        return {}
    index: dict[tuple[str, ...], dict[str, Any]] = {}
    for row in specs.values():
        if not isinstance(row, dict):
            continue
        values: list[str] = []
        for i in range(1, width + 1):
            v = row.get(f"规格参数{i}_选择")
            if v is None:
                v = row.get(f"规格参数{i}-选择")
            values.append(str(v or "").strip())
        if any(values):
            index[tuple(values)] = row
    return index


def _row_price_cents(row: dict[str, Any], combo_key: Sequence[str]) -> int:
    """规格行自带的「价格」（**元**）→ 分；没填返回 0，填错直接抛。

    为什么单独抽出来：飞书规格模板表「一行一个规格组合」，价格是逐行填的
    （「洗护瓶 19.9」这种）。多 SKU 若只拿商品级 ``售价``（= 第一行价）当基准
    再乘倍数，所有 SKU 会被拉成同一个价 —— 1 件 10 元 / 2 件 20 元的商品
    会变成两条 10 元（2026-12-07 修）。

    返回 0 表示「这一行没填价格」，由调用方决定是退回商品级基准还是报错；
    填了但不是数字（``"10元"``/``"￥10"``）一律抛，避免静默按 0 或按错值发出。
    """
    raw = row.get("价格")
    if raw in (None, ""):
        return 0
    try:
        return int(round(float(str(raw).strip().replace(",", "")) * 100))
    except (TypeError, ValueError) as exc:
        raise PublishError(
            "规格「%s」的「价格」不是合法金额: %r（该列按**元**填，如 19.9）"
            % ("/".join(combo_key), raw)
        ) from exc


def _fmt_combo_keys(keys: Sequence[tuple[str, ...]]) -> str:
    """把组合键列表拼成人能读的一句话（报错和日志共用）。"""
    return "、".join("/".join(k) for k in keys) or "(空)"


def _to_float(value: Any, default: float) -> float:
    """宽松转 float；空值/脏值都给 ``default``（价格倍数来自业务表，不能因为
    一格写错就整单崩）。"""
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _spec_image_indices(names: list[str], paths: Sequence[str]) -> list[int]:
    """只按规格参数值和不含扩展名的文件名精确匹配，保留原始下标用于取回上传结果。"""
    by_name: dict[str, int] = {}
    for index, path in enumerate(paths):
        # URL 先去掉签名参数并还原中文。不能删掉名称内部的空格、括号或连字符，
        # 否则「1-4片」和「14片」会使用同一张图。重复文件名只保留首张。
        filename = unquote(urlparse(path).path) if path.startswith(("http://", "https://")) else path
        by_name.setdefault(Path(filename).stem, index)

    selected, missing = [], []
    for name in names:
        index = by_name.pop(name, None)
        if index is None:
            missing.append(name)
        else:
            selected.append(index)
    if missing:
        raise _PreflightError("缺少同名规格图：" + "、".join(missing) + "。请核对规格图文件名。")
    return selected


def _select_spec_images(
    task: dict[str, Any], paths: list[str] | None = None, *, asset_dir: Path | None = None,
) -> list[str]:
    """预览和正式上架共用。目录传分流结果，直接清单从任务取，只给尚未绑定的行配图。"""
    rows = task.get("规格模板_list")
    used_urls: set[str] = set()
    names: list[str] = []
    if isinstance(rows, dict) and rows:
        # 与 _build_multi_skus 使用相同的参数值。飞书的行键可能是记录编号，
        # 多维规格按上游 spec_process.flatten_spec_leaves 的顺序用短横线连接。
        index = _spec_row_index(task, 3)
        if len(index) != len(rows):
            raise _PreflightError("规格参数选择值为空或重复，请核对规格明细。")
        for values, row in index.items():
            name = "-".join(v for v in values if v)
            url = str(row.get("规格图") or "").strip()
            if url.startswith(("http://", "https://")):
                if url in used_urls:
                    raise _PreflightError(f"规格「{name}」与其他规格重复绑定同一张图，请核对规格图。")
                used_urls.add(url)
            else:
                names.append(name)
    else:
        # 手工任务只给顶层规格时，沿用发布时的参数解析，避免为检查文件名请求平台。
        from ..spec import SpecName, build_spec_combinations, parse_spec_selections

        selections = parse_spec_selections(task, [SpecName(0, "本地校验", is_recommended=True)])
        if not selections:
            return paths if paths is not None else _as_list(task.get("规格图"))
        names = ["-".join(v.spec_name for v in combo) for combo in build_spec_combinations(selections)]

    if paths is None:
        paths = [str(p).strip() for p in _as_list(task.get("规格图"))]
    # 对照上传器解析相对路径。重复路径、已绑定的 URL 和不存在的文件不能再占一个图位。
    candidates = []
    seen: set[Path] = set()
    for path in paths:
        if path.startswith(("http://", "https://")):
            if path in used_urls:
                continue
            used_urls.add(path)
        else:
            local = (Path(asset_dir or ".") / path).resolve()
            if local in seen or not local.is_file():
                continue
            seen.add(local)
        candidates.append(path)
    return [candidates[i] for i in _spec_image_indices(names, candidates)]


def _check_feishu_template(
    task: dict[str, Any], *, app_token: str | None, table_id: str | None, record_id: str | None,
) -> None:
    """上游准备完成后模版仍可能被改名或删除。重新查询关联表，不凭已缓存的属性判成功。"""
    from .feishu import build_loader, flatten_field

    name_field = _first(task, "属性模版名称", "属性模板名称")
    link = _first(task, "属性模版表", "属性模板表")
    if not (record_id or task.get("记录id") or task.get("record_id") or name_field or link):
        # 没有关联飞书商品的手工参数只检查拼多多类目，不需要飞书凭据。
        return
    name = str(flatten_field(name_field) or "").strip()
    if not name:
        raise _PreflightError("飞书「属性模版名称」为空，请填写后重试。")
    if not link:
        raise _PreflightError(f"飞书「属性模版表」链接为空，无法核对「{name}」。")
    try:
        loader = build_loader(app_token=app_token, table_id=table_id)
        templates = loader.load_attr_template({**task, "属性模版表": link})
    except Exception as exc:
        # 飞书的解析异常可能包含完整表链接，只保留错误类型供运营定位。
        raise _PreflightError(
            f"飞书属性模版表读取失败（{type(exc).__name__}），请检查「{name}」的表链接和权限。"
        ) from exc
    if name not in templates:
        raise _PreflightError(f"飞书属性模版表中找不到「{name}」，请核对属性模版名称。")
    if not (task.get("上架属性") or task.get("attributes")):
        task["上架属性"] = templates[name]
    if not _attribute_names(task):
        raise _PreflightError(f"飞书属性模版「{name}」没有可核对的上架属性，请补齐属性值。")


def _platform_attributes(task: dict[str, Any]) -> dict[str, Any]:
    """预检和属性组装共用同一份过滤结果，不修改飞书原始行。"""
    attrs = task.get("上架属性") or task.get("attributes") or {}
    if not isinstance(attrs, dict):
        raise _PreflightError("上架属性格式错误，应为属性名与属性值组成的对象。")
    return {
        str(key).strip(): value for key, value in attrs.items()
        if str(key).strip() not in PDD_ATTRIBUTE_METADATA_FIELDS
    }


def _attribute_names(task: dict[str, Any]) -> list[str]:
    return [
        key for key, value in _platform_attributes(task).items()
        if value not in (None, "", [], {}) and str(value).strip()
    ]


def _check_platform_names(names: list[str], template: dict[str, Any], cat_id: int) -> None:
    """与 attr.build_properties 使用相同的 name_alias，防止未知字段被组装器静默跳过。"""
    from ..attr import iter_properties

    available = {str(prop.get("name_alias") or "").strip() for _, prop in iter_properties(template)}
    available.discard("")
    if not available:
        raise _PreflightError(f"拼多多类目 {cat_id} 的属性模板为空，无法核对：" + "、".join(names))
    missing = [name for name in names if name not in available]
    if missing:
        raise _PreflightError(f"拼多多类目 {cat_id} 的属性表中找不到：" + "、".join(missing))


def _limit_combos_to_rows(
    combos: list[list[Any]],
    row_index: dict[tuple[str, ...], dict[str, Any]],
    task: dict[str, Any],
) -> tuple[list[list[Any]], list[tuple[str, ...]]]:
    """用「规格模板_list」的实际行限定 SKU 组合，返回 ``(保留的组合, 被丢弃的键)``。

    为什么必须裁
    ------------
    ``build_spec_combinations`` 是**笛卡尔积**：款式[A,B] × 尺寸[M,L] 必得 4 个
    组合。但飞书规格模板表是「一行一个真实在售组合」，源表只填 A/M、B/L 时，
    A/L、B/M 是我们自己编出来的 —— 它们没有聚水潭编码、没有价格，库存只能吃
    默认 2000。上线后店铺里就凭空多出两个本不存在的可售规格（2026-12-07 修）。

    判定规则
    --------
    - 没有明细表（``row_index`` 为空）→ 原样返回，保持笛卡尔积老行为；
    - 一条组合都匹配不上 → 抛错。这说明顶层「规格参数N-选择」和明细行的
      「规格参数N-选择」不是同一套写法，继续跑就是**全部虚构 SKU**；
    - 部分缺失 → 默认跳过并 warning；``规格组合严格``（或 ``spec_strict_combos``）
      为真时抛错，让运营把缺的组合补进表里。
    """
    if not row_index:
        return list(combos), []

    combo_keys = [tuple(sv.spec_name for sv in combo) for combo in combos]
    # **按规格明细表的行顺序重排**（2026-12-15 修顺序乱）。
    #
    # 以前 kept 按 combos（笛卡尔积）的顺序，单维时通常和飞书行序一致，
    # 但二维（颜色 × 尺码）时笛卡尔积是「按第一维分组」，飞书表若按别的方式
    # 排序（如手工拖行、按排序字段），线上 SKU 顺序就会乱。
    # row_index 是按 task["规格模板_list"] 的 dict 顺序建的，这里按它的
    # 顺序取组合，SKU 顺序就与飞书明细行一致。
    by_key: dict[tuple[str, ...], list[list[Any]]] = {}
    for combo, key in zip(combos, combo_keys):
        by_key.setdefault(key, []).append(combo)
    kept: list[list[Any]] = []
    for key in row_index:
        kept.extend(by_key.get(key, []))
    dropped = [key for key in combo_keys if key not in row_index]

    if not kept:
        raise PublishError(
            "规格明细行与规格组合完全对不上：明细表里有 %s，按规格参数展开得到的是 %s。"
            "请核对表里「规格参数N-选择」与顶层「规格参数N-选择」是不是同一套写法。"
            % (_fmt_combo_keys(list(row_index)[:3]), _fmt_combo_keys(combo_keys[:3]))
        )
    # 明细表有、组合里没有：说明顶层「规格参数N-选择」没把这些值列全（少卖 SKU），
    # 与「多造 SKU」是两个方向的问题，单独提一句方便运营核对。
    combo_key_set = set(combo_keys)
    orphan = [key for key in row_index if key not in combo_key_set]
    if orphan:
        logger.warning(
            "步骤:规格明细表有 %d 行没进入组合（顶层「规格参数N-选择」可能没列全）：%s",
            len(orphan),
            _fmt_combo_keys(orphan[:8]),
        )
    if dropped:
        detail = "规格组合在明细表里没有对应行，已跳过：%s（共 %d 个）" % (
            _fmt_combo_keys(dropped[:8]),
            len(dropped),
        )
        if str(task.get("规格组合严格") or task.get("spec_strict_combos") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            raise PublishError(
                detail + "。当前开着「规格组合严格」，请把这些组合补进「规格模板_list」，"
                "或关掉该开关接受跳过。"
            )
        logger.warning("步骤:%s", detail)
    return kept, dropped


def _build_multi_skus(
    task: dict[str, Any],
    cli: PddClient,
    cat_id: int,
    *,
    base_cents: int,
    total_quantity: int,
    weight_g: int,
) -> list[Sku]:
    """按业务表里的规格字段生成多 SKU（每个规格组合一条 ``skus[]``）。

    数据来源：

    1. ``/glide/v2/mms/query/spec/name/list`` 拉类目可用的规格名（带 id）；
    2. ``parse_spec_selections`` 把「规格参数N-名称/选择」解析成「规格名 → 候选值」；
    3. 笛卡尔积展开成组合，每个组合生成一条 SKU —— **但会被规格明细行裁剪**：
       有 ``规格模板_list`` 时只保留表里真实存在的组合（见
       :func:`_limit_combos_to_rows`）。否则源表只填 A/M、B/L 时，笛卡尔积会
       凭空造出 A/L、B/M 两个没有编码、没有价格、库存吃默认值的可售规格。

    价格（**逐行取**，2026-12-07 修）：飞书规格模板表是「一行一个组合」，
    ``价格`` 列是按行填的（1 件 10 元 / 2 件 20 元 很常见）。所以每个组合先取
    该行自己的 ``价格``（元→分）当原价；只有整列都没填时才退回商品级
    ``base_cents``。行价彼此不同说明运营已按行定价，此时不再乘 ``规格倍数``
    （否则二次放大）；行价全部相同则保持老口径「行价 × 规格倍数」。
    最后都过 :func:`_price_tiers` 展开三档（拼单 = 原价×2 / 单买 = 原价×4 /
    参考价 = 原价×8）。

    库存：**不按 SKU 均分**（2026-12-05 业务决定所有 SKU 统一 2000，见
    :func:`_default_stock`）。``total_quantity`` 只为兼容旧调用方保留，不参与计算。
    解析不到规格时返回空列表，调用方据此退回单 SKU。
    """
    from ..spec import build_spec_combinations, list_spec_names, parse_spec_selections

    # 类目规格名接口（``spec/name/list``）会回 40002/54001。撞上了**不能静默返回空**——
    # 上层会因此退回单 SKU（``spec=""``），而支持规格的类目会以
    # 「13000005 规格的规格类型信息不一致」整单拒收（2026-12-05 真机踩到）。
    #
    # 频控的成因多半不是「频率太高」，而是**手上根本没有 anti-content**：
    # 这个接口属于风控查询类（``client.ensure_anti`` 的 docstring 写着「被风控的
    # 查询类接口在调用前先来这一下」），上架链路没注入过就必然被拒。
    # 所以重试时先补采一份凭证，而不是干等。
    cooldown = float(os.getenv("PDD_RATE_COOLDOWN_SEC") or "45")
    names: list[Any] = []
    for attempt in range(1, 4):
        try:
            names = list_spec_names(cli, cat_id)
            break
        except PddRateLimited as exc:
            if attempt >= 3:
                logger.warning("步骤:类目规格名持续频控，放弃 %s", exc)
                raise
            logger.warning(
                "步骤:类目规格名频控，刷新 anti-content 后重试（第 %d 次）", attempt
            )
            _refresh_anti(cli)
            time.sleep(max(0.0, cooldown))
        except Exception as exc:  # noqa: BLE001 — 非频控异常按「查不到」处理
            logger.warning("步骤:类目规格名拉取失败 %s: %s", type(exc).__name__, exc)
            return []
    if not names:
        return []

    selections = parse_spec_selections(task, names)
    if not selections:
        return []

    # 登记**每个规格值**，拿它的 ``spec_id``（``spec/by/name`` 的 result 就是它）。
    # 这一步不能省：平台要求规格值在本类目下登记过，否则 ``spec_id=0 +
    # is_custom=1`` 会被判「13000005 规格的规格类型信息不一致」。
    # 实测：`{"parent_id":1218,"name":"洗护瓶","cat_id":15394}` -> 6104073234；
    # 同一个值重复调用返回同一个 id（幂等）。
    from ..spec import register_spec_group

    value_ids: dict[tuple[int, str], int] = {}
    for spec_name, values in selections:
        for value in values:
            spec_id = register_spec_group(
                cli,
                cat_id=cat_id,
                parent_id=spec_name.id,
                name=value,
            )
            if spec_id:
                value_ids[(spec_name.id, value)] = spec_id
            logger.info(
                "步骤:登记规格值 %s=%s -> spec_id=%s",
                spec_name.name,
                value,
                spec_id,
            )
    if not value_ids:
        logger.warning("步骤:所有规格值都没登记成功，退回自定义值（可能被平台拒 13000005）")

    try:
        combos = build_spec_combinations(selections, value_ids=value_ids)
    except ValueError:
        return []
    if not combos:
        return []

    # 飞书规格模板表：一行一个**真实**组合，带独立的 聚水潭_编码 / 现货库存 /
    # 规格图 / 价格。笛卡尔积会造出源表没有的组合，所以先按明细行裁一次。
    row_index = _spec_row_index(task, len(combos[0]))
    combos, _dropped = _limit_combos_to_rows(combos, row_index, task)
    count = len(combos)
    if not count:
        return []

    # 规格阶梯价：业务上常见「1 件按原价，2/4/8 件装成倍加价」。
    # 字段写法见 _sku_multiplier_map，未给时全部 1.0（老行为不变）。
    multiplier_map = _sku_multiplier_map(task, selections)
    scale_weight = str(task.get("规格倍数计重量") or "").strip().lower() in {"1", "true", "yes", "on"}
    # 逐行价格（元 → 分）：业务表按**规格行**填价，必须逐行取；统一用商品级
    # ``售价``（那只等于第一行的价）会让 1 件/2 件 的 SKU 变成同一个价。
    row_prices: dict[tuple[str, ...], int] = {}
    for key, row in row_index.items():
        cents = _row_price_cents(row, key)
        if cents > 0:
            row_prices[key] = cents
    used_keys = {tuple(sv.spec_name for sv in combo) for combo in combos}
    missing_price = [key for key in row_index if key in used_keys and key not in row_prices]
    if row_prices and missing_price:
        # 一半有价一半空 = 数据没填全。继续跑会让同一商品的两条 SKU 用两种口径
        # 定价（一条行价、一条商品级基准），错价且事后查不出来，所以在保存前终止。
        raise PublishError(
            "规格价格没有填全：%s 缺「价格」（其它规格行已填）。"
            "请把规格模板表每行的「价格」补齐，或整列都不填（走商品级售价）。"
            % "、".join("/".join(k) for k in missing_price[:5])
        )
    # 行价彼此不同 = 运营已按行定价 → 再乘「规格倍数」会二次放大
    priced_by_row = len(set(row_prices.values())) > 1

    skus: list[Sku] = []
    for combo in combos:
        # 倍数有两处用途：价格档位、重量缩放。行价优先时只关掉价格那一路，
        # 重量仍按业务配置的倍数走（两者语义独立）。
        # 按「组合的第一组规格值」查表，不能按组合下标取 —— 两维规格时列表长度
        # 等于第一组候选值数、组合数是乘积，下标必然错位（2026-12-07 修）。
        weight_ratio = multiplier_map.get(combo[0].spec_name, 1.0)
        combo_key = tuple(sv.spec_name for sv in combo)
        spec_row = row_index.get(combo_key) or {}
        price_ratio = weight_ratio
        row_base = row_prices.get(combo_key)
        if row_base:
            if priced_by_row and price_ratio != 1.0:
                logger.warning(
                    "步骤:规格「%s」按行定价 %d 分，忽略规格倍数 %s（避免二次放大）",
                    "/".join(combo_key), row_base, price_ratio,
                )
                price_ratio = 1.0
            multi, single, _market = _price_tiers(row_base, task, ratio=price_ratio)
        else:
            multi, single, _market = _price_tiers(base_cents, task, ratio=price_ratio)

        # 库存：**统一 2000**（2026-12-05 业务决定）。
        # 为什么不取飞书「现货库存」：那个值对不上平台真实库存——
        # 飞书写 1000、`quantity_delta` 也发了 1000，上架后后台显示 0。
        # 与其带着一个错的数字发出去，不如统一按店里的默认备货量铺满。
        # 要按 SKU 精细控库存时，改这里或用 ``PDD_DEFAULT_STOCK`` 覆盖。
        quantity = _default_stock()
        spec_row_qty = spec_row.get("现货库存")
        if spec_row_qty not in (None, ""):
            logger.info(
                "步骤:规格「%s」飞书库存=%s（忽略，统一按 %d 发）",
                "/".join(combo_key), spec_row_qty, quantity,
            )

        skus.append(
            Sku(
                price=single,
                multi_price=multi,
                quantity=quantity,
                weight=int(round(weight_g * weight_ratio)) if scale_weight else weight_g,
                # 聚水潭编码逐 SKU 独立，直接取该规格行的值，不拼后缀
                out_sku_sn=str(spec_row.get("聚水潭_编码") or "").strip(),
                thumb_url=str(spec_row.get("规格图") or "").strip(),
                spec=combo,
            )
        )
    logger.info(
        "步骤:SKU顺序 count=%d %s",
        len(skus),
        [
            "/".join(str(sv.spec_name) for sv in sku.spec)
            for sku in skus[:20]
        ],
    )
    return skus


def _sku_multiplier_map(
    task: dict[str, Any],
    selections: Sequence[tuple[Any, Sequence[str]]],
) -> dict[str, float]:
    """解析价格倍数，返回「第一组规格值 → 倍数」。

    支持两种写法（键名任选 ``规格倍数`` / ``sku_multipliers``）：

    1. 列表：按**第一组规格的候选值顺序**对齐，如
       ``"规格倍数": [1, 2, 4, 8]``（对应「1件/2件/4件/8件」）；
    2. 字典：按规格值文本取，如
       ``"规格倍数": {"1件": 1, "2件": 2, "4件": 4, "8件": 8}``。

    为什么返回 dict 而不是 list：原来返回 list，调用方按**笛卡尔积的全局下标**
    取值。两维规格（款式[1盒,2盒] × 颜色[红,蓝]）时列表长度只有 2、组合数却有 4，
    下标立刻错位 —— 「1盒/蓝」会拿到「2盒」的倍数。改成按组合的第一组值查表后，
    与 docstring 描述的语义一致（2026-12-07 修）。
    """
    raw = task.get("规格倍数")
    if raw in (None, "", [], {}):
        raw = task.get("sku_multipliers")

    first_values = [
        str(v).strip() for v in ((selections[0][1] if selections else []) or [])
    ]
    if not first_values:
        return {}
    if raw in (None, "", [], {}):
        return {value: 1.0 for value in first_values}
    if isinstance(raw, dict):
        return {value: _to_float(raw.get(value), 1.0) for value in first_values}
    if isinstance(raw, (list, tuple)):
        return {
            value: (_to_float(raw[index], 1.0) if index < len(raw) else 1.0)
            for index, value in enumerate(first_values)
        }
    single = _to_float(raw, 1.0)
    return {value: single for value in first_values}


def _propertys_tid(task: dict[str, Any]) -> int:
    """属性模板总 ID（``propertys_tid``）。

    优先用模板接口返回的 ``result.id``——那是拼多多给这个类目的模板编号，
    新建商品时会变。``task`` 里显式给了才用它（比如手工复现某次抓包）。
    """
    explicit = _as_int(_first(task, "propertys_tid", default=0), key="propertys_tid")
    if explicit:
        return explicit
    template = task.get("商品属性模板")
    if isinstance(template, dict) and template:
        from ..attr import template_tid

        return template_tid(template)
    return 0


def _draft_category(task: dict[str, Any], client: PddClient | None) -> tuple[int, list[int]]:
    """校验和组装草稿共用类目解析，确保两次使用同一末级类目。"""
    # 类目：优先显式 ID；没有就按类目文本**线上实时解析**（不再查本地映射表）。
    # 飞书商品表带「完整类目」= A>B>C，逐级匹配只要 3 次请求；本地表已经废弃，
    # 因为新增类目永远补不上（实测 927 件里 685 件卡在这）。
    if client is not None and not _first(task, "cat_id", "类目ID", "cat_id_int", default=0):
        path_text = _first(
            task, "完整类目", "类目路径", "cat_path", "full_cat_path", default=""
        )
        lv1 = _first(task, "1级类目", "一级类目", "cat1", default="")
        lv2 = _first(task, "2级类目", "二级类目", "cat2", default="")
        lv3 = _first(task, "3级类目", "三级类目", "cat3", default="")
        if path_text or (lv1 and lv2):
            try:
                from ..category_online import cat_payload_online

                resolved = cat_payload_online(
                    client, full_path=path_text, level1=lv1, level2=lv2, level3=lv3
                )
                task["cat_id"] = resolved["cat_id"]
                task["cat_ids"] = resolved["cat_ids"]
                # cats 是平台展示用的层级名，末位必须 None（与抓包结构一致）
                task["cats"] = resolved["cats"]
            except Exception:  # noqa: BLE001 — 解析不了就往下走原有兜底逻辑
                pass

    # 类目：优先显式 ID 数组；只给 cat_id 时构造成四级结构（最后一级补 0）
    cat_ids = [_as_int(v, key="cat_ids") for v in _as_list(_first(task, "cat_ids", default=[]))]
    cat_id = _as_int(_first(task, "cat_id", "类目ID", "cat_id_int", default=0), key="cat_id")
    if not cat_id and cat_ids:
        cat_id = next((value for value in reversed(cat_ids) if value), 0)
    if not cat_ids and cat_id:
        cat_ids = [cat_id]
    return cat_id, cat_ids


def _fetch_draft_template(
    client: PddClient, cat_id: int, gid: int | str, commit_id: int | str, *, required: bool,
) -> dict[str, Any]:
    """复用原有模板请求和重试策略。有待核对的字段时，读取失败必须终止。"""
    # 属性模板（``propertys_tid`` 的来源）。撞频控时必须重试：
    # ``propertys_tid=0`` 会被平台判成「没选类目属性模板」，保存直接失败。
    # 2026-12-05 真机就是因为这里静默吞了 40002，带着 tid=0 去保存被拒。
    from ..attr import fetch_template

    cooldown = float(os.getenv("PDD_RATE_COOLDOWN_SEC") or "45")
    for attempt in range(1, 4):
        try:
            return fetch_template(
                client,
                cat_id=cat_id,
                goods_commit_id=commit_id,
                goods_id=gid,
            )
        except PddRateLimited as exc:
            if attempt >= 3:
                logger.warning("步骤:属性模板持续频控，放弃 %s", exc)
                if required:
                    raise _PreflightError(f"拼多多类目 {cat_id} 的属性模板查询持续受限，请稍后重试。") from exc
                raise
            logger.warning(
                "步骤:属性模板频控，刷新 anti-content 后重试（第 %d 次）", attempt
            )
            _refresh_anti(client)
            time.sleep(max(0.0, cooldown))
        except Exception as exc:  # noqa: BLE001 — 类目真没属性模板时允许空
            if required:
                raise _PreflightError(
                    f"拼多多属性模板读取失败（类目 {cat_id}，{type(exc).__name__}），请检查类目或稍后重试。"
                ) from exc
            logger.warning(
                "步骤:属性模板拉取失败（按无属性模板继续）%s: %s",
                type(exc).__name__,
                exc,
            )
            return {}


def _register_detail_file_ids_serial(
    galerie: Any,
    detail_urls: Sequence[str],
) -> dict[str, int]:
    """串行登记详情图 ``file_id``；连续 3 次失败抛 PublishError 停止上架。

    成功会把连续失败计数清零；只有**连续**失败达到
    ``FILE_ID_FAILURE_ABORT_THRESHOLD`` 才中止，偶尔单张失败不影响后续。
    """
    file_ids: dict[str, int] = {}
    consecutive_failures = 0
    for url in detail_urls:
        try:
            fid = galerie.create_file_id(url)
            if not fid:
                raise GalerieError("create_file_id 未返回有效 file_id", body={})
            file_ids[url] = fid
            consecutive_failures = 0
        except Exception as exc:  # noqa: BLE001 — 连续 3 次才中止
            consecutive_failures += 1
            logger.warning(
                "步骤:详情图登记 file_id 失败（连续失败 %d/%d）%s: %s",
                consecutive_failures,
                FILE_ID_FAILURE_ABORT_THRESHOLD,
                type(exc).__name__,
                exc,
            )
            if consecutive_failures >= FILE_ID_FAILURE_ABORT_THRESHOLD:
                raise PublishError(
                    "详情图 file_id 连续 %d 次登记失败，停止上架：%s: %s"
                    % (consecutive_failures, type(exc).__name__, exc)
                ) from exc
    return file_ids


def build_draft_from_task_params(
    task_params: dict[str, Any],
    *,
    goods_id: int | None = None,
    goods_commit_id: str | int | None = None,
    image_urls: list[str] | None = None,
    client: PddClient | None = None,
    options: PublishOptions | None = None,
    detail_file_ids: dict[str, int] | None = None,
) -> GoodsDraft:
    """``task_params``（中文键）→ ``GoodsDraft``。

    :param goods_id: 覆盖 task_params 里的 ``goods_id``（建壳后回填）
    :param goods_commit_id: 同上
    :param image_urls: 已上传好的主图 + 图集 URL（第一张作主图，其余进 ``gallery``）
    :param client: 传了才会尝试多 SKU（需要拉类目规格名）；不传导则一律单 SKU
    :param options: 发布参数，包括详情页楼层和可选的文件登记开关。
    :param detail_file_ids: 已有的 ``url → file_id`` 映射（含空字典）直接使用。
        仅当未传映射、启用登记且提供客户端时才串行登记。
    """
    opts = options or PublishOptions()
    task = dict(task_params or {})

    gid = goods_id if goods_id is not None else _first(task, "goods_id", default=None)
    commit_id = (
        goods_commit_id
        if goods_commit_id is not None
        else _first(task, "goods_commit_id", "commit_id", default=None)
    )

    cat_id, cat_ids = _draft_category(task, client)
    # 主流程预检已取得本次草稿的模板。直接组装草稿的调用方仍可凭两个 ID 拉取。
    names = _attribute_names(task)
    if client is not None and cat_id and gid and commit_id and not task.get("商品属性模板"):
        task["商品属性模板"] = _fetch_draft_template(client, cat_id, gid, commit_id, required=bool(names))
    if names and "商品属性模板" in task:
        _check_platform_names(names, task["商品属性模板"] or {}, cat_id)

    # 类目名称：``完整类目`` / ``类目`` 用 > 切，与 cat_ids 对齐；缺的补 None
    raw_cats = _first(task, "cats", default=None)
    if isinstance(raw_cats, list) and raw_cats:
        cats: list[str | None] = [str(c) if c not in (None, "") else None for c in raw_cats]
    else:
        text = str(_first(task, "完整类目", "类目", "类目信息", default="") or "")
        # 只用「>」分级：类目名本身可能带斜杠（「布尿裤/尿垫」就是一级），
        # 按 "/" 切会把一级拆成两级，和 cat_ids 对不上。
        parts = [p.strip() for p in text.replace("＞", ">").split(">") if p.strip()]
        cats = parts or []

    # 图片：image_urls 优先（已上传结果），否则用 task_params 里的原始地址
    images = list(image_urls or [])
    if not images:
        images = [str(u) for u in _as_list(_first(task, "主图", "主图路径", "images", default=[]))]
        images += [
            str(u) for u in _as_list(_first(task, "详情图", "详情图路径", "gallery", default=[]))
        ]
    main_image = images[0] if images else ""
    gallery_urls = images[1:]

    # 原价（分）：业务表里的「售价」；三档价都在它基础上乘倍率。
    price = _money(task, cents_keys=("售价", "价格", "price"), yuan_keys=("售价元", "price_yuan"), key="售价")
    weight_g = _as_int(_first(task, "重量克", "sku_weight_g", "weight_g"), key="重量克")

    # 三档价：参考价（商品级）按倍率算（默认 原价×8），
    # 不再靠「单买价 + 10 元」兜底。业务表若另填了「市场价」且比单买价高，也认它。
    skus = _build_skus(task)

    # 多 SKU：只有显式给了 client（能拉类目规格名）才启用。
    #
    # **有规格数据时不许静默退回单 SKU**（2026-12-05 真机踩到）：
    # 之前 `_build_multi_skus` 拉规格名撞频控会返回空，代码就当「没有规格」退回
    # `_build_skus`，SKU 的 ``spec`` 变成空字符串；对支持规格的类目（15394 等）
    # 平台直接回 ``13000005 规格的规格类型信息不一致``，整单被拒。
    # 所以这里区分两种「空」：业务表本来就没规格 → 允许单 SKU；有规格却构建失败 → 报错。
    has_spec_data = bool(task.get("规格模板_list")) or bool(
        str(task.get("规格参数1-名称") or "").strip()
    )
    if client is not None:
        multi = _build_multi_skus(
            task,
            client,
            cat_id,
            base_cents=price,
            total_quantity=sum(s.quantity for s in skus),
            weight_g=weight_g,
        )
        if multi:
            skus = multi
        elif has_spec_data:
            raise PublishError(
                "业务表里有规格数据（规格模板_list / 规格参数1-名称），但类目规格名拉取或"
                "规格解析失败，生成不出带 spec 的 SKU。这类商品退回单 SKU 会被平台判成"
                "「规格类型信息不一致」（13000005），所以这里直接中止。"
                "常见原因是类目规格名接口撞频控（40002/54001），冷却后重跑即可。"
            )

    # 参考价必须在**最终 SKU 列表**定下来之后再算（2026-12-07 修）。
    # 之前 market 在 ``multi`` 替换 ``skus`` 之前就按「首行原价 × 8」算完了，
    # 于是行价 90 元那条 SKU 的单买价是 360 元、market 却还停在 80 元，
    # 违反平台「参考价必须高于单买价」的硬规则（submit 直接拒）。
    single_price = max((sku.price for sku in skus), default=0)
    market = _price_tiers(price, task)[2] if price else 0
    explicit_market = _money(
        task,
        cents_keys=("市场价", "market_price"),
        yuan_keys=("市场价元", "market_price_yuan"),
        key="市场价",
    )
    if explicit_market > single_price:
        market = explicit_market
    if single_price and market <= single_price:
        # 兜底：高行价 SKU 会把上限顶上去，补到「最高单买价 + 10 元」
        market = single_price + 1000
    if single_price and market <= single_price:  # 防御性断言：兜底失效就是 bug
        raise PublishError(
            "商品参考价必须高于最高单买价：market_price=%d 分，最高单买价=%d 分"
            % (market, single_price)
        )

    from .commit import GalleryImage  # 局部导入：避免循环 import 时的读序问题

    goods_name = str(_first(task, "商品标题", "标题", "goods_name", default="") or "")
    # **拼多多不使用短标题**（2026-12-05 业务确认）：二次加工数据时忽略这一列，
    # body 里的 ``tiny_name`` 也不带值。之前从「产品短标题」取值再规整成 8~20 字，
    # 除了让 body 多一个平台不认的字段，还会触发素材中心 ``material/create``
    # 那串注定失败的调用（新建壳必回 40002）。
    tiny_name = ""

    # 详情图（2026-12-02 关键发现）：**``gallery`` 是统一图库**，靠 ``type`` 区分——
    #   type=1 主图（轮播）  /  type=2 详情图
    # 之前一直往 goods_desc / detail_gallery 写，全被服务端忽略（save 返回 true 但
    # submit 仍报「详情图 0 张」）。改成 gallery 里带 type=2 的元素后，建壳商品一次提交成功。
    #
    # 分开的依据：task 里给了几张「主图」，``image_urls`` 的前 N 张就是主图，
    # 其余的是详情图（pipeline 上传时按「主图在前、详情图在后」拼的列表）。
    task_main = [str(u) for u in _as_list(_first(task, "主图", "主图路径", "images", default=[]))]
    task_detail = [
        str(u)
        for u in _as_list(_first(task, "详情图", "详情图路径", "detail_images", default=[]))
        if str(u).startswith("http")
    ]
    # ``image_urls`` 的拼接顺序是 **主图 → 详情图 → 规格图 → 白底图**
    # （见 ① 阶段的 ``raw_images``）。所以切片必须按各段长度**精确取**，
    # 不能用 ``images[len(task_main):]`` —— 那样会把规格图和白底图也算成详情图，
    # gallery 里凭空多出 2 个 type=2 元素（2026-12-05：22 = 5+15+1+1，
    # 期望 20 = 5+15）。
    n_main = len(task_main)
    n_detail = len(task_detail)
    main_urls = list(images[:n_main]) if n_main else list(images[:1])
    detail_urls = [
        str(u)
        for u in (list(images[n_main:n_main + n_detail]) if n_main else list(images[1:1 + n_detail]))
        if str(u).startswith("http")
    ] or task_detail

    # 轮播图必须 1~20 张，且**第一张主图也算轮播图**（image_url 只是封面引用）。
    # 实测漏掉它就会报「商品轮播图数量必须在1-20张之间」。
    #
    # **详情图必须进 gallery（type=2）——这是硬约束，不能省**
    # -----------------------------------------------------
    # 2026-12-07 照杰哥的想法把详情图改成「只走 decoration/commit/save」，
    # 实测证明行不通：
    #
    #     gallery = 5 张（只有主图）
    #     decoration/commit/save → 楼层写入成功，17 层，result=true
    #     submit → CommitError: 商品详情图数量必须在1-100张之间 (100143)
    #
    # 结论：**``submit`` 校验的是 ``gallery`` 里 ``type=2`` 的条数**，
    # ``decorationDetail`` / 独立接口写的楼层它不认。
    # 这与 2026-12-02 那次「详情图写进 goods_desc → submit 报详情图 0 张」是同一个判据。
    #
    # 所以改成 **双写**（两者的并集，不是二选一）：
    #   - ``gallery`` 带 type=2   → 让 submit 的数量校验通过（**必须**）；
    #   - ``decorationDetail`` + ``decoration/commit/save`` → 让详情页真的渲染出来。
    #
    # ``detail_via_decoration`` 现在的语义是「**额外**再走一遍独立接口」，
    # 而不是「把 gallery 里的 type=2 省掉」。关掉它只是不调独立接口，
    # gallery 的 type=2 照样保留。
    #
    # **2026-12-07 再修正：type=2 只放 1 张合规横图，不放原始长图**
    # ------------------------------------------------------------
    # 三个商品连续被审核驳回，驳回文案完全一致::
    #
    #     请重新上传第3张详情图，注意图片宽度应为480-1200px，高度应为1500px以内.
    #
    # ``gallery`` 里 ``type=2`` 是「商品详情图」位，**限宽 480-1200、限高 1500**，
    # 而详情页长图天生 1200x2000+，塞进去必然超限。
    #
    # 两个位置职责不同：
    #   ``gallery[] type=2``     合规横图（导航/预览用），本函数里只放 1 张；
    #   ``decorationDetail``     详情页楼层（消费者滑动的详情页），同样放全部。
    #
    # **为什么全部都要进 gallery**（2026-12-08 杰哥指出 + 手动抓包确认）：
    # 手动点「发布」时 ``gallery`` 里 type=2 是**全部详情图**（10 张），而且
    # **每一张都带 ``file_id``**：
    #
    #     {"url":"https://pfs.pinduoduo.com/L90k...","type":2,"file_id":92639360649}
    #
    # 之前为了绕开「第 N 张详情图尺寸不合规」的审核驳回，我把 gallery 砍成 1 张，
    # 结果后台商品详情图只显示 1 张——砍错了地方。
    #
    # 正确的解法是**图本身合规**：全部详情图在 ① 阶段已转成
    # 宽 ≤1200 / 高 ≤1500（见 pdd/image_prep.py），放进 gallery 不会再被驳。
    # 再加 ``garner/mms/file/create`` 登记 file_id，就与手动发布完全一致。
    from ..decorate import DecorationError, image_floor, image_size

    # 详情图的本地原图路径（① 阶段留下的），量宽高用。
    detail_local = [str(p) for p in _as_list(task.get("_详情图本地"))]

    gallery: list[GalleryImage] = [GalleryImage(url=u, type=1) for u in main_urls]

    # 独立构建草稿也遵守开关；跳过登记时仍按原顺序写入全部详情图。
    provided_file_ids = detail_file_ids is not None
    detail_file_ids = dict(detail_file_ids or {})

    if opts.file_id_enabled and not provided_file_ids and client is not None:
        try:
            galerie = PddGalerie(client)
        except Exception as exc:  # noqa: BLE001
            galerie = None
            logger.warning("步骤:构造 galerie 失败（file_id 将留空）%s: %s", type(exc).__name__, exc)
        if galerie is not None:
            detail_file_ids = _register_detail_file_ids_serial(galerie, detail_urls)
            if detail_file_ids:
                logger.info(
                    "步骤:详情图 file_id 已登记 %d/%d 张", len(detail_file_ids), len(detail_urls)
                )
    elif provided_file_ids and opts.file_id_enabled:
        logger.info(
            "步骤:详情图沿用预登记 file_id %d/%d 张", len(detail_file_ids), len(detail_urls)
        )

    for url in detail_urls:
        gallery.append(GalleryImage(url=url, type=2, file_id=detail_file_ids.get(url)))
    logger.info(
        "步骤:gallery 主图 %d 张 + 详情图 %d 张（其中 %d 张已登记 file_id）",
        len(main_urls),
        len(detail_urls),
        len(detail_file_ids),
    )

    # 详情图双层写（抓包实证）：同一批图既要进 ``gallery``（type=2），
    # 又要逐层写进 ``decorationDetail``（``priority`` 0 起）。两边的顺序必须
    # 一致，否则前台详情页的楼层顺序会乱。
    # 宽高用**本地原图**量（`_详情图本地` 是 ① 阶段留下的路径）；量不到就跳过
    # 那一层并告警——服务端会按缺尺寸处理，总比传错尺寸导致占位高度错位好。
    # ``image_size`` / ``detail_local`` 已在上面的 gallery 构造处取好，这里直接用。
    floors: list[dict[str, Any]] = []
    for index, url in enumerate(detail_urls):
        try:
            width = height = 0
            if index < len(detail_local) and Path(detail_local[index]).is_file():
                width, height = image_size(detail_local[index])
            if width <= 0 or height <= 0:
                logger.warning("步骤:详情图量不出宽高，跳过该层 url=%s", url[:60])
                continue
            floors.append(image_floor(url, width, height, priority=index))
        except DecorationError as exc:
            logger.warning("步骤:详情图楼层跳过 %s: %s", url[:60], exc)
        except Exception as exc:  # noqa: BLE001 — 单层失败不拖垮整条
            logger.warning("步骤:详情图楼层异常 %s: %s", type(exc).__name__, exc)

    # 图床 URL 会丢失文件名。沿用上传前的本地路径，按最终 SKU 名再次绑定，
    # 防止平台调整维度或行序后串图。逐行提供的图床地址已经绑定，不再从公共清单取图。
    spec_urls = [str(u) for u in _as_list(task.get("规格图")) if str(u).startswith("http")]
    spec_locals = [str(p) for p in _as_list(task.get("_规格图本地"))]
    if spec_locals and any(sku.spec for sku in skus):
        pending = [sku for sku in skus if not sku.thumb_url.startswith(("http://", "https://"))]
        names = ["-".join(str(v.spec_name) for v in sku.spec) for sku in pending]
        for sku, index in zip(pending, _spec_image_indices(names, spec_locals)):
            if index >= len(spec_urls):
                raise _PreflightError(f"规格图「{Path(spec_locals[index]).name}」缺少上传结果。")
            sku.thumb_url = spec_urls[index]
    else:
        # 兼容直接提供图床 URL 的历史任务，这类任务没有可核对的原始文件名。
        remaining = iter(spec_urls)
        for sku in skus:
            if not sku.thumb_url:
                sku.thumb_url = next(remaining, "")

    # ``goods_desc`` 是**纯文本**商品描述（在售商品的真实形态就是这样），不是详情图容器
    goods_desc = str(_first(task, "商品描述", "详情描述", "goods_desc", default="") or "")

    # 属性先组出来，品牌资质要拿它和模板比对（校验不过就直接抛，别等平台 400）
    _properties = _build_properties(task)
    _assert_brand_qualified(task, _properties)

    return GoodsDraft(
        goods_id=int(gid or 0),
        goods_commit_id=str(commit_id or ""),
        goods_name=goods_name,
        tiny_name=tiny_name,
        goods_desc=goods_desc,
        warm_tips=str(_first(task, "温馨提示", "warm_tips", default="") or ""),
        cat_id=cat_id,
        cat_ids=cat_ids,
        cats=cats,
        image_url=main_urls[0] if main_urls else main_image,
        gallery=gallery,
        # 详情页楼层（decorationDetail）与白底图（prefillWhitePic）
        decoration_detail=floors,
        prefill_white_pic=str(_first(task, "白底图", "white_image", default="") or ""),
        market_price=market,
        # 商品级 weight 单位是 kg（float），SKU 级是克（int）——两级不同，别换算错
        weight=round(weight_g / 1000.0, 3) if weight_g else 0.0,
        out_goods_sn=str(_first(task, "out_goods_sn", "聚水潭_编码", default="") or ""),
        skus=skus,
        goods_properties=_properties,
        cost_template_id=_resolve_cost_template_id(task, client=client),
        shipment_limit_second=_as_int(
            _first(task, "发货时效秒", "shipment_limit_second", default=172800),
            key="发货时效秒",
            default=172800,
        ),
        is_default_template_id=_as_int(
            _first(task, "is_default_template_id", default=1), key="is_default_template_id", default=1
        ),
        propertys_tid=_propertys_tid(task),
    )


def _assert_brand_qualified(task: dict[str, Any], props: list[dict[str, Any]]) -> None:
    """品牌资质前置校验：类目要求品牌、但店铺没有可用品牌时**直接报错**。

    为什么要在这里拦
    ----------------
    影刀流程（`process52`）在选完类目后会读一次「品牌」元素，并且有一条
    ``IF 没有当前类目的品牌资质`` 的分支。纯接口侧如果照旧把 ``品牌`` 硬塞进
    ``goods_properties``，结果是：

    - 类目模板里**有**品牌属性、``values.content`` 是**空数组** → 说明这个店铺
      在该类目下没提交过品牌资质，平台不给任何候选值；
    - 我们仍塞 ``content: "哇爱"`` 且 ``vid: 0`` → 属性校验过不去，
      报出来的是一句含糊的「属性校验失败」，看不出根因是资质问题。

    所以这里提前判一次，把「当前类目无品牌资质」这句话直接抛给调用方。

    判定规则（三条，任一命中即报错）
    --------------------------------
    1. 模板里有品牌属性（``pid == BRAND_PROPERTY_PID``）、且 ``required`` 为真、
       但候选值数组为空 → 无资质；
    2. 模板里有品牌属性，我们给的品牌文本匹配不到任何候选值（``vid`` 落成 0）
       → 品牌不在该店铺的可选范围内；
    3. 模板里**没有**品牌属性、但我们强行塞了一条 → 类目不接受品牌，
       传了会被当成脏字段。

    没给 ``商品属性模板`` 时整体跳过——离线兜底路径本来就没有权威候选值，
    不该在这里拦住用户。
    """
    template = task.get("商品属性模板")
    if not isinstance(template, dict) or not template:
        return  # 离线兜底路径，无权威模板可比对

    from ..attr import iter_properties, value_options

    brand_prop: dict[str, Any] | None = None
    for _module_id, prop in iter_properties(template):
        # 注意比的是 **``pid``**，不是 ``id``：
        #   ``id``       → ``goods_properties[].template_pid``，随类目变化
        #                  （口水巾 342227 / 婴童尿裤 121407）
        #   ``pid``      → ``goods_properties[].pid``，全平台固定
        # 品牌固定是 ``pid=5``，用 ``id`` 比会永远找不到（2026-12-07 踩到）。
        if int(prop.get("pid") or 0) == BRAND_PROPERTY_PID:
            brand_prop = prop
            break

    brand_filled = next(
        (p for p in props if int(p.get("pid") or 0) == BRAND_PROPERTY_PID), None
    )

    # ① 模板要求品牌，但候选值为空 —— 店铺在这个类目下没有品牌资质
    if brand_prop is not None and bool(brand_prop.get("required")):
        options = value_options(brand_prop)
        if not options:
            cat_id = _first(task, "cat_id", "类目id", default=0)
            raise PublishError(
                "当前类目无品牌资质：类目 cat_id=%s 必填「品牌」，但该店铺在此类目下"
                "没有任何可选品牌（模板 values 为空）。请先在拼多多后台为该类目提交"
                "品牌资质，或换一个不需要品牌资质的类目。" % cat_id
            )

    # ② 塞了品牌，但匹配不到候选值（vid=0 表示自由文本，平台不认）
    if brand_prop is not None and brand_filled is not None:
        options = value_options(brand_prop)
        vid = int(brand_filled.get("vid") or 0)
        content = str(brand_filled.get("content") or "")
        if options and not vid:
            names = [str(o.get("v_value") or o.get("value") or "") for o in options[:8]]
            raise PublishError(
                "品牌不在可选范围内：填写的是 %r，但该类目可选的品牌只有 %s。"
                "请核对飞书「品牌」列，或先在后台提交该品牌的资质。" % (content, names)
            )

    # ③ 模板不要品牌，我们却塞进去了
    if brand_prop is None and brand_filled is not None:
        cat_id = _first(task, "cat_id", "类目id", default=0)
        raise PublishError(
            "当前类目不接受品牌属性：cat_id=%s 的属性模板里没有「品牌」这一项，"
            "但任务数据里填了品牌 %r。请把飞书「品牌」列清空，或换类目。"
            % (cat_id, brand_filled.get("content"))
        )


def _resolve_cost_template_id(task: dict[str, Any], *, client: Any | None = None) -> int:
    """定运费模板 id：task 里给了 id 就用，否则按模板名查（在线优先）。

    抖店准备产物给的是**名称**（``包邮【除偏远地区以外】``），拼多多接口要
    ``cost_template_id``（店铺级的数字 id）。有 ``client`` 时先调店铺模板列表
    接口（``cost_template/get_list``，商品发布页下拉框的数据源）按名称匹配，
    没有再试平台预设模板，最后落到 ``freight.py`` 的写死表。
    """
    raw = _first(task, "cost_template_id", "运费模板id", default=0)
    explicit = _as_int(raw, key="cost_template_id", default=0) if raw else 0
    if explicit:
        return explicit
    # 类目 id 一并带下去：get_list 用它筛「这个类目可用的模板」。
    cat_ids = [
        _as_int(v, key="cat_id", default=0)
        for v in _as_list(_first(task, "cat_ids", default=[]))[:4]
    ]
    return resolve_cost_template_id(
        str(_first(task, "运费模版", "运费模板", "freight_name", default="") or ""),
        shop=str(_first(task, "销售店铺", "shop", default="") or ""),
        client=client,
        cat_ids=cat_ids or None,
        goods_id=_as_int(_first(task, "goods_id", default=0), key="goods_id", default=0),
    )


# ─────────────────────────────────────────────────────── 图片处理


def _is_pdd_hosted(url: str) -> bool:
    """是否已经托管在拼多多图床（可直接复用，不必重传）。"""
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in PDD_IMAGE_HOSTS)


def _download(url: str, target: Path, *, headers: dict[str, str], timeout: float = 60) -> Path:
    """下载远程图片到本地（飞书素材 URL 必须带 Bearer 才给下载）。"""
    resp = requests.get(url, headers=headers, timeout=timeout, stream=True)
    resp.raise_for_status()
    size = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as fh:
        for chunk in resp.iter_content(chunk_size=256 * 1024):
            if not chunk:
                continue
            size += len(chunk)
            if size > MAX_IMAGE_BYTES:
                raise PublishError(f"图片超过 {MAX_IMAGE_BYTES // (1024 * 1024)}MB 上限: {url}")
            fh.write(chunk)
    return target


def _prepare_upload_item(
    index: int,
    text: str,
    *,
    options: PublishOptions,
    tmp_dir: Path,
) -> Path | None:
    """把一条待上传输入落成本地文件路径；已托管的 URL 返回 ``None``（无需上传）。

    单独抽出来是为了让「准备本地文件」和「上传」两段可以在并发版里拆开跑：
    下载远程图也是 IO，没必要卡在串行队列里。

    ``tmp_dir`` 由 :func:`resolve_image_urls` 用 ``TemporaryDirectory`` 建好并负责
    清理——本函数只往里写文件，不做删除（2026-12-07 修：原来是 ``mkdtemp``
    懒建、从不清理，残片会在系统 temp 里越积越多）。
    """
    if text.startswith(("http://", "https://")):
        if _is_pdd_hosted(text):
            return None
        suffix = Path(urlparse(text).path).suffix or ".jpg"
        local = tmp_dir / f"img-{index}{suffix}"
        _download(text, local, headers=options.download_headers)
        return local

    candidate = Path(text)
    if options.asset_dir is not None and not candidate.is_absolute():
        candidate = Path(options.asset_dir) / candidate
    if not candidate.is_file():
        raise PublishError(f"图片不存在: {text}")
    return candidate


def _upload_one(
    index: int,
    total: int,
    local: Path,
    *,
    galerie: PddGalerie,
    options: PublishOptions,
    tail_jitter_sec: float = 0.0,
    signature: str | None = None,
    semaphore: threading.Semaphore | None = None,
    batch: UploadBatch,
) -> str:
    """在某个工作线程里上传一张图，返回拼多多图床 URL。

    完整走一遍三段式：``get_signature`` → ``get_upload_host`` → ``store_image``。
    只碰 ``galerie`` 自己的状态（``bucket_tag`` / ``file_host``），不改调用方的
    循环变量，所以多线程同时进来是安全的。

    ``semaphore``：**整段上传的并发闸门**。线程池大小只决定「排几个队」，
    真正同时打平台的速率由这个信号量决定。为什么两套并存：
    线程池开大一点能隐藏单个线程的等待，信号量则精确控制对平台的瞬时压力。

    ``signature``：预取签名。**当前调用方一律传 None**（2026-12-07 实测
    预取会因签名老化导致靠后的图必失败），保留参数是为了将来若找到
    更短的签名有效期模型还能用。

    **重试策略**
    -----------
    ``401``（签名失效）和 ``48143``（非法请求）都可重试——这两者本质都是
    「这次的签名/请求不合法」，换一个新签名重来就行，图片本身没传上去，
    重传不会产生副作用。

    每次重试前**清空 ``signature``**，强制重新走 ``get_signature``。

    ``tail_jitter_sec``：传完在本线程里随机等一小会儿再返回。必须放在线程内
    ——放到调用方的 ``as_completed`` 循环里就变成串行等待了。

    异常不吞：重试仍失败就抛出，由调用方汇总成「有 N 张失败」。
    """
    galerie.bucket_tag = options.gallery_bucket_tag or galerie.bucket_tag
    started = time.time()

    def _do_with_signature() -> str:
        if signature is None:
            # 每次尝试都在 get_signature 前采集，重试也不复用上一份 anti-content。
            return galerie.upload_image(
                local, stage=lambda name: trace._upload_stage(name, galerie.client)
            )
        with trace.stage('store_image'):
            body = galerie.store_image(signature, local)
            url = galerie._extract_url(body)
            if not url:
                raise GalerieError("store_image 响应里找不到图片 URL", body=body)
            return url

    last_error: Exception | None = None
    for attempt in range(3):
        trace = UploadAttempt(batch, f'第{index + 1}/{total}张 {local.name}（第{attempt + 1}次尝试）')
        try:
            # 整段（取签 + 传图）都在闸门内，这样对平台的瞬时并发才真的受控
            if semaphore is not None:
                with semaphore:
                    url = _do_with_signature()
            else:
                url = _do_with_signature()
            break
        except UploadStopped:
            if trace.lines:
                trace.lines.append('批次已中止，跳过后续阶段')
                trace.flush()
            raise
        except Exception as exc:  # noqa: BLE001 — 只对可重试错误重来
            trace.flush()
            status = getattr(exc, "status_code", None)
            code = getattr(exc, "code", None)
            retriable = status == 401 or str(code) == '48143'
            if batch.stop.is_set() or not retriable or attempt >= 2:
                raise PublishError(batch.reason or trace.detail or type(exc).__name__) from exc
            last_error = exc
            backoff = 0.6 * (attempt + 1) + random.uniform(0, 0.6)
            logger.warning(
                "步骤:图片上传重试 第 %d/%d 张 %s（第 %d 次，等 %.1fs，status=%s code=%s）",
                index + 1,
                total,
                local.name,
                attempt + 1,
                backoff,
                status,
                code,
            )
            if batch.stop.wait(backoff):
                raise UploadStopped from exc
            # 重试必须重新取签：旧签名已被用掉或判失效
            signature = None
    else:  # pragma: no cover — 循环里 break / raise 已覆盖所有路径
        raise PublishError("图片上传重试耗尽: %s" % (last_error,))

    trace.flush()
    logger.info(
        "步骤:图片上传完成 第 %d/%d 张 %s 耗时 %.1fs",
        index + 1,
        total,
        local.name,
        time.time() - started,
    )
    if tail_jitter_sec > 0:
        time.sleep(random.uniform(0, tail_jitter_sec))
    return url


def resolve_image_urls(
    images: list[str],
    *,
    galerie: PddGalerie,
    options: PublishOptions,
    client: PddClient | None = None,
) -> list[str]:
    """把「本地路径 / 远程 URL / 已托管 URL」统一变成拼多多图床 URL。

    - 已经是 ``pfs.pinduoduo.com`` / ``img.pddpic.com`` 的地址直接复用；
    - 本地文件直接走三段式上传；
    - 远程地址先下载到**临时目录**，再上传（素材域名不同但接口一样）。

    **临时目录的生命周期就是这一次调用**（2026-12-07 修）：远程图落在
    ``TemporaryDirectory`` 里，上传完（或下载/上传任一步失败）都会连同残片一起删掉。
    之前用 ``mkdtemp`` 建了就不清理，常驻 worker 只要持续处理外链图就会把系统
    temp 撑满。
    """
    with tempfile.TemporaryDirectory(prefix="pdd-img-") as tmp:
        return _resolve_image_urls(
            images,
            galerie=galerie,
            options=options,
            client=client,
            tmp_dir=Path(tmp),
        )


def _resolve_image_urls(
    images: list[str],
    *,
    galerie: PddGalerie,
    options: PublishOptions,
    client: PddClient | None = None,
    tmp_dir: Path,
) -> list[str]:
    """``resolve_image_urls`` 的实现体；``tmp_dir`` 由外壳创建并负责清理。

    **并发上传（2026-12-07 加）**
    ----------------------------
    串行跑 22 张实测 265 秒，占了整单 88%——瓶颈全在这一步。三段式里前两段
    （``get_signature`` / ``get_endpoint``）是毫秒级的小 JSON，第三段
    ``v3/store_image`` 才是把几 MB 图片字节灌上去，所以真正值得并行的是它。
    这里直接把整段 ``upload_image`` 丢进 ``ThreadPoolExecutor``：

    - 线程池大小取 ``options.upload_concurrency``（默认 10），真正并发上传由
      ``options.upload_platform_limit`` 信号量控制（默认 3，平台实测上限）；
    - **返回顺序与输入顺序严格一致**：先在结果数组里占好位，谁传完就往对应下标
      回填，最后按序过滤掉空位——gallery 的第 N 张必须还是第 N 张；
    - 并发 > 1 时不再按 ``upload_interval_sec`` 逐张 sleep（多线程下「第几张」
      这个概念已经乱了），改为在**每张传完**后抖一下 0–0.5 秒，把尾部请求打散；
    - 并发 = 1 时行为与改动前完全一致，方便排查风控。

    哪一张失败整步就失败（上架少一张主图比整单失败更糟），错误信息里带上
    第几张和第几张的文件名。
    """
    concurrency = max(1, int(getattr(options, "upload_concurrency", 1) or 1))
    low, high = (options.upload_interval_sec or (0.0, 0.0))[:2]
    low, high = max(0.0, float(low)), max(0.0, float(high))
    total = len(images)

    # slots 用「下标 → URL」占位，保证输出顺序 = 输入顺序（并发完成顺序是乱的）
    slots: list[str | None] = [None] * total
    # 待上传项：(原下标, 本地文件路径)
    pending: list[tuple[int, Path]] = []

    # ── 第一段：分类 + 下载远程图（顺序做，模板目录只建一次）──────────
    for index, item in enumerate(images):
        text = str(item or "").strip()
        if not text:
            continue
        local = _prepare_upload_item(
            index, text, options=options, tmp_dir=tmp_dir
        )
        if local is None:
            slots[index] = text  # 已托管，直接复用
        else:
            pending.append((index, local))

    if not pending:
        return [u for u in slots if u]

    # ── 第二段：并发上传 ────────────────────────────────────────────
    batch = UploadBatch()
    logger.info('步骤:图片上传诊断 trace=v1 待传=%d 连续同码中止阈值=%d', len(pending), UPLOAD_FAILURE_LIMIT)
    if concurrency <= 1 or len(pending) <= 1:
        # 串行：保留原行为（含逐张 sleep），排查风控时按这个跑
        for done, (index, local) in enumerate(pending, start=1):
            slots[index] = _upload_one(
                index, total, local, galerie=galerie, options=options, batch=batch
            )
            if high > 0 and done < len(pending):
                pause = random.uniform(low, max(low, high))
                if pause > 0:
                    logger.info("步骤:上传间隔 %.1fs（%d/%d）", pause, done, len(pending))
                    time.sleep(pause)
        return [u for u in slots if u]

    started = time.time()

    # ── 2026-12-07 第二轮修正：放弃「签名预取」 ─────────────────────
    #
    # 上一版把签名改由主线程串行预取，想避开「多线程同时抢签名」。实测失败：
    #
    #   14:46:05 开始预取 → 14:48:08 完成 n=26     ← 整整 123 秒
    #   平均 4.7 秒/个签名（原先串行上传是 15 秒/张，签名占三分之一）
    #
    # 两个原因：
    #   ① ``get_signature`` 打的是 ``mms.pinduoduo.com``（要 Cookie 上下文），
    #      本身就有服务端节流，不是「几 KB 的小 JSON 毫秒级」；
    #   ② 预取把 26 个签名攒在手里，**越靠后的越可能已经失效** —— 第 15 张
    #      用的 ``signatures[14]`` 是 60 多秒前取的，连试 3 次都被拒 48143。
    #
    # 所以退回「每张上传时现取签名」，但用**信号量**把「取签 + 传图」整段限流。
    # 信号量而不是线程池大小，是因为线程池只是调度窗口；真正打平台的速率
    # 由信号量决定，两者分开才好单独调。
    # 信号量而不是线程池大小，是因为线程池只是调度窗口；真正打平台的速率
    # 由信号量决定，两者分开才好单独调。**信号量取平台上限，不是线程池大小**
    # ——拿线程池大小当信号量，配置 5 就仍会 5 路并发打平台，照样 401。
    platform_limit = max(1, int(getattr(options, "upload_platform_limit", 3) or 3))
    semaphore = threading.Semaphore(platform_limit)
    logger.info(
        "步骤:图片并发上传 待传=%d 线程池=%d 平台上限=%d",
        len(pending),
        concurrency,
        platform_limit,
    )

    errors: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(concurrency, len(pending)),
        thread_name_prefix="pdd-upload",
    ) as pool:
        # **提交错峰**：不要让 N 个线程在同一毫秒一起把请求打出去。
        # 实测 ``store_image`` 瞬时并发一过 3 就回 401 / 48143。
        stagger = 0.12 if concurrency > 1 else 0.0
        future_map = {}
        for seq, (index, local) in enumerate(pending):
            if batch.stop.is_set() or (seq and batch.stop.wait(stagger)):
                break
            future_map[
                pool.submit(
                    _upload_one,
                    index,
                    total,
                    local,
                    galerie=galerie,
                    options=options,
                    # 尾部抖动放在线程里并发进行，不能放到下面的收集循环（那会串行）
                    tail_jitter_sec=0.5,
                    # 不再传预取签名：让每张自己现取，避免签名老化
                    signature=None,
                    semaphore=semaphore,
                    batch=batch,
                )
            ] = (index, local)
        for future in concurrent.futures.as_completed(future_map):
            index, local = future_map[future]
            try:
                slots[index] = future.result()
            except UploadStopped:
                continue
            except Exception as exc:  # noqa: BLE001 — 收集后统一报，同时保留其他张的结果
                errors.append("第 %d 张 %s: %s: %s" % (index + 1, local.name, type(exc).__name__, exc))
                logger.error("步骤:图片上传失败 第 %d/%d 张 %s %s", index + 1, total, local.name, exc)
    elapsed = time.time() - started
    if batch.reason:
        completed = sum(bool(slots[i]) for i, _ in pending)
        raise PublishError(
            f'{batch.reason}；已成功={completed}，未完成={len(pending) - completed}（含中止项）'
        )
    logger.info(
        "步骤:图片并发上传结束 成功=%d 失败=%d 耗时=%.1fs",
        len(pending) - len(errors),
        len(errors),
        elapsed,
    )
    if errors:
        raise PublishError(
            "图片上传有 %d 张失败（线程池=%d，平台上限=%d）：\n  %s"
            % (len(errors), concurrency, platform_limit, "\n  ".join(errors[:10]))
        )
    return [u for u in slots if u]


# ─────────────────────────────────────────────────────── 主流程


def _refresh_anti(cli: Any) -> bool:
    """刷新 ``anti-content``（从 CDP 现采一份并注入）；CDP 不可用返回 False 不抛。

    为什么单独抽出来：拼多多的**风控查询类接口**（类目下钻 / 类目规格名 /
    属性模板 / 运费模板）都要求带 ``anti-content``，而主上架链路
    （``create_new`` → ``edit`` → ``submit``）并不需要——所以上架流程里默认
    从没注入过它。撞 40002 时先补采一份凭证，往往比重试等待有效得多
    （2026-12-05 真机：干等 135 秒仍是 40002，补采后立刻通）。
    """
    try:
        cli.ensure_anti(force=True)
        logger.info("步骤:已刷新 anti-content")
        return True
    except Exception as exc:  # noqa: BLE001 — 采集失败就退回纯等待
        logger.warning("步骤:刷新 anti-content 失败 %s: %s", type(exc).__name__, exc)
        return False


def _leased_write(action, *args, **kwargs):
    """写请求前确认执行权，重试时也再次检查。"""
    from ._lease import _check_lease

    _check_lease()
    return action(*args, **kwargs)


def _recorded_goods_id(task: dict[str, Any]) -> str:
    """飞书或任务里已经有的商品 ID。没有则返回空串。"""
    for key in ("商品ID", "goods_id", "product_id"):
        text = str(task.get(key) or "").strip()
        if text.isdigit() and int(text) > 0:
            return text
    return ""


def _record_verify_result(report, checker, goods_id, **kwargs):
    """查询失败时保留提交回执及商品 ID，等待核验。"""
    try:
        details = checker(goods_id, **kwargs).to_dict()
    except Exception as exc:
        details = {"state": "unknown", "ok": False, "error_type": type(exc).__name__}
    report["verify"] = details
    _step(report, "verify", state=details.get("state"), ok=details.get("ok"))


def _submit_once(report, committer, body):
    """提交请求未收到响应时不能确定平台未受理，保留原商品待核验。"""
    from copy import copy  # 浅复制客户端，仅调整此请求的重试策略，沿用已登录的 HTTP Session。
    from requests import RequestException  # 捕获请求传输失败，避免对同一商品再次提交。

    submit_client = copy(committer.client)
    submit_client.retry_backoff_ms = ()
    try:
        submitted = _leased_write(GoodsCommit(submit_client).submit, body)
    except (RequestException, PddApiError) as exc:
        # 客户端将传输异常包装为 PddApiError，沿异常链区分业务拒绝和结果不明。
        source = exc
        while not isinstance(source, RequestException) and source.__cause__ is not None:
            source = source.__cause__
        if not isinstance(source, RequestException) and (getattr(exc, "status_code", 0) or 0) < 500:
            raise
        report["submission_uncertain"] = True
        report["submitted"] = False
        _step(report, "submit", ok=False, reason="未收到平台回执，请查询原商品")
        return
    _step(report, "submit", result=submitted.get("result") if isinstance(submitted, dict) else submitted)
    report["submitted"] = True


def _reconcile_recorded_goods(task, client, verify_fn):
    """已有商品 ID 时只核验原商品，不再建新商品、不再 submit。

    强制重发 ``_force_republish`` 时返回 None，交给正常上架。
    """
    if task.get("_force_republish"):
        return None
    goods_text = _recorded_goods_id(task)
    if not goods_text:
        return None
    checker = verify_fn or verify_published
    try:
        details = checker(int(goods_text), client=client, allow_pending=True)
        if hasattr(details, "to_dict"):
            details = details.to_dict()
        if not isinstance(details, dict):
            details = {"state": "unknown", "ok": False}
    except Exception as exc:  # noqa: BLE001 — 查不到就保持数据异常，不能改去重发
        details = {"state": "unknown", "ok": False, "error_type": type(exc).__name__}
    # 「原商品算不算已经上架成功」的判据（2026-12-14 修）。
    #
    # **``submitted`` 也算成功。** 它在 ``verify_published`` 里的含义是：
    # 商品页是前端壳、抓不到线上标题，但**后台已有素材**（``latest_material`` 非空）
    # ——这正是「平台已受理、发布流程走完」的正常终态，不是异常。
    #
    # 旧条件只认 ``state == "online"``，于是现场这单被误判：
    #
    #     步骤:已有商品ID=1042111261976，只核验不重发 state=submitted
    #     步骤:上架结束 submitted=False verify=submitted
    #     网关：任务失败。原商品未确认在售，未重新提交
    #
    # 商品在后台明明正常，任务却被标失败，还害得下游以为要重发。
    # ``feishu.write_publish_result`` 早就按 ``state in ("online", "submitted")``
    # 判了，这里和它保持一致。
    #
    # 反过来，``offline`` / ``unknown`` / ``pending`` 仍然判不成功——
    # 这个分支的语义是「**不重发**只核验」，把没确认上架的原商品当成功会掩盖问题。
    online = (
        details.get("state") in ("online", "submitted")
        and details.get("ok") is True
    )
    logger.info(
        "步骤:已有商品ID=%s，只核验不重发 state=%s ok=%s",
        goods_text,
        details.get("state"),
        online,
    )
    return {
        "ok": online,
        "reconciled": True,
        "skipped": True,
        "submitted": False,
        "goods_id": int(goods_text),
        "verify": details,
        "block": [] if online else ["原商品未确认在售，未重新提交"],
        "skip_reason": "已有商品ID，本次只核验未重发",
        "steps": [],
    }


def _with_retry(
    fn: Callable[[], Any],
    *,
    retries: int,
    backoff: float,
    what: str,
) -> Any:
    """网络类异常重试；业务错误直接抛；频控单独给一次长冷却。

    三层退避的分工
    --------------
    - **client 层**（``pdd/client.py``）：对 54001 做 2s/5s/12s 的短退避，
      并强制刷新 anti-content 再试；
    - **本函数**：client 重试完仍频控，说明需要「分钟级冷却」——这里再等一次
      长间隔（``PDD_RATE_COOLDOWN_SEC``，默认 45 秒），把一次失败救回来；
    - **其它业务错误**（校验失败 / 参数错 / 图床拒绝）：绝不重试，
      否则会重复建壳、重复提交，在平台上留下两条商品。

    批量上架时这条差别很实在：一张图被频控整单就废，冷却 45 秒往往能过。
    """
    attempt = 0
    cooldown_done = False
    while True:
        try:
            return fn()
        except PddRateLimited as exc:
            if cooldown_done:
                raise
            cooldown_done = True
            wait = float(os.getenv("PDD_RATE_COOLDOWN_SEC") or "45")
            logger.warning("%s 触发频控（%s），冷却 %.0fs 后重试一次", what, exc, wait)
            time.sleep(max(0.0, wait))
        except (PddApiError, GalerieError, CommitError, PublishError):
            raise
        except Exception as exc:  # noqa: BLE001 — requests 的连接/超时类异常
            attempt += 1
            if attempt > retries:
                raise PublishError(f"{what} 失败（已重试 {retries} 次）: {exc}") from exc
            logger.warning("%s 第 %s 次失败，%.1fs 后重试: %s", what, attempt, backoff, exc)
            time.sleep(backoff * attempt)


def publish_by_clone(
    task: dict[str, Any],
    *,
    options: "PublishOptions | None" = None,
    client: PddClient | None = None,
) -> dict[str, Any]:
    """克隆路径：从已有商品复制一份提交单 → 部分更新 → 直接提交。

    为什么需要这条路径（2026-12-02 真机结论）
    ----------------------------------------
    「建壳 → 整包 edit → submit」会卡在「商品详情图数量必须在1-100张之间」：
    157 字段里没有可用的详情图字段（goods_desc / detail_gallery / gallery 都实测无效），
    而整包 edit 又会把克隆体自带的详情图清掉。

    改用三步就绕开了这个坑：

    1. ``copyGoodsCommit``：从**在售商品**克隆，详情图 / 素材中心短标题 / 图片全部继承；
    2. ``update_goods_commit_info``：只改标题 + 价格 + 库存（局部更新，不碰详情图）；
    3. ``submit``：只传 ``{goods_id, goods_commit_id}``，服务端按草稿已有数据提交。

    实测（2026-12-02）：clone → update(标题/skus/groups/market_price) 全部 ``result: true``，
    随后最小 body submit 返回 ``success: true``。

    :param task: 中文键入参，至少要有 ``商品标题``；价格/库存有则一起更新
    :param options: ``clone_from`` 必填（源商品 goods_id），``clone_commit_id`` 建议给
    """
    from .commit import GoodsCommit, copy_commit, update_commit_info

    opts = options or PublishOptions()
    if not opts.clone_from:
        raise PublishError("克隆路径需要在 options.clone_from 指定源商品 goods_id")

    cli = client or PddClient()
    if client is None:
        cli.load_session()

    report: dict[str, Any] = {
        "ok": False,
        "mode": "clone",
        "source_goods_id": int(opts.clone_from),
        # 第一步 _step 的计时起点；dump_report 落盘前会移除这个内部键。
        "_last_step_mono": time.monotonic(),
    }

    # ① 克隆
    created = copy_commit(cli, int(opts.clone_from), opts.clone_commit_id)
    report["goods_id"] = created.goods_id
    report["goods_commit_id"] = str(created.goods_commit_id)
    _step(
        report,
        "copy_goods_commit",
        source=opts.clone_from,
        goods_id=created.goods_id,
        goods_commit_id=created.goods_commit_id,
    )

    # ② 部分更新：标题 + 类目 + 价格三档 + 库存
    draft = build_draft_from_task_params(
        task,
        goods_id=created.goods_id,
        goods_commit_id=created.goods_commit_id,
    )
    extra: dict[str, Any] = {
        "skus": [sku.to_dict() for sku in draft.skus],
        "groups": {"single_price": draft.skus[0].price if draft.skus else 0,
                   "group_price": draft.skus[0].multi_price if draft.skus else 0},
        "market_price": draft.market_price,
    }
    if draft.cat_id:
        extra.setdefault("cat_id", draft.cat_id)
    if not draft.cat_id:
        raise PublishError(
            "克隆路径需要 cat_id（update_goods_commit_info 必填）。"
            "克隆体的类目继承自源商品，所以这里要和源商品同属一个末级类目"
        )
    updated = update_commit_info(
        cli,
        goods_id=created.goods_id,
        goods_commit_id=created.goods_commit_id,
        cat_id=draft.cat_id,
        goods_name=draft.goods_name or None,
        extra=extra,
    )
    _step(report, "update_commit_info", result=updated.get("result", updated))

    # ③ 提交（服务端按草稿已有数据；不传 157 字段就不会覆盖详情图）
    gc = GoodsCommit(cli)
    body = {"goods_id": created.goods_id, "goods_commit_id": str(created.goods_commit_id)}
    if opts.do_submit:
        submitted = gc.submit(body)
        _step(report, "submit", result=submitted.get("result") if isinstance(submitted, dict) else submitted)
        report["submitted"] = True
    else:
        _step(report, "submit", skipped=True, reason="do_submit=false")
        report["submitted"] = False

    # ④ 校验
    if opts.verify and opts.do_submit:
        checker = verify_published
        result = checker(
            int(created.goods_id),
            client=cli,
            expect_title=draft.goods_name or None,
            allow_pending=opts.allow_pending,
        )
        report["verify"] = result.to_dict()
        _step(report, "verify", state=result.state, ok=result.ok)

    report["ok"] = True
    if opts.report_path:
        dump_report(report, opts.report_path)
    return report


def publish_from_task_params(
    task_params: dict[str, Any] | None = None,
    *,
    client: PddClient | None = None,
    options: PublishOptions | None = None,
    galerie: PddGalerie | None = None,
    commit: GoodsCommit | None = None,
    create_fn: Callable[[PddClient], Any] | None = None,
    verify_fn: Callable[..., GoodsVerifyResult] | None = None,
    # ── 取数与登录（对齐抖店 doudian/publish/auto.py 的 publish_from_task_params）──
    # 抖店把「飞书取数 + 打开浏览器登录 + 上架」全压在这一层，apps 层的 run()
    # 只做入参解析和一次调用。pdd 之前把取数和 ensure_login 放在 apps/pdd_publish.run()
    # 里，两条链路结构不一致、复用也差；现在按抖店的口径收进来。
    # 这些参数都有默认值，老调用方（只传 task_params）行为不变。
    record_id: str | None = None,
    feishu_filter: str | None = None,
    app_token: str | None = None,
    table_id: str | None = None,
    ensure_login: bool = False,
    session_path: str | Path | None = None,
    cdp_url: str | None = None,
    login_phone: str | None = None,
    account: str | None = None,
    with_assets: bool = True,
) -> dict[str, Any]:
    """完整上架一条商品，返回报告 dict。

    参数里所有 ``*_`` 依赖都可注入（``client`` / ``galerie`` / ``commit`` /
    ``create_fn`` / ``verify_fn``），单测直接给假对象即可，不打外网。

    两条路径：
    - ``options.clone_from`` 有值 → 走 :func:`publish_by_clone`
      （克隆 → 部分更新 → 最小 body 提交，**能带上详情图**，真机已打通）；
    - 常规商品先核对规格图和属性。预检失败返回 ok=False 和 validation_error，
      由持有飞书回写权限和任务租约的调用方处理，校验通过后才上传、保存和提交。

    **取数 + 登录在这里（可选）**：``task_params`` 为空时按 ``record_id`` /
    ``feishu_filter`` 从飞书拉（含素材解压）；``ensure_login=True`` 时先起
    Chrome 登录。对齐抖店 ``doudian.publish.auto.publish_from_task_params`` 的分层。
    """
    opts = options or PublishOptions()

    # ① 取数：没给业务参数就从飞书拉。素材一并下载解压，图源才有本地路径。
    task = dict(task_params or {})
    if not task:
        if not (record_id or feishu_filter):
            raise PublishError(
                "需要 task_params，或 record_id / feishu_filter 之一（从飞书取数）"
            )
        from .feishu import load_task_params

        rid, task = load_task_params(
            record_id,
            filter=feishu_filter,
            app_token=app_token,
            table_id=table_id,
            # 没有本地图源时必须先下素材，否则后面「图片不存在」
            with_assets=with_assets,
        )
        record_id = rid
        logger.info("步骤:飞书取数 record_id=%s 字段数=%s", rid, len(task))

    # ② 登录：抖店在 auto 层做，pdd 收到这一层。只做本地 Session 检查也要走
    #    ensure_login，因为它同时负责把 CDP 拉起来（anti-content 采集要靠它）。
    login_summary: dict[str, Any] = {"mode": "skipped"}
    if ensure_login:
        from ..login import ensure_login as _ensure_login

        login_summary = _ensure_login(
            session_path=session_path,
            cdp_url=cdp_url,
            phone=login_phone,
        )
        logger.info(
            "步骤:登录 mode=%s session=%s",
            login_summary.get("mode"),
            login_summary.get("session"),
        )

    if opts.clone_from:
        report = publish_by_clone(task, options=opts, client=client)
        if login_summary.get("mode") != "skipped":
            report.setdefault("login", login_summary)
        if record_id:
            report.setdefault("record_id", record_id)
        return report
    report: dict[str, Any] = {
        "ok": False,
        "started_at": _now(),
        "goods_id": None,
        "goods_commit_id": None,
        "goods_name": str(_first(task, "商品标题", "标题", "goods_name", default="") or ""),
        "steps": [],
        # 第一步 _step 的计时起点；dump_report 落盘前会移除这个内部键。
        "_last_step_mono": time.monotonic(),
    }

    # auto_persist=False：整条上架流程里会多次发请求，任何一次失败都不该把
    # 「当前内存 Cookie」写回 Session 文件——真机上踩过：某个只带 api_uid 的
    # 客户端请求后自动落盘，把 14 个 Cookie 的登录态覆盖成 1 个，后续全报
    # 「会话已过期」。落盘只在明确成功时手动 flush()。
    cli = client or PddClient(auto_persist=False)
    if client is None:
        cli.load_session()
        if not list(cli.session.cookies):
            raise PublishError(
                "Session 里没有 Cookie（文件可能被写坏），请先执行: python -m pdd login"
            )
    gal = galerie or PddGalerie(cli)
    gc = commit or GoodsCommit(cli)

    def ensure_draft():
        """按需取一次编辑上下文。仅有中文属性要预检时才提前建壳。"""
        if report["goods_id"] and report["goods_commit_id"]:
            return report["goods_id"], report["goods_commit_id"]
        goods_id = _first(task, "goods_id", default=None)
        commit_id = _first(task, "goods_commit_id", "commit_id", default=None)
        if not goods_id or not commit_id:
            creator = create_fn or create_goods
            created = _with_retry(
                lambda: creator(cli),
                retries=opts.retries,
                backoff=opts.retry_backoff_sec,
                what="create_new",
            )
            goods_id, commit_id = created.goods_id, created.goods_commit_id
            _step(
                report,
                "create_new",
                goods_id=goods_id,
                goods_commit_id=commit_id,
            )
        else:
            _step(report, "create_new", skipped=True, goods_id=goods_id, goods_commit_id=commit_id)

        report["goods_id"] = int(goods_id)
        report["goods_commit_id"] = str(commit_id)
        return report["goods_id"], report["goods_commit_id"]

    # 详情图登记等待上传完成，仍可与白底图登记并行。
    file_id_job: FileIdRegistrationJob | None = None

    try:
        # ⓪ 抖店准备产物直接复用：字段归一化（链接长标题→商品标题、完整类目→cat_id、
        #    素材附件→图片目录）。抖店和 pdd 共用同一份准备数据，不再各解析一遍。
        #    放在这里是因为要等 cli 建好（类目在线查和素材下载都要用 client）。
        if looks_like_doudian_task(task):
            task = normalize_doudian_task(
                task,
                client=cli,
                asset_dir=opts.asset_dir,
            )
            _step(
                report,
                "normalize_doudian",
                title=task.get("商品标题"),
                cat_id=task.get("cat_id"),
                image_dir=task.get("图片目录"),
            )

        # ── 已发过的商品：查证后直接回报，不再走一遍上架 ────────────────
        #
        # 2026-12-08 从 origin/main 合入。飞书表里带了「商品ID」的行，
        # 说明这单先前已经发出去了；再次派单时先回读那个商品的线上状态，
        # 拿得到就**原样回报**、绝不重新建壳 —— 否则店里会成对出现商品。
        #
        # ``_reconcile_recorded_goods`` 返回 None 表示「没有已记录商品，或调用方
        # 显式要求重发（``_force_republish``）」，那就继续往下走正常上架。
        # 明确传入的编辑 ID 对用于复用草稿。飞书「商品ID」仍优先走核验，防止重复提交。
        editing = task.get("goods_id") and _first(task, "goods_commit_id", "commit_id")
        if editing and not (task.get("商品ID") or task.get("product_id")):
            held = None
        else:
            held = _reconcile_recorded_goods(task, cli, verify_fn)
        if held is not None:
            if record_id:
                held["record_id"] = record_id
            if login_summary.get("mode") != "skipped":
                held["login"] = login_summary
            return held

        # ① 图片：按素材目录分流后全部换成图床 URL
        #
        # 素材包解压后运营已经按用途分了子目录（电脑端主图-其他素材 / 详情页切片 /
        # 规格图 / 白底图 / 手机端主图 / 透明图），直接读目录名比猜文件名可靠得多。
        # 分流后按「主图 → 详情 → 规格 → 白底」的顺序拼成一个上传列表，
        # 传完再按同样顺序切回 URL，各图位就不会串。
        raw_images: list[str] = []
        counts = {"main": 0, "detail": 0, "spec": 0, "white": 0}
        image_dir = str(_first(task, "图片目录", "资料文件夹地址", "asset_root", default="") or "").strip()
        if image_dir:
            folder = Path(image_dir)
            if not folder.is_dir():
                raise PublishError(f"图片目录不存在: {image_dir}")
            try:
                image_set = split_asset_images(folder)
            except AssetImageError as exc:
                # 目录命名不规范：退回「扫全目录」，行为同以前（主图取首张）。
                logger.warning("步骤:素材分流失败，退回全目录扫描 %s", exc)
                image_set = None
            if image_set is not None:
                task["主图"] = [str(p) for p in image_set.mains]
                # 详情首图复用电脑主图，后面接素材包的切片。
                cover = image_set.mains[:1]
                detail_paths = cover + [path for path in image_set.details if path not in cover]
                task["详情图"] = [str(path) for path in detail_paths]
                task["规格图"] = _select_spec_images(task, [str(p) for p in image_set.specs])
                _step(report, "check_spec_images", matched=len(task["规格图"]),
                      ignored=len(image_set.specs) - len(task["规格图"]))
                # 规格图的**本地路径**要留一份（2026-12-14 加）：
                # 上传之后 ``task["规格图"]`` 会被图床 URL 覆盖，而图床 URL 的
                # 结尾是随机串（``.../L90kF299...jpeg``），拿不到原文件名。
                # 但 SKU 预览图必须**按文件名里的 SKU 名称**匹配，不能按下标
                # （下标来自笛卡尔积/表格顺序，和文件名的数字顺序无关）。
                task["_规格图本地"] = list(task["规格图"])
                if image_set.white is not None:
                    task["白底图"] = str(image_set.white)
                counts = {
                    "main": len(task["主图"]),
                    "detail": len(task["详情图"]),
                    "spec": len(task["规格图"]),
                    "white": 1 if task.get("白底图") else 0,
                }
                raw_images = (
                    task["主图"] + task["详情图"] + task["规格图"]
                    + ([task["白底图"]] if task.get("白底图") else [])
                )
                _step(report, "split_images", **counts, ignored=image_set.ignored)
            else:
                # 散图回退没有识别出规格图目录，不能把主图或详情图当作 SKU 图。
                _select_spec_images(task, [])
                for path in sorted(folder.rglob("*")):
                    if path.suffix.lower() in _IMAGE_SUFFIXES and path.is_file():
                        raw_images.append(str(path))
        for key in ("主图", "主图路径", "images", "详情图", "详情图路径", "gallery"):
            for value in _as_list(task.get(key)):
                text = str(value or "").strip()
                if text and text not in raw_images:
                    raw_images.append(text)
        if not raw_images:
            raise PublishError("task_params 里没有主图/详情图（主图、主图路径、详情图…）")

        # 直接提供图片清单时没有目录分流。逐行绑定的 URL 有确定归属，其余规格
        # 仍需在清单中找到同名文件。保留原始名称，上传后按相同顺序切回规格图。
        direct_specs = []
        if not image_dir and (task.get("规格模板_list") or task.get("规格参数1-名称") or task.get("specs")):
            direct_specs = _select_spec_images(task, asset_dir=opts.asset_dir)
            task["_规格图本地"] = direct_specs
            raw_images.extend(direct_specs)

        # 上游准备与执行可能跨天。先复查飞书再申请编辑 ID，失败不产生空草稿。
        _check_feishu_template(task, app_token=app_token, table_id=table_id, record_id=record_id)
        names_to_check = _attribute_names(task)
        if names_to_check:
            # template/mall 需要两个编辑 ID。只读一次实时模板，后续组装也用本次结果，
            # 防止旧任务携带的模板或本地映射表掩盖当前类目找不到的属性。
            cat_id, cat_ids = _draft_category(task, cli)
            if not cat_id:
                raise _PreflightError("无法确定拼多多类目，不能核对属性：" + "、".join(names_to_check))
            task["cat_id"], task["cat_ids"] = cat_id, cat_ids
            goods_id, commit_id = ensure_draft()
            template = _fetch_draft_template(cli, cat_id, goods_id, commit_id, required=True)
            _check_platform_names(names_to_check, template, cat_id)
            task["商品属性模板"] = template
            _step(report, "check_attribute_names", cat_id=cat_id, count=len(names_to_check))

        # ── ① 轮播图（主图）规范化：先于详情图处理 ──────────────────
        #
        # **顺序是杰哥定的：先轮播图，再压详情图**（2026-12-14）。
        #
        # 轮播图与详情图是**两套不同的平台规则**，审核驳回原文：
        #
        #     请重新上传第1张轮播图，注意图片应满足以下要求：
        #     1. 宽高比例为1：1或3:4； 2. 宽高须超过480px
        #
        # 早先只处理了详情图，主图原样直传——素材主图若不是 1:1/3:4，
        # 或者某一边没超过 480，就会被驳回，而驳回文案只说「第 1 张轮播图」，
        # 运营得自己回后台找是哪张。
        #
        # 合规的主图**不重复转码**：素材包里的主图多数本来就是 1200x1200/800x800，
        # 白转一遍既费时间又掉画质。
        if counts.get("main"):
            try:
                from ..image_prep import main_size_ok, make_main_image

                main_paths = [str(p) for p in _as_list(task.get("主图"))]
                if main_paths:
                    # **天然 1:1 的图优先排第一**（2026-12-14 杰哥要求）。
                    #
                    # 平台的驳回文案说的是「第 1 张轮播图」，所以第一张是谁很关键。
                    # 素材包「电脑端主图-其他素材」里的文件已按数字升序（01、02…），
                    # 但若 01 不是 1:1（比如被运营放成 4:3），把它转成 1:1 会留白边；
                    # 而 02 可能本身就是标准方图，直接用更好。
                    #
                    # 规则：**天然合规（1:1 或 3:4，且宽高都 >480）的排前面**，
                    # 各自内部保持原有数字顺序。这样第一张要么本来就是 1:1，
                    # 要么是唯一能救的那张，不会因为某个不合规素材顶在首位被驳回。
                    try:
                        from ..decorate import image_size as _rank_measure
                        from ..image_prep import main_size_ok as _rank_ok

                        def _rank_key(item: tuple[int, str]) -> tuple[int, int]:
                            index, path_text = item
                            try:
                                rw, rh = _rank_measure(Path(path_text))
                                native = _rank_ok(rw, rh)
                            except Exception:  # noqa: BLE001 — 量不出当不合规
                                native = False
                            return (0 if native else 1, index)

                        ranked = [
                            p for _, p in sorted(
                                enumerate(main_paths), key=_rank_key
                            )
                        ]
                        if ranked != main_paths:
                            logger.info(
                                "步骤:轮播图重排 天然合规的提到前面 %s -> %s",
                                [Path(p).name for p in main_paths],
                                [Path(p).name for p in ranked],
                            )
                        main_paths = ranked
                    except Exception as exc:  # noqa: BLE001 — 排序失败就用原顺序
                        logger.warning("步骤:轮播图排序跳过（用原顺序）%s: %s",
                                       type(exc).__name__, exc)
                    work_dir = Path(tempfile.mkdtemp(prefix="pdd-main-fit-"))
                    fitted_main: list[str] = []
                    kept = converted = 0
                    failed: list[str] = []
                    for index, local in enumerate(main_paths):
                        src = Path(local)
                        if not src.is_file():
                            fitted_main.append(local)  # 远程 URL 原样传下去
                            continue
                        try:
                            from ..decorate import image_size as _measure

                            width, height = _measure(src)
                        except Exception:  # noqa: BLE001 — 量不出就当不合规，走转码
                            width = height = 0
                        if main_size_ok(width, height):
                            fitted_main.append(local)
                            kept += 1
                            continue
                        out_path = work_dir / f"main_{index + 1:02d}.jpg"
                        try:
                            make_main_image(src, out_path)
                            fitted_main.append(str(out_path))
                            converted += 1
                        except Exception as exc:  # noqa: BLE001 — 转不了就用原图，让审核去说
                            logger.warning(
                                "步骤:轮播图规范化失败（用原图）%s %dx%d: %s",
                                src.name, width, height, exc,
                            )
                            fitted_main.append(local)
                            failed.append(f"{src.name}: {exc}")
                    # 替换 raw_images 里对应的原图条目，顺序不变
                    for old, new in zip(main_paths, fitted_main):
                        if old in raw_images:
                            raw_images[raw_images.index(old)] = new
                    task["主图"] = fitted_main
                    _step(
                        report,
                        "main_fit",
                        count=len(fitted_main),
                        kept=kept,
                        converted=converted,
                        failed=len(failed),
                        dir=str(work_dir),
                    )
                    if failed and converted == 0 and kept == 0:
                        # 一张都没搞定 → 必定被「宽高比 1:1 或 3:4」驳回。
                        logger.error(
                            "步骤:轮播图规范化全部失败 %d 张，原图直传会被驳回。首个原因：%s",
                            len(main_paths), failed[0] if failed else "未知",
                        )
                        raise PublishError(
                            "轮播图规范化全部失败（%d 张），无法保证合规比例。%s\n"
                            "多半是图像库没装：pip install Pillow  然后重跑。"
                            % (len(main_paths), failed[0] if failed else "")
                        )
                    # **把第一张轮播图是谁打出来**（2026-12-14 加）。
                    #
                    # 平台驳回说的是「第 1 张轮播图」，但日志原先只有「gallery
                    # 主图 5 张」这种汇总，看不出实际排第一的是哪个文件、多大、
                    # 是否天然合规——现场只能猜。这里逐张列出顺序，
                    # 第一张单独强调，对不上时一眼能看出来。
                    try:
                        from ..decorate import image_size as _measure_main

                        ordered: list[str] = []
                        for idx, local in enumerate(fitted_main):
                            try:
                                mw, mh = _measure_main(Path(local))
                                ordered.append(
                                    "%d)%s %dx%d" % (idx + 1, Path(local).name, mw, mh)
                                )
                            except Exception:  # noqa: BLE001 — 量不出就只记文件名
                                ordered.append("%d)%s" % (idx + 1, Path(local).name))
                        if ordered:
                            logger.info(
                                "步骤:轮播图顺序 共%d张 首图=%s | %s",
                                len(ordered),
                                ordered[0],
                                "; ".join(ordered),
                            )
                            _step(report, "main_order", total=len(ordered),
                                  first=ordered[0], all=ordered)
                    except Exception:  # noqa: BLE001 — 纯观测，失败不影响流程
                        pass
            except Exception as exc:  # noqa: BLE001 — 整段失败就按原图走
                logger.warning(
                    "步骤:轮播图规范化整段失败（按原图继续）%s: %s",
                    type(exc).__name__, exc,
                )

        # ── 详情图转码：全部压到宽度 ≤1200 / 高度 ≤1500 ──────────────
        #
        # **为什么必须转**（2026-12-08 审核驳回原文）：
        #
        #     请重新上传第3张详情图，注意图片宽度应为480-1200px，高度应为1500px以内.
        #
        # 素材包里的详情图多是 1200x2000+，直接进 ``gallery`` 的 ``type=2``
        # 必被逐张驳回。之前为了绕开它把 gallery 砍成 1 张，结果后台只显示 1 张
        # 详情图——砍错了地方。正解是**把图本身做合规**，然后全部放进去。
        #
        # 只处理 ``images_split`` 分流出来的详情图（``counts["detail"] > 0``）：
        # 主图/规格图/白底图各有自己的尺寸要求，不能一起转。
        # 转码产物写到独立临时目录，由下面的 ``_转码目录`` 记录，随本次调用结束清理。
        if counts.get("detail"):
            try:
                from ..image_prep import make_detail_thumb

                detail_paths = [str(p) for p in _as_list(task.get("详情图"))]
                if detail_paths:
                    work_dir = Path(tempfile.mkdtemp(prefix="pdd-detail-fit-"))
                    fitted: list[str] = []
                    converted = 0      # 真正转码成功的张数
                    failed: list[str] = []
                    for index, local in enumerate(detail_paths):
                        src = Path(local)
                        if not src.is_file():
                            fitted.append(local)  # 远程 URL 原样传下去
                            continue
                        out_path = work_dir / f"detail_{index + 1:02d}.jpg"
                        try:
                            make_detail_thumb(src, out_path)
                            fitted.append(str(out_path))
                            converted += 1
                        except Exception as exc:  # noqa: BLE001 — 转不了就用原图，让审核去说
                            logger.warning(
                                "步骤:详情图转码失败（用原图）%s: %s", src.name, exc
                            )
                            fitted.append(local)
                            failed.append(f"{src.name}: {exc}")
                    # 用转好的路径替换 raw_images 里对应的原图条目，顺序不变
                    #
                    # **必须按位置替换，不能按值查**（2026-12-14 修，这是个真 bug）。
                    #
                    # 分流阶段有意让「详情首图复用主图首张」：
                    #     cover = image_set.mains[:1]
                    #     detail_paths = cover + [详情切片...]
                    # 于是 ``raw_images`` 里 **同一个 01.jpg 出现两次**——
                    # 位置 0（主图）和位置 n_main（详情首图）。
                    #
                    # 而 ``raw_images.index(old)`` 返回的是**第一个**匹配，也就是
                    # 位置 0。结果主图首张被详情图的转码产物（1200x1500）覆盖，
                    # 上传后 gallery 里 type=1 的第一张就成了 4:3 竖图，
                    # 平台按「第 1 张轮播图宽高比不是 1:1」驳回。
                    #
                    # 详情图段在 raw_images 里的起点就是主图张数，按
                    # ``起点 + i`` 定位即可，绝不会碰到主图段。
                    offset = int(counts.get("main") or 0)
                    replaced = 0
                    for i, new in enumerate(fitted):
                        pos = offset + i
                        if pos < len(raw_images):
                            raw_images[pos] = new
                            replaced += 1
                    # task["详情图"] 也要跟着换：后面 build_draft 要靠它对齐 URL 顺序
                    task["详情图"] = fitted
                    # ``replaced`` 只说明「路径条目替换了几条」，**不代表转码成功**。
                    # 早先一次 15 张全失败，报告仍写 replaced=15，看着像成功——
                    # 现场就是这么被骗过去的。现在把 converted/failed 一起记上。
                    _step(
                        report,
                        "detail_fit",
                        count=len(fitted),
                        replaced=replaced,
                        converted=converted,
                        failed=len(failed),
                        dir=str(work_dir),
                    )
                    if converted == 0 and detail_paths:
                        # 一张都没转成，等于图全是超高原图，上架必被审核驳回。
                        # 宁可在这里明确报出来，也别让下游白跑一趟上传。
                        logger.error(
                            "步骤:详情图转码全部失败 %d 张，原图将直接进 gallery 且很可能被"
                            "「高度应 1500px 以内」驳回。首个原因：%s",
                            len(detail_paths),
                            failed[0] if failed else "未知",
                        )
                        raise PublishError(
                            "详情图转码全部失败（%d 张），无法保证 gallery 尺寸合规。%s\n"
                            "多半是图像库没装：pip install Pillow  然后重跑。"
                            % (len(detail_paths), failed[0] if failed else "")
                        )
            except Exception as exc:  # noqa: BLE001 — 整段失败就按原图走
                logger.warning(
                    "步骤:详情图转码整段失败（按原图继续）%s: %s", type(exc).__name__, exc
                )

        image_urls = _with_retry(
            lambda: resolve_image_urls(raw_images, galerie=gal, options=opts, client=cli),
            retries=opts.retries,
            backoff=opts.retry_backoff_sec,
            what="图片上传",
        )
        # 上传完成立刻记 upload_images，这样它自己的 elapsed_sec 才是真正的上传耗时
        # （旧实现把它挪到切片之后记录，计时口径会错位）。
        _step(report, "upload_images", count=len(image_urls), urls=image_urls)
        report["image_urls"] = image_urls
        if direct_specs:
            # 直接清单没有 counts 分段，避免规格图被草稿组装器算成详情图。
            task["规格图"] = image_urls[-len(direct_specs):]
            image_urls = image_urls[:-len(direct_specs)]
        # **核对上传输入顺序与输出顺序是否一致**（2026-12-14 加）。
        #
        # 现场问题：日志里 main_order 明确说首图是 01.jpg 1200x1200，但上传完
        # image_urls[0] 下载回来量到 1200x1500（详情图转码尺寸），随后
        # gallery type=1 的第一张就成了详情图 —— 平台按「第 1 张轮播图」驳回。
        #
        # 上传输出是 ``slots[index]`` 按输入下标回填的，理论上保序；这里把
        # 输入前 n_main 个文件名和输出前 n_main 个 URL 尾巴一起打出来，
        # 一眼能看出是「输入就错了」还是「输出错位了」。
        try:
            n_head = int(counts.get("main") or 0)
            if n_head:
                head_in = [Path(str(p)).name for p in raw_images[:n_head]]
                head_out = [str(u)[-28:] for u in image_urls[:n_head]]
                logger.info(
                    "步骤:上传顺序核对 主图位 %d 张 输入=%s 输出=%s",
                    n_head, head_in, head_out,
                )
                _step(report, "upload_order_check",
                      main_slots=n_head, inputs=head_in, outputs=head_out)
        except Exception:  # noqa: BLE001 — 纯观测
            pass
        # 按上传时的顺序切回 URL：主图 → 详情 → 规格 → 白底。
        # 只有走过分流（counts 非零）才切；没分流时保持老行为（全部当图源）。
        if sum(counts.values()):
            n_main, n_detail, n_spec, n_white = (
                counts["main"], counts["detail"], counts["spec"], counts["white"]
            )
            # 详情图的**本地原图路径**要留着：写 decorationDetail 楼层时需要真实
            # 宽高，量本地文件最快（下 URL 要额外拉一遍 20MB 图）。
            detail_local = list(task.get("详情图") or [])
            cursor = 0
            task["主图"] = image_urls[cursor:cursor + n_main]; cursor += n_main
            task["详情图"] = image_urls[cursor:cursor + n_detail]; cursor += n_detail
            task["规格图"] = image_urls[cursor:cursor + n_spec]; cursor += n_spec
            if n_white:
                task["白底图"] = image_urls[cursor:cursor + n_white][0]
                cursor += n_white
            task["_详情图本地"] = detail_local
            _step(
                report,
                "image_urls_split",
                main=len(task["主图"]),
                detail=len(task["详情图"]),
                spec=len(task["规格图"]),
                white=task.get("白底图"),
            )

        # 上传完成后启动详情图 file_id 后台登记池：只依赖已上传的详情图 URL，
        # 不依赖 goods_id/白底图；与后面的 create_new、白底图登记重叠执行。
        detail_urls_for_file_id = [
            str(u).strip()
            for u in _as_list(task.get("详情图"))
            if str(u).strip().startswith(("http://", "https://"))
        ]
        detail_file_ids: dict[str, int] | None = None
        if not opts.file_id_enabled:
            detail_file_ids = {}
            _step(report, "file_id_registration", skipped=True, reason="详情图 file_id 登记已关闭，直接使用图片 URL",
                  detail_count=len(detail_urls_for_file_id), requested=0, registered=0, failed=0, duration_sec=0)
        elif detail_urls_for_file_id and resolve_file_id_concurrency() > 1:
            try:
                file_id_job = FileIdRegistrationJob(detail_urls_for_file_id, cli)
                file_id_job.start()
            except Exception as exc:  # noqa: BLE001 — 启动失败退回串行登记，不阻断主流程
                file_id_job = None
                logger.warning(
                    "步骤:详情图 file_id 并发登记启动失败（回退串行）%s: %s",
                    type(exc).__name__,
                    exc,
                )
        elif detail_urls_for_file_id:
            # 默认 1 并发：不启动并发池，沿用 build_draft 内原有的串行登记路径
            # （该路径在 2026-12-14 的 11 张详情图上实测成功；并发 2 + 3s 在
            # 2026-12-16 实测全部 40002，必须先保证可用再谈提速）。
            logger.info("步骤:详情图 file_id 使用串行登记（默认 1 并发）")

        # 传完图到保存之间的缓冲。抖店侧实测「传完立刻提交」容易触发风控，
        # 那边默认等 60–120 秒；pdd 纯接口、风控面小，默认不等待，
        # 需要跟抖店同节奏时把 options.post_upload_wait_sec 设成 (60, 120)。
        wait_low, wait_high = (opts.post_upload_wait_sec or (0.0, 0.0))[:2]
        wait_low, wait_high = max(0.0, float(wait_low)), max(0.0, float(wait_high))
        if wait_high > 0:
            pause = random.uniform(wait_low, max(wait_low, wait_high))
            _step(report, "post_upload_wait", seconds=round(pause, 1))
            time.sleep(pause)

        # 有属性的任务已在校验阶段申请过编辑 ID，复用同一对 ID 保存。
        goods_id, commit_id = ensure_draft()

        # ②.5 白底图登记到素材中心（``material/createDraft``）
        #
        # **为什么必须调**（2026-12-07 抓包对照后确认）：
        # 早先只把白底图 URL 写进 ``goodsCommit/action/edit`` 的
        # ``prefillWhitePic`` 字段。保存能成功、商品能上架，但**素材中心里没有
        # 这条记录**——后台「商品素材」位置是空的，等于白底图没传。
        #
        # 前端在商品编辑页选完白底图会发两个请求：
        #   ① ``file.pinduoduo.com/v3/store_image``          传图床（我们已有）
        #   ② ``mms.pinduoduo.com/giraffe/mms/material/createDraft``  登记素材
        # 第 ② 步我们一直没做，缺的就是它。
        #
        # 顺序：必须在 ``create_new`` **之后**（接口要 goods_id），
        # 在 ``save`` **之前**（save 会校验素材位）。
        #
        # 失败不阻断主流程：白底图缺失只影响后台素材展示与部分类目审核，
        # 商品本身能上架；直接把整单弄挂不划算。报告里记 ``white_material``。
        white_url = str(task.get("白底图") or "").strip()
        if white_url.startswith(("http://", "https://")) and int(goods_id or 0):
            try:
                from ..material import register_white_pic

                # 类目此时已由 ``_resolve_category`` 填进 task，直接用
                white_cat_ids = task.get("cat_ids") or None
                white_res = register_white_pic(
                    client,
                    int(goods_id),
                    url=white_url,
                    cat_ids=list(white_cat_ids) if white_cat_ids else None,
                )
                logger.info(
                    "步骤:白底图已登记素材中心 ok=%s verified=%s",
                    white_res.get("ok"),
                    white_res.get("verified"),
                )
                _step(
                    report,
                    "white_material",
                    ok=white_res.get("ok"),
                    verified=white_res.get("verified"),
                )
            except Exception as exc:  # noqa: BLE001 — 素材登记失败不拖垮整单
                logger.warning(
                    "步骤:白底图登记素材中心失败（继续）%s: %s", type(exc).__name__, exc
                )
                _step(
                    report,
                    "white_material",
                    error="%s: %s" % (type(exc).__name__, exc),
                )
        else:
            _step(report, "white_material", skipped=True, reason="没有白底图 URL")

        # ②.5 等详情图 file_id 登记池结束（此前已与 create_new/白底图登记重叠），
        # 单独记一条步骤：duration_sec 是登记池真实总耗时，elapsed_sec 只表示
        # 主线程从上一埋点到这里的等待间隔。
        if file_id_job is not None:
            file_id_result: FileIdRegistrationResult = file_id_job.wait()
            detail_file_ids = file_id_result.file_ids
            _step(
                report,
                "file_id_registration",
                duration_sec=file_id_result.duration_sec,
                requested=file_id_result.requested,
                unique=file_id_result.unique,
                registered=len(file_id_result.file_ids),
                failed=len(file_id_result.failures),
                concurrency=file_id_result.concurrency,
                interval_ms=file_id_result.interval_ms,
                aborted=file_id_result.aborted,
                abort_reason=file_id_result.abort_reason,
                failure_samples=file_id_result.failures[:3],
            )
            if file_id_result.aborted:
                raise PublishError(
                    "详情图 file_id 连续登记失败，停止上架：%s"
                    % (file_id_result.abort_reason or "连续失败达到阈值")
                )

        # ③ 组装 157 字段（传 client 后才会尝试多 SKU：需要拉类目规格名）
        draft = build_draft_from_task_params(
            task,
            goods_id=int(goods_id),
            goods_commit_id=commit_id,
            image_urls=image_urls,
            client=cli,
            options=opts,
            detail_file_ids=detail_file_ids,
        )
        body = build_body(draft)
        _step(
            report,
            "build_body",
            fields=len(body),
            cat_id=draft.cat_id,
            sku_count=len(body.get("skus") or []),
            gallery=len(body.get("gallery") or []),
        )

        # ④ 保存草稿
        saved = _with_retry(
            lambda: gc.save_body(body),
            retries=opts.retries,
            backoff=opts.retry_backoff_sec,
            what="save(edit)",
        )
        _step(report, "save", result=saved.get("result") if isinstance(saved, dict) else saved)

        # ④.5 详情图楼层：走 ``decoration/commit/save`` 单独提交
        #
        # 为什么单独一步（2026-12-07 杰哥要求）：
        # ``goodsCommit/action/edit`` 里带的 ``decorationDetail`` 虽然服务端认，
        # 但那是「保存商品时顺带存一下」，真正的商详写入口是
        # ``decoration/commit/save``——它有独立的 goods_id + commit_id 上下文，
        # 写完能立刻用 ``decoration/commit/query/V2`` 回读确认楼层数。
        #
        # 这一步必须在 ``save`` **之后**（商品得先有草稿记录），
        # 在 ``submit`` **之前**（submit 会校验详情图数量）。
        #
        # 失败不阻断 submit：详情图缺失会让商品详情页空白，但商品本身能上架；
        # 直接抛异常反而把「能上的商品」弄成「整单失败」。
        # 报告里记 ``decoration_save`` 便于事后补图。
        #
        # 三个前置条件都满足才走独立接口：
        #   1. 真有楼层可写（``draft.decoration_detail`` 非空——量不出宽高的层
        #      在 ``build_draft_from_task_params`` 里已被跳过，不会有空壳楼层）；
        #   2. 开关打开（``PDD_DETAIL_VIA_DECORATION``，默认开）；
        #   3. 有 ``goods_id`` 且 ``client`` 可用——``client`` 是可选参数，
        #      没传时 ``save_image_floors`` 连不上接口，直接跳过更清楚。
        #
        # 注意用 ``draft.decoration_detail`` 而不是某个叫 ``floors`` 的变量：
        # ``floors`` 是 ``build_draft_from_task_params`` 的局部变量，
        # 到这一层已经装进 draft 了（2026-12-07 在这里踩过 NameError）。
        floors = list(draft.decoration_detail or [])
        if floors and opts.detail_via_decoration and int(draft.goods_id or 0) and client is not None:
            try:
                from ..decorate import save_image_floors

                floor_payload = [
                    {
                        "url": str(f.get("content_list", [{}])[0].get("img_url") or ""),
                        "width": int(f.get("content_list", [{}])[0].get("width") or 0),
                        "height": int(f.get("content_list", [{}])[0].get("height") or 0),
                    }
                    for f in floors
                    if f.get("content_list")
                ]
                floor_payload = [p for p in floor_payload if p["url"]]
                deco = _with_retry(
                    lambda: save_image_floors(
                        client,
                        goods_id=int(draft.goods_id),
                        goods_commit_id=draft.goods_commit_id,
                        images=floor_payload,
                    ),
                    retries=opts.retries,
                    backoff=opts.retry_backoff_sec,
                    what="decoration/commit/save",
                )
                # ``save_image_floors`` 保存成功后会自动调 ``decoration/preview``，
                # 结果挂在 ``_preview``；失败则挂 ``_preview_error``。
                # 只 save 不 preview 的话楼层进了库但详情页渲染不出来，
                # 所以这两个键要进报告，别只看 result=true 就以为完事了。
                preview_ok = isinstance(deco, dict) and bool(deco.get("_preview"))
                preview_err = (deco.get("_preview_error") if isinstance(deco, dict) else None)
                logger.info(
                    "步骤:详情图楼层已单独提交 goods_id=%s 楼层=%d preview=%s",
                    draft.goods_id,
                    len(floor_payload),
                    "ok" if preview_ok else (preview_err or "未生成"),
                )
                _step(
                    report,
                    "decoration_save",
                    floors=len(floor_payload),
                    preview=preview_ok,
                    preview_error=str(preview_err)[:200] if preview_err else None,
                    result=(deco.get("result") if isinstance(deco, dict) else None),
                )
            except Exception as exc:  # noqa: BLE001 — 详情图失败不拖垮整单
                logger.warning(
                    "步骤:详情图楼层单独提交失败（继续 submit）%s: %s",
                    type(exc).__name__,
                    exc,
                )
                _step(report, "decoration_save", error="%s: %s" % (type(exc).__name__, exc))

        # ⑤ 正式提交
        # **不写素材中心短标题（type=4）**：2026-12-05 业务确认「拼多多没有短标题」，
        # 二次加工数据时这一列直接忽略（见 ``build_draft_from_task_params`` 里
        # ``tiny_name = ""``）。之前每次都尝试写，而 ``material/create`` 对全新
        # ``create_new`` 壳必然回 ``40002 操作太过频繁``（平台侧素材中心还没这商品
        # 的行），三次重试白烧 104 秒，且写不写都不影响 submit ——实测手动建的商品
        # 素材中心里只有 type=1 白底图、没有 type=4 短标题，照样上架成功。
        #
        # 同理**不再保留「submit 报 1000132 就补写短标题重试」的兜底**：
        # 那条兜底原先靠 ``if "1000132" not in str(exc)`` 判错误码，而
        # ``CommitError``/``PddApiError`` 都没重写 ``__str__``，``str(exc)`` 只有
        # 构造时传入的 message（``client.parse_response`` 的文案是
        # ``接口返回 success=false: {error_msg}``，不含 ``error_code``），所以判据
        # 恒为真、分支永远进不去——属于「看着有保护、实际没有」的死代码。
        # 业务已定不做短标题，直接删掉比留个跑不到的假兜底更清楚：
        # 真报 1000132 时就按 ``ERROR_HINTS[1000132]`` 的处置走（联系类目运营）。
        if opts.do_submit:
            # **submit 只发 6 个字段**（2026-12-07 抓包对照后改的）。
            #
            # 抓包里点「提交」时 ``/glide/v2/mms/edit/commit/submit`` 的 body 是::
            #
            #     {"goods_commit_id":"...", "goods_id":..., "is_onsale":false,
            #      "third_type":0, "if_allow_submit_mall_checking":true,
            #      "crawlerInfo":"<anti-content>"}
            #
            # 而 157 字段整包是 ``goodsCommit/action/edit`` 的事。两个接口职责不同：
            # edit 存表单，submit 按已存的单子提交。
            #
            # 早先我们把整包发给 submit，里面 ``check_status`` / ``is_draft`` 这类
            # 状态位会被当成本次要写的值**再改一遍商品状态**——接口回 success=true，
            # 但商品状态不对，排查时毫无线索。
            from .commit import minimal_submit_body

            # ``is_onsale=True`` = **真发布**。手动点击抓包（2026-12-08）确认：
            # 用户点「发布」时前端传的就是 ``true``；传 ``false`` 只会把商品存成
            # 草稿/待审，后台看不到上架，但接口仍回 success=true——
            # 「流程全绿、店里是草稿、手动点一下就上」那个现象就是它造成的。
            submit_body = minimal_submit_body(body, is_onsale=True)

            # ``crawlerInfo``（body 字段）必须与请求头 ``anti-content`` 逐字符相同
            # ——抓包实证两者是同一个串。而 ``_submit_once`` 内部会让客户端
            # ``retry_backoff_ms = ()`` **一次成型、不再重试**（重试会在平台可能
            # 已受理的情况下重复发品）。既然不重试，anti-content 就不会在途中被
            # 换掉，所以这里**发之前主动刷一次**，再把当时的值写进 body 即可。
            #
            # 2026-12-07 的 54001 就是没做这一步：body 里是 5 分钟前采的旧串，
            # 客户端重试链又把 header 刷成新的，两者对不上，4 次尝试全 54001。
            try:
                client.ensure_anti(force=True)
            except Exception as exc:  # noqa: BLE001 — 采集失败就用手上那份
                logger.warning("步骤:submit 前刷新 anti-content 失败 %s: %s", type(exc).__name__, exc)
            _anti_now = str(getattr(client, "_anti_content", "") or "")
            if _anti_now:
                submit_body["crawlerInfo"] = _anti_now

            # ``_submit_once``（2026-12-08 从 origin/main 合入）负责两件旧代码没有的事：
            #   ① ``_leased_write``：调度租约丢了就不发请求，防换手后重复发品；
            #   ② 「未收到回执」单独记账（``submission_uncertain``），不盲目重发——
            #      超时可能是平台已受理，重发会在店里多出一条商品。
            _submit_once(report, gc, submit_body)
        else:
            _step(report, "submit", skipped=True, reason="do_submit=false（仅保存草稿）")
            report["submitted"] = False

        # ⑥ 校验
        if opts.verify and opts.do_submit:
            checker = verify_fn or verify_published
            result = checker(
                int(goods_id),
                client=cli,
                expect_title=draft.goods_name or None,
                allow_pending=opts.allow_pending,
            )
            report["verify"] = result.to_dict()
            _step(report, "verify", state=result.state, ok=result.ok)

        report["ok"] = True
        return report

    except _PreflightError as exc:
        # 旧队列只对正常返回的报告执行飞书回写。显式返回失败，让两个入口都在
        # 现有租约内回写一次。空草稿 ID 仅保留在 create_new 步骤，不能当作已发布商品。
        reason = str(exc)
        report.update(ok=False, error=reason, block=[reason], validation_error=reason,
                      goods_id=None, goods_commit_id=None)
        _step(report, "error", error=reason)
        return report
    except Exception as exc:  # noqa: BLE001 — 报告必须带错误落盘再抛
        report["error"] = f"{type(exc).__name__}: {exc}"
        code = getattr(exc, "code", None)
        report["error_code"] = code
        # Worker 上报失败原因只认 report["block"]（scheduler/worker.py 里取的就是它），
        # 缺了这个字段任务列表只会显示「job ok=false」，排障时看不到真因。
        # 平台错误码优先映射成人话，映射不到才退回异常原文。
        report["block"] = [ERROR_HINTS.get(str(code)) or report["error"]]
        _step(report, "error", error=report["error"], code=code)
        raise
    finally:
        # 主流程异常退出时取消未开始的登记任务并恢复主客户端原节流策略。
        if file_id_job is not None:
            file_id_job.close()
        report["finished_at"] = _now()
        if opts.report_path:
            try:
                dump_report(report, opts.report_path)
            except Exception:  # noqa: BLE001 — 落盘失败不能盖住主错误
                logger.exception("报告落盘失败: %s", opts.report_path)


def dump_report(report: dict[str, Any], path: str | Path) -> Path:
    """把报告写成 JSON（父目录自动建）。

    每个步骤的 ``elapsed_sec`` 已由 ``_step()`` 写在当前步骤上，落盘前只清理
    ``_last_step_mono`` 这类内部记账字段。旧实现会在最后一步缺耗时的时候用
    started_at→finished_at 兜底，那会把整单耗时误记成最后一步（例如 verify 恒等于
    整单时长）；这里不再做这种覆盖，缺值就是缺值。
    """
    report.pop("_last_step_mono", None)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _parse_at(value: Any) -> Any:
    """把 ``_now()`` 产出的 ISO 字符串解析回 ``datetime``；解析不了返回 ``None``。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        from datetime import datetime

        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None
