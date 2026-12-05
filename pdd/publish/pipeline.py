# -*- coding: utf-8 -*-
"""拼多多上架编排：取数 → 传图 → 建壳 → 保存 → 提交 → 校验 → 出报告。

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
- **不静默吞错**：每一步失败都写到 ``report["steps"]``，并把异常原样抛给调用方；
  报告仍然落盘，方便批量场景定位「是哪个商品的哪一步挂了」。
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

# json：报告落盘。
import json

# logging：与 common.runlog 一致的 logger。
import logging

# tempfile：远程图先落临时目录再上传。
import tempfile

# time：报告里的耗时统计。
import time

# Path：本地图片 / 报告路径。
from pathlib import Path

# typing：标注。
from typing import Any, Callable

# urllib.parse：解析图片 URL 的 host。
from urllib.parse import urlparse

# requests：下载远程图片（不带登录态的公开 URL 也能拉）。
import requests

from ..client import PddApiError, PddClient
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

logger = logging.getLogger(__name__)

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


class PublishError(Exception):
    """编排层失败（入参不全 / 图片处理失败 / 建壳失败等）。"""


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



def _now() -> str:
    """报告里的时间戳（本地时间，人看）。"""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _step(report: dict[str, Any], name: str, **detail: Any) -> None:
    """往报告里追加一条步骤记录：批量排查时按 ``steps`` 顺序读即可。"""
    entry = {"step": name, "at": _now()}
    entry.update(detail)
    report.setdefault("steps", []).append(entry)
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
    """金额 → 分。

    约定（写死并在文档里说明，避免"看着像 29.9 就自动乘 100"的隐式推断）：
    ``售价`` / ``价格`` / ``price`` 这类**裸键按分**处理（与 ``apps/jobs/pdd_publish.example.json``
    一致）；要按元给，就用带单位的键 ``售价元`` / ``price_yuan``。
    """
    if value in (None, ""):
        return 0
    if isinstance(value, (int,)) or (isinstance(value, float) and float(value).is_integer()):
        return int(value)
    text = str(value).strip().replace(",", "")
    try:
        # 带单位的键允许小数元
        return int(round(float(text) * 100))
    except ValueError as exc:
        raise PublishError(f"{key} 不是合法金额: {value!r}") from exc


def _as_int(value: Any, *, key: str, default: int = 0) -> int:
    if value in (None, ""):
        return default
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError) as exc:
        raise PublishError(f"{key} 不是整数: {value!r}") from exc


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
            try:
                return int(round(float(str(value).strip().replace(",", "")) * 100))
            except ValueError as exc:
                raise PublishError(f"{yuan_key} 不是合法金额: {value!r}") from exc
    return _as_cents(_first(task, *cents_keys), key=key)


def _normalize_tiny_name(tiny: str, goods_name: str) -> str:
    """规整「素材中心短标题」（``tiny_name``）。

    实测约束（2026-12-01 提交报错）：**长度必须介于 8~20 个字**。
    业务表里的「产品短标题」常常只有 2~4 个字（如「布尿裤」），直接用会被服务端退回，
    所以这里做一次显式兜底：

    1. 给的短标题本身合规（8~20）→ 原样用；
    2. 不合规但商品标题够长 → 取标题前 20 个字；
    3. 都不够 → 抛错并说明规则（不猜、不填充无意义字符）。
    """
    text = str(tiny or "").strip()
    if 8 <= len(text) <= 20:
        return text

    title = str(goods_name or "").strip()
    if len(title) >= 8:
        return title[:20]

    raise PublishError(
        "素材中心短标题（tiny_name）要求 8~20 个字："
        f"当前「产品短标题」={text!r}（{len(text)} 字），商品标题也太短（{len(title)} 字）。"
        "请在 task_params 里补一个 8~20 字的「产品短标题」。"
    )


def _ensure_short_title(
    cli: PddClient,
    goods_id: int,
    title: str,
    report: dict[str, Any],
    *,
    force: bool = False,
) -> str | None:
    """确保素材中心那条「短标题」（type=4）存在且非空，返回最终写入的文案。

    为什么提交前要单独做这一步：``commit/submit`` 报
    ``1000132 素材中心短标题长度需介于8~20个字`` 时，改本接口请求体里的
    ``tiny_name`` 是无效的——校验读的是素材中心记录（``MATERIAL_TYPE.TITLE = 4``）。
    实测：``POST giraffe/mms/material/create {goods_id, type:4, content, source:4}``
    成功后回查 ``queryByGoods`` 就能看到 ``type=4 type_name=短标题``。

    失败一律只记 report、不抛：短标题补不上时，submit 那边会给出更准确的原因，
    我们不需要在这里把流程打断。
    """
    from ..material import SHORT_TITLE_TYPE, query_materials, set_short_title

    text = (title or "").strip()
    if not (8 <= len(text) <= 20):
        # 不合规的短标题先按既有规则兜底（取商品标题前 20 字）
        try:
            text = _normalize_tiny_name(text, str(report.get("goods_name") or ""))
        except PublishError:
            _step(report, "short_title", skipped=True, reason="短标题长度不合规且无法兜底")
            return None

    if not force:
        try:
            _, items = query_materials(
                cli, page=1, page_size=5, goods_id=int(goods_id), type_list=[SHORT_TITLE_TYPE]
            )
            for item in items:
                if item.type_ == SHORT_TITLE_TYPE and item.content.strip():
                    _step(report, "short_title", exists=True, content=item.content[:20])
                    return item.content.strip()
        except Exception as exc:  # noqa: BLE001 — 查询失败就直接尝试写
            _step(report, "short_title", query_error=f"{type(exc).__name__}: {exc}"[:120])

    try:
        result = set_short_title(cli, int(goods_id), text)
    except Exception as exc:  # noqa: BLE001
        # 新壳商品刚 save 完时，素材中心那条记录可能还没生成，
        # ``material/create`` 会回 40002 操作太过频繁 / 商品不存在。
        # 实测隔十几秒再试就能过，所以这里再补两次，仍失败就交给上层决定。
        first_error = f"{type(exc).__name__}: {exc}"[:160]
        for attempt in (1, 2):
            _step(report, "short_title", retry=attempt, error=first_error)
            time.sleep(15)
            try:
                result = set_short_title(cli, int(goods_id), text)
                break
            except Exception as retry_exc:  # noqa: BLE001
                first_error = f"{type(retry_exc).__name__}: {retry_exc}"[:160]
        else:
            _step(report, "short_title", ok=False, error=first_error)
            return None
    material_id = result.get("result") if isinstance(result, dict) else None
    _step(report, "short_title", ok=True, content=text, material_id=material_id)
    return text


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

    attrs = task.get("上架属性") or task.get("attributes")

    # 第 2 条：接口拉来的类目模板（调用方在 _run_once 里塞进 task）
    template = task.get("商品属性模板")
    if isinstance(template, dict) and template and isinstance(attrs, dict) and attrs:
        from ..attr import build_properties

        built = build_properties(template, attrs)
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
    quantity = _as_int(_first(task, "库存", "现货库存", "quantity"), key="库存")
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
    3. 笛卡尔积展开成组合，每个组合生成一条 SKU。

    价格：每个组合先按 ``规格倍数`` 放大**原价**，再过 :func:`_price_tiers`
    展开三档（拼单 = 原价×2 / 单买 = 原价×4 / 参考价 = 原价×8）。

    库存按 SKU 数均分（余数给第一条）——业务表通常只给总库存，
    这里不做「猜每个 SKU 各多少」的动作，均分是唯一不臆造的策略。
    解析不到规格时返回空列表，调用方据此退回单 SKU。
    """
    from ..spec import build_spec_combinations, list_spec_names, parse_spec_selections

    try:
        names = list_spec_names(cli, cat_id)
    except Exception:  # noqa: BLE001 — 类目没模板/接口异常都退回单 SKU
        return []
    if not names:
        return []

    selections = parse_spec_selections(task, names)
    if not selections:
        return []

    try:
        combos = build_spec_combinations(selections)
    except ValueError:
        return []
    if not combos:
        return []

    count = len(combos)
    each = total_quantity // count if count else 0
    remainder = total_quantity - each * count
    # 规格阶梯价：业务上常见「1 件按原价，2/4/8 件装成倍加价」。
    # 字段写法见 _sku_multipliers，未给时全部 1.0（老行为不变）。
    multipliers = _sku_multipliers(task, selections, count)
    scale_weight = str(task.get("规格倍数计重量") or "").strip().lower() in {"1", "true", "yes", "on"}
    # 飞书规格模板表：一行一个组合，带独立的 聚水潭_编码 / 现货库存 / 规格图
    row_index = _spec_row_index(task, len(combos[0]))
    skus: list[Sku] = []
    for index, combo in enumerate(combos):
        ratio = multipliers[index] if index < len(multipliers) else 1.0
        multi, single, _market = _price_tiers(base_cents, task, ratio=ratio)
        combo_key = tuple(sv.spec_name for sv in combo)
        spec_row = row_index.get(combo_key) or {}

        # 库存：飞书该行给了就用真实值，没给才按总数均分兜底
        row_qty = spec_row.get("现货库存")
        if row_qty not in (None, ""):
            quantity = _as_int(row_qty, key=f"规格「{'/'.join(combo_key)}」现货库存")
        else:
            quantity = each + (remainder if index == 0 else 0)

        skus.append(
            Sku(
                price=single,
                multi_price=multi,
                quantity=quantity,
                weight=int(round(weight_g * ratio)) if scale_weight else weight_g,
                # 聚水潭编码逐 SKU 独立，直接取该规格行的值，不拼后缀
                out_sku_sn=str(spec_row.get("聚水潭_编码") or "").strip(),
                thumb_url=str(spec_row.get("规格图") or "").strip(),
                spec=combo,
            )
        )
    return skus


