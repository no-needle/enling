# -*- coding: utf-8 -*-
"""把飞书/影刀「当前商品」字典适配成上架流程可用的结构。

字段约定（影刀全局变量 ``当前商品``）
--------------------------------
- ``链接长标题`` / ``产品短标题`` / ``完整类目``（``A>B>C``）
- ``上架属性``：中文属性名 → 值（字符串/列表/关联记录对象）
- ``规格模板_list``：规格名 → {价格, 现货库存, 聚水潭_编码, ...}
- ``运费模版`` / ``freight_id``
- ``主图首图_电脑_路径`` 等本地路径（可选，用于补齐素材）

素材目录
--------
``资料文件夹地址`` 下约定子目录：
电脑端主图-其他素材 / 手机端主图-其他素材 / 白底图 /
详情页切片-其他素材 / 规格图 / 尺码图（仅图时可走 AI 图析）
"""

from __future__ import annotations

# json：解析 DOUDIAN_FREIGHT_NAME_MAP。
import json

# os：读 DOUDIAN_FREIGHT_ID / NAME_MAP。
import os

# re：完整类目按 > 分割；运费名【】截取。
import re

# struct：读 PNG/JPEG 头里的宽高，免引入 Pillow。
import struct

# Path：素材路径。
from pathlib import Path

# typing：商品 dict。
from typing import Any


# refetchSchema 拉运费下拉的 action（2026-11 抓包）
FREIGHT_TEMPLATE_OPTIONS_ACTION = "freight_template_options_load"

# 本店常用运费名 → ID（接口失败时的兜底；可被配置覆盖）
# 含短别名，飞书「运费模版」可写全名或【】内短名
DEFAULT_FREIGHT_NAME_MAP: dict[str, int] = {
    # 店 54172187 实抓 freight_template_options_load
    "【包邮模版】何云天20231026": 52287938,
    "何云天20231026": 52287938,
    # 历史映射（其它店/旧模板；当前店可能无效）
    "抖音运费模板【金豪炜0902】": 471868194,
    "金豪炜0902": 471868194,
}

DEFAULT_FOLDERS: dict[str, str] = {
    "pc": "电脑端主图-其他素材",
    "phone": "手机端主图-其他素材",
    "white": "白底图",
    "detail": "详情页切片-其他素材",
    "spec": "规格图",
    # 仅有尺码图、无结构化尺码表时：上传后调 size_info AI 图析
    "size": "尺码图",
}


def category_names_from_product(product: dict[str, Any]) -> list[str]:
    """``完整类目`` → [一级, 二级, 三级]。"""
    full = str(product.get("完整类目") or "").strip()
    if full:
        parts = [p.strip() for p in re.split(r"[>／/]", full) if p.strip()]
        if parts:
            return parts[:3] if len(parts) >= 3 else parts
    leaf = str(product.get("渠道类目") or product.get("渠道类目-可选") or "").strip()
    return [leaf] if leaf else []


def resolve_asset_dir(
    product: dict[str, Any],
    asset_dir: str | Path | None = None,
) -> Path:
    """优先显式素材根；否则从主图路径回退到含「电脑端主图-其他素材」的父目录。"""
    if asset_dir:
        asset = Path(str(asset_dir))
        if (asset / DEFAULT_FOLDERS["pc"]).is_dir():
            return asset
    for key in ("主图首图_电脑_路径", "详情首图_路径", "主图首图_手机_路径"):
        p = Path(str(product.get(key) or ""))
        if p.is_file():
            return p.parent.parent
    return Path(str(asset_dir or "."))


def natural_sort_key(path: Path | str) -> tuple[Any, ...]:
    """素材排序键：**数字感知**，``2.jpg`` 排在 ``10.jpg`` 前面。

    为什么不能直接 ``sorted(name)``
    ------------------------------
    纯字符串排序下 ``1.jpg, 10.jpg, 2.jpg, 3.jpg``——素材包若不是补零命名
    （``01.jpg``/``02.jpg``），轮播图第 2 张就会跳到 ``10.jpg``，详情切片也会错序。
    运营给的不同产品包命名习惯并不统一，所以统一走数字感知排序。

    实现要点：``re.split`` 带捕获组会把字符串切成 [文本, 数字, 文本, ...]；
    每段再用 ``(0, 文本)`` / ``(1, 整数)`` 打标签，避免 str 与 int 直接比较
    抛 ``TypeError``（两个文件名段结构不同时会遇到）。

    入参兼容 ``Path`` 与 ``str``（调用方有时只有文件名）。
    """
    name = path.name if isinstance(path, Path) else str(path)
    parts = re.split(r"(\d+)", name.casefold())
    key = tuple(
        (1, int(piece)) if piece.isdigit() else (0, piece) for piece in parts
    )
    return (*key, name)


