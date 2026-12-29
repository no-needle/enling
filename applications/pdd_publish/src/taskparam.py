# -*- coding: utf-8 -*-
"""抖店准备产物 → pdd 上架字段（一层归一化）。

为什么需要这一层
----------------
抖店的准备节点（``applications/feishu_prepare_product/main.py`` 的 doudian 分支）已经产出一份
完整的 ``task_param``：

    素材附件 / 选择素材 / 规格模板_list / 上架属性 / 链接长标题 /
    完整类目 / 渠道类目 / 运费模版 / 品牌 / 销售店铺 …

pdd 原本自己又跑了一遍飞书转换（``pdd/publish/feishu.load_task_params``），
同一份数据在两边各解析一次，字段口径还不同（比如标题一边叫 ``链接长标题``、
一边叫 ``商品标题``）。结果就是「准备节点说准备好了，上架节点又说没图/没标题」。

现在改成：**pdd 直接吃抖店准备阶段的那份 task_param**，本模块只把字段名对齐，
不再重复取数。这样准备阶段只跑一次，抖店和拼多多共用同一份产物。

字段对照
--------

======================  ========================================
抖店（准备产物）           pdd（上架要的）
======================  ========================================
``链接长标题``            ``商品标题``
``完整类目`` / ``渠道类目``  ``cat_id`` / ``cat_ids``（在线查类目接口）
``上架属性``              ``goods_properties``（``pdd/attr.py`` 在线映射）
``规格模板_list``         ``规格模板_list``（同名，pipeline 直接读）
``素材附件`` / ``选择素材``   ``图片目录``（下载解压后回填）
``运费模版``              ``运费模版``（只保留名称，pdd 侧要人工配 id）
======================  ========================================

已经有的字段一律不动：pipeline 的 ``_build_properties`` 已经读 ``上架属性``、
``_build_multi_skus`` 已经读 ``规格模板_list``，本模块不重复实现。

依赖
----
- ``pathlib``：素材目录路径。
- ``pdd.category_online``：类目名 → cat_id 的在线接口（会 54001，靠 client 节流）。
- ``applications.pdd_publish.src.feishu.prepare_images``：素材 zip 下载解压（内部复用抖店实现）。
"""

from __future__ import annotations

# logging：关键步骤日志，走 taskhub_core.runlog 的 logger。
import logging

# Path：素材解压目录。
from pathlib import Path

# typing：payload 标注。
from typing import Any

from pdd.client import PddClient

__all__ = ["normalize_doudian_task", "looks_like_doudian_task"]

logger = logging.getLogger(__name__)

# 抖店准备阶段才会有的标志字段：出现任意一个就认为是「抖店产物」。
_DOUDIAN_MARKERS = (
    "链接长标题",
    "素材附件",
    "选择素材",
    "规格模板_list",
    "上架属性",
    "属性模版名称",
    "渠道类目",
)


def looks_like_doudian_task(task: dict[str, Any]) -> bool:
    """判断这份 task_param 是不是抖店准备节点产出的。

    只看标志字段，不看 ``platform``——因为下游任务里 platform 未必带过来，
    而 ``规格模板_list`` / ``上架属性`` 这些字段是抖店准备独有的。
    """
    if not isinstance(task, dict):
        return False
    return any(key in task for key in _DOUDIAN_MARKERS)


def _first_text(task: dict[str, Any], *keys: str) -> str:
    """按顺序取第一个非空字符串（飞书字段值可能是 list/嵌套对象）。"""
    for key in keys:
        value = task.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str) and item.strip():
                    return item.strip()
                if isinstance(item, dict):
                    text = str(item.get("text") or "").strip()
                    if text:
                        return text
    return ""