def _sku_multipliers(
    task: dict[str, Any],
    selections: Sequence[tuple[Any, Sequence[str]]],
    count: int,
) -> list[float]:
    """解析每个规格组合的价格倍数。

    支持两种写法（键名任选 ``规格倍数`` / ``sku_multipliers``）：

    1. 列表：按**第一组规格的候选值顺序**对齐，如
       ``"规格倍数": [1, 2, 4, 8]``（对应「1件/2件/4件/8件」）；
    2. 字典：按规格值文本取，如
       ``"规格倍数": {"1件": 1, "2件": 2, "4件": 4, "8件": 8}``。

    多组规格（笛卡尔积）时按每个组合的第一组值取倍数；给的数量不够就按 1.0。
    """
    raw = task.get("规格倍数")
    if raw in (None, "", [], {}):
        raw = task.get("sku_multipliers")
    if raw in (None, "", [], {}):
        return [1.0] * count

    first_values: list[str] = []
    if selections:
        first_values = [str(v).strip() for v in (selections[0][1] or [])]

    result: list[float] = []
    if isinstance(raw, dict):
        for combo_first in first_values or [None]:
            value = raw.get(str(combo_first)) if combo_first is not None else None
            result.append(float(value) if value not in (None, "") else 1.0)
        return result or [1.0] * count
    if isinstance(raw, (list, tuple)):
        for item in raw:
            try:
                result.append(float(item))
            except (TypeError, ValueError):
                result.append(1.0)
        return result or [1.0] * count
    try:
        return [float(raw)] * count
    except (TypeError, ValueError):
        return [1.0] * count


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