# 抖店 `batchupload` 可直传的后缀（主图/详情统一）。
IMAGE_SUFFIXES: tuple[str, ...] = (".jpg", ".jpeg", ".png")

# 已知是图片、但抖店不接受直传的后缀：不静默丢，改为在报告里 warn。
UNSUPPORTED_IMAGE_SUFFIXES: tuple[str, ...] = (
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".avif",
)


def list_images(folder: Path) -> list[Path]:
    """列出目录下 jpg/jpeg/png，按**数字感知**文件名排序。"""
    if not folder.is_dir():
        return []
    files: list[Path] = []
    for ext in IMAGE_SUFFIXES:
        files.extend(folder.glob(f"*{ext}"))
        files.extend(folder.glob(f"*{ext.upper()}"))
    uniq = {p.resolve(): p for p in files}
    return sorted(uniq.values(), key=natural_sort_key)


def list_unsupported_images(folder: Path) -> list[Path]:
    """列出「是图片但抖店不吃」的文件（webp/gif/…），供上架报告提示。

    为什么不直接报错：一张 webp 白底图不该阻断整单；但静默忽略会让
    提交包少图、审核更严，所以要能在报告里看到到底丢了哪几个文件。
    """
    if not folder.is_dir():
        return []
    found = [
        p
        for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in UNSUPPORTED_IMAGE_SUFFIXES
    ]
    return sorted(found, key=natural_sort_key)


def normalize_asset_name(name: str) -> str:
    """素材文件名/规格名的规范化形式，用于「容错匹配」。

    不同素材包对同一规格的写法会差在这些地方：
    全角括号 ``【2斤】`` vs 半角 ``[2斤]``、``（`` vs ``(``、顿号/逗号、
    中间夹空格、英文大小写。规范化后比对，避免「规格名和图片名看着一样，
    代码却绑不上图」这种静默失败。
    """
    table = str.maketrans(
        {
            "（": "(",
            "）": ")",
            "【": "[",
            "】": "]",
            "〔": "[",
            "〕": "]",
            "，": ",",
            "、": ",",
            "：": ":",
            "；": ";",
            "－": "-",
            "—": "-",
            "　": " ",
        }
    )
    text = str(name or "").translate(table).casefold().strip()
    return re.sub(r"\s+", "", text)


def read_image_size(path: str | Path) -> tuple[int, int]:
    """只读文件头得到 ``(宽, 高)``，支持 PNG / JPEG。

    知识点：PNG 固定 IHDR；JPEG 需扫 SOF0/1/2 等帧头。
    不解码整图，避免上架前核对拖慢 IO。
    """
    p = Path(path)
    raw = p.read_bytes()
    if len(raw) < 24:
        raise ValueError(f"图片过小无法读尺寸: {p.name}")

    # PNG：签名 8 字节 + IHDR 长度/类型后紧跟 4+4 宽高（大端）
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        width, height = struct.unpack(">II", raw[16:24])
        if width <= 0 or height <= 0:
            raise ValueError(f"PNG 尺寸非法: {p.name} {width}x{height}")
        return int(width), int(height)

    # JPEG：以 FF D8 开头，段格式 FF xx + 2 字节长度
    if raw.startswith(b"\xff\xd8"):
        i = 2
        n = len(raw)
        while i + 9 < n:
            if raw[i] != 0xFF:
                i += 1
                continue
            while i < n and raw[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = raw[i]
            i += 1
            # 无长度的独立标记
            if marker in (0xD8, 0xD9) or marker == 0x01 or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[i : i + 2])[0]
            if seg_len < 2:
                break
            # SOF0/1/2/3/5/6/7/9/10/11/13/14/15：精度 1B + 高 2B + 宽 2B
            if marker in (
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            ):
                if i + 7 > n:
                    break
                height, width = struct.unpack(">HH", raw[i + 3 : i + 7])
                if width <= 0 or height <= 0:
                    raise ValueError(f"JPEG 尺寸非法: {p.name} {width}x{height}")
                return int(width), int(height)
            i += seg_len
        raise ValueError(f"JPEG 未找到帧尺寸: {p.name}")

    raise ValueError(f"不支持的图片格式（仅 PNG/JPEG）: {p.name}")


