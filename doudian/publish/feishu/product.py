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

# Path：素材路径。
from pathlib import Path

# typing：商品 dict。
from typing import Any


# 本店常用运费名 → ID（previewDetail 易风控时的兜底；可被配置覆盖）
# 含短别名，飞书「运费模版」可写全名或【】内短名
DEFAULT_FREIGHT_NAME_MAP: dict[str, int] = {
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


def list_images(folder: Path) -> list[Path]:
    """列出目录下 jpg/png，按文件名排序。"""
    if not folder.is_dir():
        return []
    files: list[Path] = []
    for ext in ("*.jpg", "*.jpeg", "*.png", "*.JPG", "*.JPEG", "*.PNG"):
        files.extend(folder.glob(ext))
    uniq = {p.resolve(): p for p in files}
    return sorted(uniq.values(), key=lambda p: p.name)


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
    """从 ``规格模板_list`` 拼 SKU；附带本地规格图路径 ``_spec_path``。"""
    tpl = product.get("规格模板_list") or {}
    skus: list[dict[str, Any]] = []
    if not isinstance(tpl, dict):
        return skus
    for name, row in tpl.items():
        if not isinstance(row, dict):
            continue
        if str(row.get("是否上架") or "是") in ("否", "false", "False", "0"):
            continue
        price = row.get("价格")
        stock = row.get("现货库存")
        code = row.get("聚水潭_编码") or ""
        spec_path = ""
        for ext in (".jpg", ".jpeg", ".png", ".JPG", ".PNG"):
            cand = spec_dir / f"{name}{ext}"
            if cand.is_file():
                spec_path = str(cand)
                break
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
        return [str(t)] if t else []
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
    # 「产品简称__」仍要经 alias 填「产品名称」，不能整键跳过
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
            for lb, d in by_label.items():
                if label in lb or lb in label:
                    defn = d
                    break
        if not defn:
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


def _lookup_freight_by_name(
    name: str, name_map: dict[str, int]
) -> tuple[int, str] | None:
    """按运费模版名取 ID：全等优先，其次唯一模糊包含。"""
    q = (name or "").strip()
    if not q or not name_map:
        return None
    if q in name_map:
        return int(name_map[q]), f"名称映射:{q}"

    hits: list[tuple[str, int]] = []
    for k, v in name_map.items():
        if not k:
            continue
        if q in k or k in q:
            hits.append((k, int(v)))
            continue
        # 「抖音运费模板【金豪炜0902】」↔「金豪炜0902」
        if "【" in k and "】" in k:
            inner = k[k.find("【") + 1 : k.find("】")].strip()
            if inner and (inner == q or inner in q or q in inner):
                hits.append((k, int(v)))

    if not hits:
        return None
    ids = {v for _k, v in hits}
    if len(ids) == 1:
        k0, v0 = hits[0]
        return v0, f"名称模糊映射:{q}->{k0}"
    return None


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