def build_draft_from_task_params(
    task_params: dict[str, Any],
    *,
    goods_id: int | None = None,
    goods_commit_id: str | int | None = None,
    image_urls: list[str] | None = None,
    client: PddClient | None = None,
) -> GoodsDraft:
    """``task_params``（中文键）→ ``GoodsDraft``。

    :param goods_id: 覆盖 task_params 里的 ``goods_id``（建壳后回填）
    :param goods_commit_id: 同上
    :param image_urls: 已上传好的主图 + 图集 URL（第一张作主图，其余进 ``gallery``）
    :param client: 传了才会尝试多 SKU（需要拉类目规格名）；不传导则一律单 SKU
    """
    task = dict(task_params or {})

    gid = goods_id if goods_id is not None else _first(task, "goods_id", default=None)
    commit_id = (
        goods_commit_id
        if goods_commit_id is not None
        else _first(task, "goods_commit_id", "commit_id", default=None)
    )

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
    cat_id = _as_int(_first(task, "cat_id", "类目ID", default=0), key="cat_id")
    if not cat_id and cat_ids:
        cat_id = cat_ids[-1] if cat_ids[-1] else (cat_ids[-2] if len(cat_ids) > 1 else 0)
    if not cat_ids and cat_id:
        cat_ids = [cat_id]

    # 属性模板：实时拉类目模板，供 _build_properties 把飞书中文属性名映射成 ID。
    # 拉不到就什么都不做，_build_properties 会退回本地映射表 / 品牌兜底，不阻断发布。
    if (
        client is not None
        and cat_id
        and gid
        and commit_id
        and not task.get("商品属性模板")
    ):
        try:
            from ..attr import fetch_template

            task["商品属性模板"] = fetch_template(
                client,
                cat_id=cat_id,
                goods_commit_id=commit_id,
                goods_id=gid,
            )
        except Exception:  # noqa: BLE001 — 属性接口挂了不该让整单发不出去
            task["商品属性模板"] = {}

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
    single_price = max((sku.price for sku in skus), default=0)
    market = _price_tiers(price, task)[2] if price else 0
    explicit_market = _money(
        task, cents_keys=("市场价", "market_price"), yuan_keys=("市场价元", "market_price_yuan"), key="市场价"
    )
    if explicit_market > single_price:
        market = explicit_market
    if single_price and market <= single_price:
        market = single_price + 1000

    # 多 SKU：只有显式给了 client（能拉类目规格名）且业务表里有规格字段时才启用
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

    from .commit import GalleryImage  # 局部导入：避免循环 import 时的读序问题

    goods_name = str(_first(task, "商品标题", "标题", "goods_name", default="") or "")
    tiny_name = _normalize_tiny_name(
        str(_first(task, "产品短标题", "商品简称", "tiny_name", default="") or ""),
        goods_name,
    )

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
    main_urls = list(images[: len(task_main)]) if task_main else list(images[:1])
    detail_urls = [
        str(u) for u in (list(images[len(task_main):]) if task_main else list(images[1:]))
        if str(u).startswith("http")
    ] or task_detail

    # 轮播图必须 1~20 张，且**第一张主图也算轮播图**（image_url 只是封面引用）。
    # 实测漏掉它就会报「商品轮播图数量必须在1-20张之间」。
    gallery: list[GalleryImage] = [GalleryImage(url=u, type=1) for u in main_urls]
    gallery += [GalleryImage(url=u, type=2) for u in detail_urls]

    # ``goods_desc`` 是**纯文本**商品描述（在售商品的真实形态就是这样），不是详情图容器
    goods_desc = str(_first(task, "商品描述", "详情描述", "goods_desc", default="") or "")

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
        market_price=market,
        # 商品级 weight 单位是 kg（float），SKU 级是克（int）——两级不同，别换算错
        weight=round(weight_g / 1000.0, 3) if weight_g else 0.0,
        out_goods_sn=str(_first(task, "out_goods_sn", "聚水潭_编码", default="") or ""),
        skus=skus,
        goods_properties=_build_properties(task),
        cost_template_id=_as_int(_first(task, "cost_template_id", "运费模板id", default=0), key="cost_template_id"),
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
    - 远程地址先下载到 ``asset_dir``，再上传（素材域名不同但接口一样）。
    """
    out: list[str] = []
    tmp_dir = None
    for index, item in enumerate(images):
        text = str(item or "").strip()
        if not text:
            continue

        if text.startswith(("http://", "https://")) and _is_pdd_hosted(text):
            out.append(text)
            continue

        local: Path | None = None
        if text.startswith(("http://", "https://")):
            if tmp_dir is None:
                tmp_dir = Path(tempfile.mkdtemp(prefix="pdd-img-"))
            suffix = Path(urlparse(text).path).suffix or ".jpg"
            local = tmp_dir / f"img-{index}{suffix}"
            _download(text, local, headers=options.download_headers)
        else:
            candidate = Path(text)
            if options.asset_dir is not None and not candidate.is_absolute():
                candidate = Path(options.asset_dir) / candidate
            if not candidate.is_file():
                raise PublishError(f"图片不存在: {text}")
            local = candidate

        galerie.bucket_tag = options.gallery_bucket_tag or galerie.bucket_tag
        out.append(galerie.upload_image(local))
    return out


# ─────────────────────────────────────────────────────── 主流程


def _with_retry(
    fn: Callable[[], Any],
    *,
    retries: int,
    backoff: float,
    what: str,
) -> Any:
    """只对网络类异常重试；业务错误（CommitError / PddApiError）直接抛。

    批量发布最怕「网络抖一下就中断」；但也绝不能对业务校验失败反复重试
    （会重复建壳/重复提交）。
    """
    attempt = 0
    while True:
        try:
            return fn()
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

    report: dict[str, Any] = {"ok": False, "mode": "clone", "source_goods_id": int(opts.clone_from)}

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
    task_params: dict[str, Any],
    *,
    client: PddClient | None = None,
    options: PublishOptions | None = None,
    galerie: PddGalerie | None = None,
    commit: GoodsCommit | None = None,
    create_fn: Callable[[PddClient], Any] | None = None,
    verify_fn: Callable[..., GoodsVerifyResult] | None = None,
) -> dict[str, Any]:
    """完整上架一条商品，返回报告 dict。

    参数里所有 ``*_`` 依赖都可注入（``client`` / ``galerie`` / ``commit`` /
    ``create_fn`` / ``verify_fn``），单测直接给假对象即可，不打外网。

    两条路径：
    - ``options.clone_from`` 有值 → 走 :func:`publish_by_clone`
      （克隆 → 部分更新 → 最小 body 提交，**能带上详情图**，真机已打通）；
    - 否则走「建壳 → 传图 → 整包 edit → submit → 校验」的经典路径
      （纯接口下会被「详情图」校验拦住，见文档待办 17）。
    """
    opts = options or PublishOptions()
    if opts.clone_from:
        return publish_by_clone(task_params, options=opts, client=client)

    task = dict(task_params or {})
    report: dict[str, Any] = {
        "ok": False,
        "started_at": _now(),
        "goods_id": None,
        "goods_commit_id": None,
        "goods_name": str(_first(task, "商品标题", "标题", "goods_name", default="") or ""),
        "steps": [],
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

    try:
        # ① 图片：全部换成图床 URL
        raw_images: list[str] = []
        # 目录优先：飞书素材 zip 解压后是一堆图片，按文件名排序（01.jpg 会被排在第一）
        image_dir = str(_first(task, "图片目录", "资料文件夹地址", "asset_root", default="") or "").strip()
        if image_dir:
            folder = Path(image_dir)
            if not folder.is_dir():
                raise PublishError(f"图片目录不存在: {image_dir}")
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

        image_urls = _with_retry(
            lambda: resolve_image_urls(raw_images, galerie=gal, options=opts, client=cli),
            retries=opts.retries,
            backoff=opts.retry_backoff_sec,
            what="图片上传",
        )
        _step(report, "upload_images", count=len(image_urls), urls=image_urls)
        report["image_urls"] = image_urls

        # ② 建壳（幂等）：已有 goods_id 就不重复 create_new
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

        # ③ 组装 157 字段（传 client 后才会尝试多 SKU：需要拉类目规格名）
        draft = build_draft_from_task_params(
            task,
            goods_id=int(goods_id),
            goods_commit_id=commit_id,
            image_urls=image_urls,
            client=cli,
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

        # ⑤ 正式提交：先确保素材中心短标题（type=4），再 submit
        if opts.do_submit:
            short_title = _ensure_short_title(
                cli,
                int(goods_id),
                draft.tiny_name or draft.goods_name,
                report,
            )
            try:
                submitted = _with_retry(
                    lambda: gc.submit(body),
                    retries=opts.retries,
                    backoff=opts.retry_backoff_sec,
                    what="submit",
                )
            except CommitError as exc:
                # 1000132 = 素材中心短标题不合规：补写一次再重试（这是唯一会自动重试的业务码）
                if "1000132" not in str(exc):
                    raise
                _step(report, "submit", retry_reason="1000132 短标题", short_title=short_title)
                _ensure_short_title(
                    cli,
                    int(goods_id),
                    draft.tiny_name or draft.goods_name,
                    report,
                    force=True,
                )
                submitted = _with_retry(
                    lambda: gc.submit(body),
                    retries=opts.retries,
                    backoff=opts.retry_backoff_sec,
                    what="submit(retry)",
                )
            _step(
                report,
                "submit",
                result=submitted.get("result") if isinstance(submitted, dict) else submitted,
            )
            report["submitted"] = True
            report["short_title"] = short_title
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

    except Exception as exc:  # noqa: BLE001 — 报告必须带错误落盘再抛
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["error_code"] = getattr(exc, "code", None)
        _step(report, "error", error=report["error"], code=report["error_code"])
        raise
    finally:
        report["finished_at"] = _now()
        if opts.report_path:
            try:
                dump_report(report, opts.report_path)
            except Exception:  # noqa: BLE001 — 落盘失败不能盖住主错误
                logger.exception("报告落盘失败: %s", opts.report_path)


def dump_report(report: dict[str, Any], path: str | Path) -> Path:
    """把报告写成 JSON（父目录自动建）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