def aspect_ratio_matches(
    width: int,
    height: int,
    ratio_w: int,
    ratio_h: int,
    *,
    tol: float = 0.02,
) -> bool:
    """判断宽高比是否接近 ``ratio_w:ratio_h``。

    ``tol``：相对误差上限（默认 2%）。1:1 时等价于近似正方形；
    3:4 允许压缩/裁切带来的少量像素偏差。
    """
    if width <= 0 or height <= 0 or ratio_w <= 0 or ratio_h <= 0:
        return False
    expect = float(ratio_w) / float(ratio_h)
    actual = float(width) / float(height)
    return abs(actual - expect) <= tol


def validate_main_image_aspects(
    *,
    pc_paths: list[Path],
    phone_paths: list[Path],
    white_paths: list[Path] | None = None,
    tol: float = 0.02,
) -> list[str]:
    """上架前核对主图比例，电脑约 1:1，手机约 3:4，白底图严格 1:1。

    返回错误文案列表（空表示通过）。读尺寸失败也记入错误，避免带病上传。
    """
    errors: list[str] = []

    def _check(
        paths: list[Path],
        *,
        label: str,
        ratio_w: int,
        ratio_h: int,
        expect_text: str,
        tolerance: float = tol,
    ) -> None:
        for path in paths:
            try:
                w, h = read_image_size(path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{label}无法读取尺寸: {path.name}（{exc}）")
                continue
            if aspect_ratio_matches(w, h, ratio_w, ratio_h, tol=tolerance):
                continue
            errors.append(
                f"{label}尺寸不符合{expect_text}要求: {path.name} "
                f"实际={w}x{h}（约 {w}:{h}）"
            )

    _check(
        pc_paths,
        label="电脑端主图",
        ratio_w=1,
        ratio_h=1,
        expect_text="1:1",
    )
    _check(
        phone_paths,
        label="手机端主图",
        ratio_w=3,
        ratio_h=4,
        expect_text="3:4",
    )
    # 白底图是独立素材，不能沿用旧调用方对主图的近似比例容差。
    _check(white_paths or [], label="白底图", ratio_w=1, ratio_h=1, expect_text="1:1", tolerance=0)
    return errors


def ensure_first(paths: list[Path], first: Any) -> list[Path]:
    """若 first 是存在的文件，插到列表最前并去重。"""
    if not first:
        return paths
    fp = Path(str(first))
    if not fp.is_file():
        return paths
    out = [fp]
    for p in paths:
        if p.resolve() != fp.resolve():
            out.append(p)
    return out


def build_skus_from_product(
    product: dict[str, Any],
    spec_dir: Path,
) -> list[dict[str, Any]]:
    """从 ``规格模板_list`` 拼 SKU；附带本地规格图路径 ``_spec_path``。

    规格图绑定做了**两轮匹配**：
    1. 精确同名 ``{规格名}.jpg|jpeg|png``（历史行为，最快）；
    2. 规范化后匹配（全角/半角括号、空格、大小写），覆盖不同素材包的命名差异。

    第二轮存在的意义：绑定失败是**静默**的（提交包只是少了 img_url），
    运营不会看到报错，只会发现规格图没上——所以宁可容错，并让调用方用
    ``report`` 提示「哪些规格没绑上图」。
    """
    tpl = product.get("规格模板_list") or {}
    skus: list[dict[str, Any]] = []
    if not isinstance(tpl, dict):
        return skus
    # 规范化索引：一次构建，多个规格复用。
    normalized_index: dict[str, Path] = {}
    for path in list_images(spec_dir):
        normalized_index.setdefault(normalize_asset_name(path.stem), path)
    for name, row in tpl.items():
        if not isinstance(row, dict):
            continue
        if str(row.get("是否上架") or "是") in ("否", "false", "False", "0"):
            continue
        price = row.get("价格")
        stock = row.get("现货库存")
        code = row.get("聚水潭_编码") or ""
        spec_path = ""
        for ext in IMAGE_SUFFIXES:
            for candidate_ext in (ext, ext.upper()):
                cand = spec_dir / f"{name}{candidate_ext}"
                if cand.is_file():
                    spec_path = str(cand)
                    break
            if spec_path:
                break
        if not spec_path:
            matched = normalized_index.get(normalize_asset_name(str(name)))
            if matched is not None:
                spec_path = str(matched)
        skus.append(
            {
                "name": str(name),
                "price": float(price) if price is not None else 0.0,
                "stock": int(stock) if stock is not None else 0,
                "code": str(code),
                "_spec_path": spec_path,
                "规格参数1-名称": row.get("规格参数1-名称"),
            }
        )
    return skus


def normalize_attr_value(raw: Any) -> list[str]:
    """飞书属性值 → 字符串列表。"""
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        out: list[str] = []
        for item in raw:
            if isinstance(item, dict):
                t = item.get("text") or item.get("name") or item.get("value_name")
                if t:
                    out.append(str(t))
                elif item.get("text_arr"):
                    out.extend(str(x) for x in item["text_arr"])
            else:
                out.append(str(item))
        return [x for x in out if x]
    if isinstance(raw, dict):
        t = raw.get("text") or raw.get("name")
        if t:
            return [str(t)]
        # 面料材质等：{纤维名: 占比} 原样序列化，留给 measure_attr 解析。
        if raw and all(
            str(value).strip().rstrip("%").replace(".", "", 1).isdigit()
            for value in raw.values()
        ):
            return [json.dumps(raw, ensure_ascii=False)]
        return []
    return [str(raw)]


def fill_category_properties(
    prop_defs: list[dict[str, Any]],
    上架属性: dict[str, Any],
) -> tuple[dict[str, list[dict]], list[str]]:
    """按中文属性名匹配 getSchema 定义，生成 category_properties。"""
    warn: list[str] = []
    if not isinstance(上架属性, dict):
        return {}, ["上架属性不是字典"]

    by_label = {
        str(d.get("label") or "").strip(): d for d in prop_defs if d.get("label")
    }
    alias = {
        "产品简称__": "产品名称",
        "产品简称": "产品名称",
    }
    # 「产品简称__」仅当类目有「产品名称」时写入属性；否则留给 short_product_name。
    skip = {"属性模版名称", "渠道类目", "销售渠道", "自动编号"}

    result: dict[str, list[dict]] = {}
    for key, raw in 上架属性.items():
        if key in skip:
            continue
        label = alias.get(key, key)
        values = normalize_attr_value(raw)
        if not values:
            continue
        defn = by_label.get(label)
        if not defn:
            # 不模糊匹配：避免「产品简称」误撞其它字段；无定义则跳过。
            if key not in alias:
                warn.append(f"属性未匹配 schema: {key}={values}")
            continue
        pid = str(defn["id"])
        options = defn.get("options") or []
        opt_by_name = {str(o.get("value_name") or ""): o for o in options}
        filled: list[dict] = []
        for v in values:
            opt = opt_by_name.get(v)
            if opt:
                filled.append(
                    {
                        "value_id": str(opt.get("value_id") or "0"),
                        "value_name": str(opt.get("value_name") or v),
                    }
                )
            else:
                item: dict[str, Any] = {"value_id": "0", "value_name": v}
                item["diy_type"] = defn.get("diy_type") or 1
                filled.append(item)
        if filled:
            result[pid] = filled

    for d in prop_defs:
        if d.get("required") and str(d["id"]) not in result:
            warn.append(f"必填属性未填: {d.get('label')}(id={d.get('id')})")
    return result, warn


def _merge_freight_name_map(
    *,
    freight_name_map: dict[str, int] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, int]:
    """默认映射 ∪ 入参 ∪ 配置.运费模版映射。"""
    name_map = dict(DEFAULT_FREIGHT_NAME_MAP)
    if freight_name_map:
        for k, v in freight_name_map.items():
            try:
                name_map[str(k).strip()] = int(v)
            except (TypeError, ValueError):
                continue
    extra = (config or {}).get("运费模版映射")
    if isinstance(extra, dict):
        for k, v in extra.items():
            try:
                name_map[str(k).strip()] = int(v)
            except (TypeError, ValueError):
                continue
    return {k: v for k, v in name_map.items() if k}


def _freight_name_fuzzy_hits(
    name: str, candidates: dict[str, int]
) -> list[tuple[str, int]]:
    """名称全等 / 互相包含 / 【】内短名 命中列表。"""
    q = (name or "").strip()
    if not q or not candidates:
        return []
    if q in candidates:
        return [(q, int(candidates[q]))]

    hits: list[tuple[str, int]] = []
    for k, v in candidates.items():
        if not k:
            continue
        if q in k or k in q:
            hits.append((k, int(v)))
            continue
        # 「抖音运费模板【金豪炜0902】」↔「金豪炜0902」
        # 「【包邮模版】何云天20231026」↔「何云天20231026」
        if "【" in k and "】" in k:
            inner = k[k.find("【") + 1 : k.find("】")].strip()
            if inner and (inner == q or inner in q or q in inner):
                hits.append((k, int(v)))
                continue
        # 候选是短名、查询是带【】的全名
        if "【" in q and "】" in q:
            inner_q = q[q.find("【") + 1 : q.find("】")].strip()
            if inner_q and (inner_q == k or inner_q in k or k in inner_q):
                hits.append((k, int(v)))
    return hits


def _lookup_freight_by_name(
    name: str, name_map: dict[str, int]
) -> tuple[int, str] | None:
    """按运费模版名取 ID：全等优先，其次唯一模糊包含。"""
    hits = _freight_name_fuzzy_hits(name, name_map)
    if not hits:
        return None
    q = (name or "").strip()
    if len(hits) == 1 and hits[0][0] == q:
        return hits[0][1], f"名称映射:{q}"
    ids = {v for _k, v in hits}
    if len(ids) == 1:
        k0, v0 = hits[0]
        if k0 == q:
            return v0, f"名称映射:{q}"
        return v0, f"名称模糊映射:{q}->{k0}"
    return None


def parse_freight_template_list(
    body: dict[str, Any],
) -> list[dict[str, str]]:
    """从 ``getFreightTemplateList`` 响应抽出 ``[{label, value}, ...]``。

    ``label`` = ``template_name``，``value`` = ``id``（字符串，便于与 options 共用匹配）。
    """
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    if not isinstance(data, dict):
        return []
    rows = data.get("list") or []
    options: list[dict[str, str]] = []
    if not isinstance(rows, list):
        return options
    for item in rows:
        if not isinstance(item, dict):
            continue
        label = str(item.get("template_name") or item.get("name") or "").strip()
        raw_id = item.get("id")
        if raw_id is None or raw_id == "":
            continue
        options.append({"label": label, "value": str(raw_id)})
    return options


def parse_freight_template_options(
    body: dict[str, Any],
) -> tuple[list[dict[str, str]], str | None]:
    """从 ``freight_template_options_load`` 响应抽出 options 与预填 value。

    :return: ``([{label, value}, ...], preferred_value_or_None)``
    """
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    if not isinstance(data, dict):
        return [], None
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    node = model.get("freight_id") if isinstance(model, dict) else None
    if not isinstance(node, dict):
        return [], None
    raw_opts = node.get("options") or []
    options: list[dict[str, str]] = []
    if isinstance(raw_opts, list):
        for item in raw_opts:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()
            value = str(item.get("value") or "").strip()
            if not value:
                continue
            options.append({"label": label, "value": value})
    preferred = node.get("value")
    pref = str(preferred).strip() if preferred not in (None, "") else None
    return options, pref


def match_freight_id_from_options(
    name: str,
    options: list[dict[str, str]],
    *,
    preferred_value: str | None = None,
) -> tuple[int | None, str]:
    """用飞书运费模版名匹配 options；无名时可用接口预填 value。

    跳过 ``value=0``（抓包里的「包邮」占位，一般不能当正式模板提交）。
    """
    name_map: dict[str, int] = {}
    for opt in options:
        label = str(opt.get("label") or "").strip()
        raw = str(opt.get("value") or "").strip()
        if not label or not raw or raw == "0":
            continue
        try:
            name_map[label] = int(raw)
        except ValueError:
            continue

    hit = _lookup_freight_by_name(name, name_map)
    if hit is not None:
        fid, src = hit
        return fid, f"options.{src}"

    pref = (preferred_value or "").strip()
    if pref and pref != "0":
        try:
            return int(pref), "options.预填value"
        except ValueError:
            pass

    if len(name_map) == 1:
        only_label, only_id = next(iter(name_map.items()))
        return only_id, f"options.唯一模板:{only_label}"

    return None, ""


def build_freight_options_model(
    *,
    goods_category: dict[str, Any],
    title: str,
    pic_urls: list[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """拼 ``freight_template_options_load`` 用的最小 model（``{field:{value}}``）。"""
    from ..product import build_pic_value, wrap_schema_field

    model: dict[str, Any] = {
        "freight_id": wrap_schema_field(""),
        "goods_category": wrap_schema_field(goods_category),
        "title": wrap_schema_field(title or ""),
        "pic": wrap_schema_field(build_pic_value(list(pic_urls or []))),
        "goods_category_appeal": wrap_schema_field(False),
        "sku_detail": wrap_schema_field([]),
        "delivery_delay_day": wrap_schema_field("1"),
        "reduce_type": wrap_schema_field("1"),
        "pickup_method": wrap_schema_field("0"),
        "presell_type": wrap_schema_field("0"),
        "product_type": wrap_schema_field("0"),
        "start_sale_type": wrap_schema_field("0"),
    }
    if extra:
        model.update(extra)
    return model


def load_freight_config(
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """组装运费配置：payload 覆盖 ∪ 环境变量。

    环境变量
    --------
    - ``DOUDIAN_FREIGHT_ID``：店默认运费模板 ID（飞书未填模版名时兜底）
    - ``DOUDIAN_FREIGHT_NAME_MAP``：JSON 对象，``{"模版名": 123}``
    """
    cfg: dict[str, Any] = {}
    if isinstance(override, dict):
        cfg.update(override)

    env_id = (os.getenv("DOUDIAN_FREIGHT_ID") or "").strip()
    if env_id and cfg.get("freight_id") in (None, ""):
        try:
            cfg["freight_id"] = int(env_id)
        except ValueError:
            pass

    env_map = (os.getenv("DOUDIAN_FREIGHT_NAME_MAP") or "").strip()
    if env_map:
        try:
            parsed = json.loads(env_map)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            merged = dict(cfg.get("运费模版映射") or {})
            for k, v in parsed.items():
                try:
                    merged[str(k)] = int(v)
                except (TypeError, ValueError):
                    continue
            cfg["运费模版映射"] = merged
    return cfg


def resolve_freight_id_safe(
    product: dict[str, Any],
    *,
    config: dict[str, Any] | None = None,
    freight_name_map: dict[str, int] | None = None,
    preview_fallback: Any = None,
    report: dict[str, Any] | None = None,
) -> tuple[int | None, str]:
    """解析运费 ID：显式字段 > 配置 > 名称映射（含模糊）> previewDetail 回调。

    ``preview_fallback``：可调用对象 ``() -> int``，失败时只记 warn。
    """
    rep = report if report is not None else {"warn": []}
    cfg = config or {}

    for key in ("freight_id", "运费模板ID", "运费模版ID"):
        raw = product.get(key)
        if raw not in (None, ""):
            try:
                return int(raw), f"当前商品.{key}"
            except (TypeError, ValueError):
                rep.setdefault("warn", []).append(
                    f"当前商品.{key} 无法转 int: {raw!r}"
                )

    name = str(product.get("运费模版") or "").strip()
    name_map = _merge_freight_name_map(
        freight_name_map=freight_name_map, config=cfg
    )
    hit = _lookup_freight_by_name(name, name_map)
    if hit is not None:
        return hit

    # 名称未命中时再用店默认 ID（避免空「运费模版」直接失败）
    if cfg.get("freight_id") not in (None, ""):
        try:
            fid = int(cfg["freight_id"])
            if name:
                rep.setdefault("warn", []).append(
                    f"运费模版「{name}」未命中映射，回退配置.freight_id={fid}"
                )
            return fid, "配置.freight_id"
        except (TypeError, ValueError):
            rep.setdefault("warn", []).append(
                f"配置.freight_id 无效: {cfg.get('freight_id')!r}"
            )

    if preview_fallback is not None:
        try:
            return int(preview_fallback()), "previewDetail"
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            rep.setdefault("warn", []).append(
                f"previewDetail 取运费失败（已跳过）: {msg}"
            )
            if "10001010" in msg or "风险" in msg:
                rep["hint"] = (
                    "previewDetail 触发环境风控；请写 freight_id 或运费模版映射"
                )

    if name:
        rep.setdefault("warn", []).append(
            f"运费模版「{name}」无映射；已知名示例: {list(name_map.keys())[:8]}"
        )
    else:
        rep.setdefault("warn", []).append(
            "商品未填运费模版，且无配置.freight_id / 名称映射"
        )
    return None, "failed"