def normalize_doudian_task(
    task: dict[str, Any],
    *,
    client: PddClient | None = None,
    asset_dir: str | Path | None = None,
    with_assets: bool = True,
    category_text_keys: tuple[str, ...] = ("完整类目", "渠道类目", "渠道类目-可选"),
) -> dict[str, Any]:
    """把抖店准备产物补成 pdd 上架能直接用的字段，返回新 dict。

    :param client: 需要在线查类目时传；不传就跳过类目解析（要求 task 里已有 ``cat_id``）。
    :param asset_dir: 素材解压目录，默认交给 ``prepare_images`` 按 record_id 隔离。
    :param with_assets: 有素材附件但还没有 ``图片目录`` 时是否下载解压。
    """
    if not isinstance(task, dict):
        return {}
    out = dict(task)

    # ① 标题：抖店准备产物里叫「链接长标题」，pdd 全链路读「商品标题」。
    if not _first_text(out, "商品标题", "标题", "goods_name"):
        title = _first_text(out, "链接长标题", "商品标题")
        if title:
            out["商品标题"] = title
            logger.info("步骤:字段归一 链接长标题→商品标题 %s", title[:24])

    # ② 短标题：**拼多多不使用短标题**（2026-12-05 业务确认），抖店给的「产品短标题」
    #    这里不搬运、不归一化——body 的 ``tiny_name`` 固定空串，素材中心 type=4
    #    也不写（原先的 ``_normalize_tiny_name`` / ``_ensure_short_title`` 已随之删除）。

    # ③ 类目：没有 cat_id 就按「完整类目」在线查。
    #    pdd 的类目接口是逐级下钻（cat1List → categories?parentId=），
    #    会打 54001，所以只在确实缺 cat_id 时才查。
    if not out.get("cat_id") and client is not None:
        category_text = _first_text(out, *category_text_keys)
        if category_text:
            try:
                from pdd.category_online import resolve_online

                resolved = resolve_online(client, full_path=category_text)
                if resolved.get("cat_id"):
                    out["cat_id"] = resolved["cat_id"]
                    out["cat_ids"] = resolved.get("cat_ids") or [resolved["cat_id"]]
                    if resolved.get("cats"):
                        out["cats"] = resolved["cats"]
                    logger.info(
                        "步骤:类目归一 %s → cat_id=%s",
                        category_text,
                        resolved["cat_id"],
                    )
            except Exception as exc:  # noqa: BLE001 — 类目查不到要让上层报明确错误
                logger.warning("步骤:类目在线解析失败（沿用任务里的 cat_id）%s", exc)

    # ④ 素材：抖店产物给的是「素材附件」（zip 元数据）和「选择素材」（关联记录），
    #    pdd 的 pipeline 只认本地「图片目录」/「主图」/「详情图」。
    #    已经有本地图源就不重复下载（幂等，重跑不会白等一轮 CDN）。
    has_local = bool(
        _first_text(out, "图片目录", "资料文件夹地址", "asset_root")
        or out.get("主图")
        or out.get("详情图")
        or out.get("主图路径")
    )
    has_attachment = bool(out.get("素材附件") or out.get("选择素材"))
    if with_assets and has_attachment and not has_local:
        try:
            from applications.pdd_publish.src.feishu import prepare_images

            work = prepare_images(out, work_dir=asset_dir)
            # prepare_images 会把「资料文件夹地址」等回填到 product 里，
            # 但那是入参 dict 的副本，所以这里显式取一次返回值。
            out["图片目录"] = str(work)
            logger.info("步骤:素材归一 解压到 %s", work)
        except Exception as exc:  # noqa: BLE001 — 素材失败必须让上层报错，不能静默
            logger.warning("步骤:素材下载失败 %s", exc)
            raise

    # ⑤ 运费模板：抖店给的是名称（运费模板【小宋】），pdd 接口要 id。
    #    没有按名称查的公开接口，只把名称保留下来，由调用方在任务里补 cost_template_id。
    freight_name = _first_text(out, "运费模版", "运费模板", "freight_name")
    if freight_name:
        out.setdefault("运费模版", freight_name)
        if not out.get("cost_template_id"):
            logger.info("步骤:运费模板仅有名称 %s（pdd 侧需人工补 cost_template_id）", freight_name)

    # ⑥ 价格/库存兜底：抖店产物里没有「售价元」这类顶层字段，价格在规格叶子。
    #    多 SKU 由 pipeline 的 ``_build_multi_skus`` 逐行取（它直接读 规格模板_list），
    #    但「单 SKU / 没登记规格」时只会走 ``_build_skus``，那边只认 售价/价格，
    #    所以这里把第一档价格与库存补到顶层，避免出现 price=0 的空 SKU。
    spec_list = out.get("规格模板_list")
    if isinstance(spec_list, dict) and spec_list:
        if not out.get("售价元") and not out.get("售价") and not out.get("价格"):
            for leaf in spec_list.values():
                if isinstance(leaf, dict) and leaf.get("价格") not in (None, ""):
                    out["售价元"] = leaf["价格"]  # 单位是元，pipeline 的 _money 会 ×100 转分
                    break
        if not out.get("库存") and not out.get("现货库存"):
            for leaf in spec_list.values():
                if isinstance(leaf, dict) and leaf.get("现货库存") not in (None, ""):
                    out["库存"] = leaf["现货库存"]
                    break

    # ⑦ 规格：飞书把「规格参数N-名称 / 规格参数N-选择」放在**规格模板_list 的每一行**里，
    #    而 pipeline 的 ``parse_spec_selections`` 读的是 task **顶层**的同名字段。
    #    这里做一次聚合：名称取第一行，选择取所有行的去重值（保持出现顺序）。
    #    不做这一步，多 SKU 永远退化成单 SKU（2026-12-05 实测踩到）。
    if isinstance(spec_list, dict) and spec_list:
        for idx in range(1, 4):
            name_key = f"规格参数{idx}-名称"
            value_key = f"规格参数{idx}-选择"
            if out.get(name_key) and out.get(value_key):
                continue
            group_name = ""
            values: list[str] = []
            for row in spec_list.values():
                if not isinstance(row, dict):
                    continue
                if not group_name:
                    group_name = str(row.get(name_key) or "").strip()
                picked = str(row.get(value_key) or "").strip()
                if picked and picked not in values:
                    values.append(picked)
            if group_name and values:
                out[name_key] = group_name
                out[value_key] = values

    return out
